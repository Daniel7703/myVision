"""Long-term memory for the chat agent, stored in Frigate's vector database.

Memories are short notes an agent saves for later. They live in the same
sqlite-vec database as the event embeddings, in their own tables, so writing a
memory never touches cameras, events, exports or config.

Every memory belongs to one user and one conversation. Both the vector table and
the content table carry that scope, and every read filters on it, so a memory can
never leak to another user or another conversation.

The vector table is created for the dimension the embeddings model returns. A
table that was built for another dimension is refused instead of being written
to, because vec0 would silently store a vector it cannot compare.
"""

import logging
import re
import time
import uuid
from dataclasses import dataclass
from typing import Any, Protocol

import numpy as np

from myVision.db.sqlitevecq import SqliteVecQueueDatabase
from myVision.util.builtin import serialize

logger = logging.getLogger(__name__)

MEMORY_TABLE = "chat_memories"
MEMORY_VEC_TABLE = "vec_chat_memories"
MEMORY_ID_COLUMN = "memory_id"
MEMORY_EMBEDDING_COLUMN = "memory_embedding"

MEMORY_MAX_CONTENT_LENGTH = 2000
MEMORY_DEFAULT_LIMIT = 5
MEMORY_MAX_LIMIT = 20

# Cosine similarity below this is treated as unrelated, so a query that matches
# nothing returns an empty list instead of the least bad memory.
MEMORY_MIN_SIMILARITY = 0.3

_DIMENSIONS_PATTERN = re.compile(r"FLOAT\s*\[\s*(\d+)\s*\]", re.IGNORECASE)


class AgentMemoryError(Exception):
    """A memory operation that failed in a way the caller has to see."""


class MemoryEmbedder(Protocol):
    """The part of the embeddings client that the memory store needs."""

    def embed(
        self,
        texts: list[str] | None = None,
        images: list[bytes] | None = None,
    ) -> list[np.ndarray]: ...


@dataclass(frozen=True)
class MemoryEntry:
    """One saved memory, optionally with how well it matched a query."""

    id: str
    user: str
    conversation_id: str
    content: str
    created_at: float
    similarity: float | None = None

    def as_dict(self) -> dict[str, Any]:
        """Return the entry in the shape the memory tools answer with."""
        payload: dict[str, Any] = {
            "id": self.id,
            "content": self.content,
            "created_at": self.created_at,
        }

        if self.similarity is not None:
            payload["similarity"] = round(self.similarity, 4)

        return payload


def validate_memory_content(content: Any) -> str:
    """Return the memory text, or raise when it cannot be stored.

    Args:
        content: The text the agent wants to remember.

    Returns:
        The trimmed text.

    Raises:
        AgentMemoryError: If the text is not a string, is empty, or is too long.
    """
    if not isinstance(content, str):
        raise AgentMemoryError("The memory content must be text.")

    text = content.strip()

    if not text:
        raise AgentMemoryError("The memory content must not be empty.")

    if len(text) > MEMORY_MAX_CONTENT_LENGTH:
        raise AgentMemoryError(
            "The memory content must be at most "
            f"{MEMORY_MAX_CONTENT_LENGTH} characters."
        )

    return text


def validate_memory_query(query: Any) -> str:
    """Return the query text, or raise when it cannot be searched with.

    Args:
        query: The text to search memories for.

    Returns:
        The trimmed query.

    Raises:
        AgentMemoryError: If the query is not a non-empty string.
    """
    if not isinstance(query, str):
        raise AgentMemoryError("The memory query must be text.")

    text = query.strip()

    if not text:
        raise AgentMemoryError("The memory query must not be empty.")

    return text


def normalize_memory_limit(limit: Any) -> int:
    """Return how many memories to return, clamped to a sane range.

    Args:
        limit: The requested number of memories, or None for the default.

    Returns:
        A count between 1 and MEMORY_MAX_LIMIT.

    Raises:
        AgentMemoryError: If the limit is not a whole number.
    """
    if limit is None:
        return MEMORY_DEFAULT_LIMIT

    if isinstance(limit, bool) or not isinstance(limit, int):
        raise AgentMemoryError("The memory limit must be a whole number.")

    return max(1, min(limit, MEMORY_MAX_LIMIT))


def read_memory_dimensions(db: SqliteVecQueueDatabase) -> int | None:
    """Return the vector size the memory table was created for, if it exists.

    Args:
        db: The Frigate database.

    Returns:
        The declared dimension, or None when the table does not exist yet.
    """
    row = db.execute_sql(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
        (MEMORY_VEC_TABLE,),
    ).fetchone()

    if row is None or not row[0]:
        return None

    match = _DIMENSIONS_PATTERN.search(str(row[0]))

    return int(match.group(1)) if match else None


def ensure_memory_tables(db: SqliteVecQueueDatabase, dimensions: int) -> None:
    """Create the memory tables for this vector size, refusing a mismatch.

    Args:
        db: The Frigate database.
        dimensions: The vector size the embeddings model returns.

    Raises:
        AgentMemoryError: If the extension is unavailable, the model returned
            nothing, or an existing table was built for another dimension.
    """
    if dimensions <= 0:
        raise AgentMemoryError("The embeddings model returned an empty vector.")

    if not db.load_vec_extension:
        raise AgentMemoryError(
            "The sqlite-vec extension is unavailable, so memories cannot be used."
        )

    stored = read_memory_dimensions(db)

    if stored is not None:
        if stored != dimensions:
            raise AgentMemoryError(
                f"The memory table stores {stored}-dimensional vectors but the "
                f"embeddings model returns {dimensions}-dimensional vectors."
            )

        return

    db.execute_write(
        f"""
        CREATE TABLE IF NOT EXISTS {MEMORY_TABLE} (
            id TEXT PRIMARY KEY,
            user TEXT NOT NULL,
            conversation_id TEXT NOT NULL,
            content TEXT NOT NULL,
            created_at REAL NOT NULL
        )
        """
    )
    db.execute_write(
        f"""
        CREATE VIRTUAL TABLE IF NOT EXISTS {MEMORY_VEC_TABLE} USING vec0(
            {MEMORY_ID_COLUMN} TEXT PRIMARY KEY,
            user TEXT,
            conversation_id TEXT,
            {MEMORY_EMBEDDING_COLUMN} FLOAT[{dimensions}] distance_metric=cosine
        )
        """
    )


class AgentMemoryStore:
    """Read and write the memories of one user and conversation scope."""

    def __init__(
        self,
        db: SqliteVecQueueDatabase,
        embedder: MemoryEmbedder,
        *,
        min_similarity: float = MEMORY_MIN_SIMILARITY,
    ) -> None:
        """Bind a store to a database and the embeddings model.

        Args:
            db: The Frigate database, with the sqlite-vec extension loaded.
            embedder: The embeddings client used to vectorize memories.
            min_similarity: How similar a memory must be to count as a match.
        """
        self.db = db
        self.embedder = embedder
        self.min_similarity = min_similarity

    def _embed(self, text: str) -> np.ndarray:
        """Return the embedding of one text, or raise when none came back."""
        vectors = self.embedder.embed(texts=[text])

        if not vectors:
            raise AgentMemoryError("The embeddings model returned no vector.")

        vector = np.asarray(vectors[0], dtype=np.float32).flatten()

        if vector.size == 0:
            raise AgentMemoryError("The embeddings model returned an empty vector.")

        return vector

    def _contents(
        self, memory_ids: list[str], user: str, conversation_id: str
    ) -> dict[str, tuple[str, float]]:
        """Return the content and creation time of the given memories."""
        placeholders = ", ".join(["?"] * len(memory_ids))
        rows = self.db.execute_sql(
            f"""
            SELECT id, content, created_at
            FROM {MEMORY_TABLE}
            WHERE id IN ({placeholders})
                AND user = ?
                AND conversation_id = ?
            """,
            [*memory_ids, user, conversation_id],
        ).fetchall()

        return {str(row[0]): (str(row[1]), float(row[2])) for row in rows}

    def save(self, *, user: str, conversation_id: str, content: Any) -> MemoryEntry:
        """Store one memory for this user and conversation.

        Args:
            user: The user the memory belongs to.
            conversation_id: The conversation the memory belongs to.
            content: The text to remember.

        Returns:
            The stored memory.

        Raises:
            AgentMemoryError: If the content is unusable or the vector size does
                not match the memory table.
        """
        text = validate_memory_content(content)
        vector = self._embed(text)
        ensure_memory_tables(self.db, int(vector.size))

        memory_id = uuid.uuid4().hex
        created_at = time.time()

        # the content row and its vector have to land together, or a recall can
        # find a vector whose text is missing
        with self.db.upsert_lock:
            self.db.execute_write(
                f"""
                INSERT INTO {MEMORY_TABLE}(id, user, conversation_id, content, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (memory_id, user, conversation_id, text, created_at),
            )
            self.db.execute_write(
                f"""
                INSERT INTO {MEMORY_VEC_TABLE}(
                    {MEMORY_ID_COLUMN}, user, conversation_id, {MEMORY_EMBEDDING_COLUMN}
                )
                VALUES (?, ?, ?, ?)
                """,
                (memory_id, user, conversation_id, serialize(vector)),
            )

        logger.debug("Saved memory %s for user %s", memory_id, user)

        return MemoryEntry(
            id=memory_id,
            user=user,
            conversation_id=conversation_id,
            content=text,
            created_at=created_at,
        )

    def recall(
        self,
        *,
        user: str,
        conversation_id: str,
        query: Any,
        limit: Any = None,
    ) -> list[MemoryEntry]:
        """Return the memories of this user and conversation that match a query.

        Args:
            user: The user whose memories may be returned.
            conversation_id: The conversation whose memories may be returned.
            query: The text to search for.
            limit: How many memories to return at most.

        Returns:
            The matching memories, most similar first. Empty when nothing is
            similar enough, which is not an error.

        Raises:
            AgentMemoryError: If the query is unusable or the vector size does
                not match the memory table.
        """
        text = validate_memory_query(query)
        count = normalize_memory_limit(limit)
        vector = self._embed(text)
        ensure_memory_tables(self.db, int(vector.size))

        rows = self.db.execute_sql(
            f"""
            SELECT {MEMORY_ID_COLUMN}, distance
            FROM {MEMORY_VEC_TABLE}
            WHERE {MEMORY_EMBEDDING_COLUMN} MATCH ?
                AND k = ?
                AND user = ?
                AND conversation_id = ?
            ORDER BY distance
            """,
            (serialize(vector), count, user, conversation_id),
        ).fetchall()

        matches = [
            (str(row[0]), 1.0 - float(row[1]))
            for row in rows
            if 1.0 - float(row[1]) >= self.min_similarity
        ]

        if not matches:
            return []

        contents = self._contents(
            [memory_id for memory_id, _ in matches], user, conversation_id
        )
        entries: list[MemoryEntry] = []

        for memory_id, similarity in matches:
            stored = contents.get(memory_id)

            if stored is None:
                continue

            entries.append(
                MemoryEntry(
                    id=memory_id,
                    user=user,
                    conversation_id=conversation_id,
                    content=stored[0],
                    created_at=stored[1],
                    similarity=similarity,
                )
            )

        return entries

    def delete(self, *, user: str, conversation_id: str, memory_id: Any) -> bool:
        """Delete one memory of this user and conversation.

        Args:
            user: The user the memory has to belong to.
            conversation_id: The conversation the memory has to belong to.
            memory_id: The memory to delete.

        Returns:
            True when a memory was deleted, False when this scope has no such
            memory, which covers memories of other users and conversations.
        """
        if not isinstance(memory_id, str) or not memory_id:
            return False

        row = self.db.execute_sql(
            f"""
            SELECT id FROM {MEMORY_TABLE}
            WHERE id = ? AND user = ? AND conversation_id = ?
            """,
            (memory_id, user, conversation_id),
        ).fetchone()

        if row is None:
            return False

        with self.db.upsert_lock:
            self.db.execute_write(
                f"DELETE FROM {MEMORY_TABLE} WHERE id = ? AND user = ? AND conversation_id = ?",
                (memory_id, user, conversation_id),
            )
            self.db.execute_write(
                f"DELETE FROM {MEMORY_VEC_TABLE} WHERE {MEMORY_ID_COLUMN} = ?",
                (memory_id,),
            )

        logger.debug("Deleted memory %s for user %s", memory_id, user)

        return True

    def clear(self, *, user: str, conversation_id: str) -> int:
        """Delete every memory of this user and conversation.

        Args:
            user: The user whose memories are deleted.
            conversation_id: The conversation whose memories are deleted.

        Returns:
            How many memories were deleted.
        """
        rows = self.db.execute_sql(
            f"SELECT id FROM {MEMORY_TABLE} WHERE user = ? AND conversation_id = ?",
            (user, conversation_id),
        ).fetchall()
        memory_ids = [str(row[0]) for row in rows]

        if not memory_ids:
            return 0

        placeholders = ", ".join(["?"] * len(memory_ids))

        with self.db.upsert_lock:
            self.db.execute_write(
                f"""
                DELETE FROM {MEMORY_TABLE}
                WHERE id IN ({placeholders}) AND user = ? AND conversation_id = ?
                """,
                [*memory_ids, user, conversation_id],
            )

            # vec0 has no reliable multi-row delete, so the vectors go one by one
            for memory_id in memory_ids:
                self.db.execute_write(
                    f"DELETE FROM {MEMORY_VEC_TABLE} WHERE {MEMORY_ID_COLUMN} = ?",
                    (memory_id,),
                )

        logger.debug("Cleared %s memories for user %s", len(memory_ids), user)

        return len(memory_ids)
