"""Edge-local semantic embeddings, trigger evaluation, and face matching."""

from __future__ import annotations

import io
import logging
import threading
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image

from myVision.config.classification import SemanticSearchModelEnum
from myVision.const import MODEL_CACHE_DIR
from myVision.scale.embedding_pool import (
    EmbeddingLane,
    EmbeddingTask,
    EmbeddingWorkerPool,
)
from myVision.scale.semantic_scoring import semantic_search_model_version
from myVision.scale.vector import ModelVersion
from myVision.scale.vector_domains import (
    EdgeTriggerConfigCache,
    EdgeTriggerEvaluator,
    FaceIdentityDirectory,
    TriggerVectorConfig,
    build_trigger_vectors,
)

logger = logging.getLogger(__name__)

_EMBEDDING_CACHE_SIZE = 256
_FACE_TEMPLATE = np.array(
    [
        [38.2946, 51.6963],
        [73.5318, 51.5014],
        [56.0252, 71.7366],
        [41.5493, 92.3655],
        [70.7299, 92.2041],
    ],
    dtype=np.float32,
)
_FACE_TEMPLATE_SIZE = 112.0


class EdgeSemanticError(RuntimeError):
    """Raised when an edge semantic operation cannot be completed."""


class _NoopRequestor:
    """Requestor placeholder so edge embeddings avoid ZMQ dependencies."""

    def send_data(self, topic: str, data: Any) -> Any:
        return None

    def stop(self) -> None:
        return None


def _json_value(value: Any) -> Any:
    if is_dataclass(value):
        return asdict(value)
    return value


def _normalize_embedding(value: Any) -> list[float]:
    array = np.asarray(value, dtype=np.float32).reshape(-1)
    if array.size == 0:
        raise EdgeSemanticError("embedding model returned an empty vector")
    if not np.all(np.isfinite(array)):
        raise EdgeSemanticError("embedding model returned non-finite values")
    return [float(item) for item in array]


def _tokenizer_files_present(base: Path) -> bool:
    candidates = (base, base / "tokenizer")
    filenames = ("tokenizer_config.json", "tokenizer.json", "vocab.txt")
    for directory in candidates:
        if directory.is_dir() and any(
            (directory / filename).is_file() for filename in filenames
        ):
            return True
    return False


class EdgeSemanticRuntime:
    """Run embedding, trigger, and optional face matching on an edge node."""

    def __init__(
        self,
        config: Any,
        *,
        state_store: Any | None = None,
        face_directory: str | Path | None = None,
        allow_download: bool = False,
        semantic_enabled: bool | None = None,
        face_enabled: bool | None = None,
        text_embedder: Callable[[list[str]], Any] | None = None,
        vision_embedder: Callable[[list[Image.Image]], Any] | None = None,
        face_detector: Any | None = None,
        face_embedder: Any | None = None,
        background_workers: int = 2,
        interactive_workers: int = 1,
        max_pending_tasks: int = 256,
        batch_window: float = 0.005,
        max_batch_size: int = 8,
    ) -> None:
        self.config = config
        self._allow_download = bool(allow_download)
        self._lock = threading.RLock()
        self._text_embedder = text_embedder
        self._vision_embedder = vision_embedder
        self._face_detector = face_detector
        self._face_embedder = face_embedder
        self._face_directory_path = (
            Path(face_directory).expanduser() if face_directory is not None else None
        )
        self._face_dir: FaceIdentityDirectory | None = None
        self._face_model_version: ModelVersion | None = None

        semantic_cfg = getattr(config, "semantic_search", None)
        face_cfg = getattr(config, "face_recognition", None)
        self._semantic_enabled = (
            bool(semantic_cfg and semantic_cfg.enabled)
            if semantic_enabled is None
            else bool(semantic_enabled)
        )
        self._face_enabled = (
            bool(face_cfg and face_cfg.enabled)
            if face_enabled is None
            else bool(face_enabled)
        )
        self._model_cfg = self._resolve_semantic_model(semantic_cfg)
        self._semantic_enabled = self._semantic_enabled and self._model_cfg in (
            "jinav1",
            "jinav2",
        )
        self._model_version: ModelVersion | None = None
        if self._semantic_enabled:
            try:
                self._model_version = semantic_search_model_version(config)
            except Exception as exc:
                logger.warning("Unable to resolve edge semantic model version: %s", exc)
                self._semantic_enabled = False

        self._text_model: Any | None = None
        self._vision_model: Any | None = None
        self._jina_v2_model: Any | None = None
        self._thumbnail_cache: OrderedDict[str, list[float]] = OrderedDict()
        self._description_cache: OrderedDict[str, list[float]] = OrderedDict()
        self._camera_configs: dict[str, Mapping[str, Any]] = {}
        self._errors = 0
        self._trigger_config_errors = 0
        self._face_errors = 0
        self._trigger_cache: EdgeTriggerConfigCache | None = None
        self._trigger_evaluator: EdgeTriggerEvaluator | None = None
        self.attach_state_store(state_store)

        self._pool = EmbeddingWorkerPool(
            self._run_embedding_batch,
            background_workers=background_workers,
            interactive_workers=interactive_workers,
            max_pending_tasks=max_pending_tasks,
            batch_window=batch_window,
            max_batch_size=max_batch_size,
            name="edge-embedding",
        )

    @staticmethod
    def _resolve_semantic_model(semantic_cfg: Any) -> str | None:
        if semantic_cfg is None:
            return None
        raw = getattr(semantic_cfg, "model", None)
        if isinstance(raw, SemanticSearchModelEnum):
            return raw.value
        if raw is None:
            return "jinav1"
        return str(raw)

    @property
    def semantic_enabled(self) -> bool:
        return self._semantic_enabled

    @property
    def face_enabled(self) -> bool:
        return self._face_enabled

    @property
    def model_version(self) -> ModelVersion | None:
        return self._model_version

    @property
    def trigger_cache(self) -> EdgeTriggerConfigCache | None:
        return self._trigger_cache

    @property
    def trigger_evaluator(self) -> EdgeTriggerEvaluator | None:
        return self._trigger_evaluator

    def attach_state_store(self, state_store: Any | None) -> None:
        """Attach or replace the persistent state store for trigger configs."""
        with self._lock:
            self._state_store = state_store
            if state_store is None:
                self._trigger_cache = None
                self._trigger_evaluator = None
                return
            try:
                cache = EdgeTriggerConfigCache(state_store=state_store)
                self._trigger_cache = cache
                self._trigger_evaluator = EdgeTriggerEvaluator(cache)
            except Exception as exc:
                logger.warning("Unable to initialize edge trigger cache: %s", exc)
                self._trigger_cache = None
                self._trigger_evaluator = None

    def _model_cache_base(self) -> Path:
        return Path(MODEL_CACHE_DIR)

    def _require_jina_v1_files(self, kind: str) -> None:
        if self._allow_download:
            return
        cfg = self.config.semantic_search
        model_size = str(getattr(cfg, "model_size", "small"))
        base = self._model_cache_base() / "jinaai" / "jina-clip-v1"
        required: list[Path] = [base / "preprocessor_config.json"]
        if kind == "text":
            required.append(base / "text_model_fp16.onnx")
        else:
            filename = (
                "vision_model_fp16.onnx"
                if model_size == "large"
                else "vision_model_quantized.onnx"
            )
            required.append(base / filename)
        missing = [str(path) for path in required if not path.is_file()]
        if not _tokenizer_files_present(base):
            missing.append(str(base / "tokenizer"))
        if missing:
            raise EdgeSemanticError(
                "semantic model files are not cached locally: " + ", ".join(missing)
            )

    def _require_jina_v2_files(self) -> None:
        if self._allow_download:
            return
        cfg = self.config.semantic_search
        model_size = str(getattr(cfg, "model_size", "small"))
        base = self._model_cache_base() / "jinaai" / "jina-clip-v2"
        filename = (
            "model_fp16.onnx" if model_size == "large" else "model_quantized.onnx"
        )
        required: list[Path] = [
            base / filename,
            base / "preprocessor_config.json",
        ]
        missing = [str(path) for path in required if not path.is_file()]
        if not _tokenizer_files_present(base):
            missing.append(str(base / "tokenizer"))
        if missing:
            raise EdgeSemanticError(
                "semantic model files are not cached locally: " + ", ".join(missing)
            )

    def _ensure_text_model(self) -> Any:
        if self._text_embedder is not None:
            return self._text_embedder
        with self._lock:
            if self._text_embedder is not None:
                return self._text_embedder
            if not self._semantic_enabled:
                raise EdgeSemanticError("semantic search is not enabled")
            cfg = self.config.semantic_search
            model_size = str(getattr(cfg, "model_size", "small"))
            requestor = _NoopRequestor()
            try:
                if self._model_cfg == "jinav2":
                    self._require_jina_v2_files()
                    from myVision.embeddings.onnx.jina_v2_embedding import (
                        JinaV2Embedding,
                    )

                    device = getattr(cfg, "device", None) or (
                        "GPU" if model_size == "large" else "CPU"
                    )
                    self._jina_v2_model = JinaV2Embedding(
                        model_size=model_size,
                        requestor=requestor,
                        device=device,
                    )
                    self._text_embedder = lambda texts: self._jina_v2_model(
                        texts, embedding_type="text"
                    )
                else:
                    self._require_jina_v1_files("text")
                    from myVision.embeddings.onnx.jina_v1_embedding import (
                        JinaV1TextEmbedding,
                    )

                    self._text_model = JinaV1TextEmbedding(
                        model_size=model_size,
                        requestor=requestor,
                        device="CPU",
                    )
                    self._text_embedder = self._text_model
            except Exception as exc:
                raise EdgeSemanticError(
                    f"failed to initialize edge text embedder: {exc}"
                ) from exc
            return self._text_embedder

    def _ensure_vision_model(self) -> Any:
        if self._vision_embedder is not None:
            return self._vision_embedder
        with self._lock:
            if self._vision_embedder is not None:
                return self._vision_embedder
            if not self._semantic_enabled:
                raise EdgeSemanticError("semantic search is not enabled")
            cfg = self.config.semantic_search
            model_size = str(getattr(cfg, "model_size", "small"))
            requestor = _NoopRequestor()
            try:
                if self._model_cfg == "jinav2":
                    self._require_jina_v2_files()
                    from myVision.embeddings.onnx.jina_v2_embedding import (
                        JinaV2Embedding,
                    )

                    device = getattr(cfg, "device", None) or (
                        "GPU" if model_size == "large" else "CPU"
                    )
                    self._jina_v2_model = JinaV2Embedding(
                        model_size=model_size,
                        requestor=requestor,
                        device=device,
                    )
                    self._vision_embedder = lambda images: self._jina_v2_model(
                        images, embedding_type="vision"
                    )
                else:
                    self._require_jina_v1_files("vision")
                    from myVision.embeddings.onnx.jina_v1_embedding import (
                        JinaV1ImageEmbedding,
                    )

                    device = getattr(cfg, "device", None) or (
                        "GPU" if model_size == "large" else "CPU"
                    )
                    self._vision_model = JinaV1ImageEmbedding(
                        model_size=model_size,
                        requestor=requestor,
                        device=device,
                    )
                    self._vision_embedder = self._vision_model
            except Exception as exc:
                raise EdgeSemanticError(
                    f"failed to initialize edge vision embedder: {exc}"
                ) from exc
            return self._vision_embedder

    def _embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        model = self._ensure_text_model()
        try:
            raw = model(list(texts))
        except Exception as exc:
            raise EdgeSemanticError(f"text embedding failed: {exc}") from exc
        if isinstance(raw, np.ndarray):
            if raw.ndim == 1:
                raw = raw.reshape(1, -1)
            values = list(raw)
        else:
            values = list(raw)
        if len(values) != len(texts):
            raise EdgeSemanticError(
                "text embedding model returned an unexpected result count"
            )
        return [_normalize_embedding(value) for value in values]

    def _embed_images(self, images: Sequence[bytes]) -> list[list[float]]:
        model = self._ensure_vision_model()
        pil_images: list[Image.Image] = []
        for data in images:
            try:
                image = Image.open(io.BytesIO(data))
                image.load()
                pil_images.append(image.convert("RGB"))
            except Exception as exc:
                raise EdgeSemanticError(f"unable to decode image: {exc}") from exc
        try:
            raw = model(pil_images)
        except Exception as exc:
            raise EdgeSemanticError(f"image embedding failed: {exc}") from exc
        if isinstance(raw, np.ndarray):
            if raw.ndim == 1:
                raw = raw.reshape(1, -1)
            values = list(raw)
        else:
            values = list(raw)
        if len(values) != len(images):
            raise EdgeSemanticError(
                "vision embedding model returned an unexpected result count"
            )
        return [_normalize_embedding(value) for value in values]

    def _run_embedding_batch(self, tasks: Sequence[EmbeddingTask]) -> list[Any]:
        results: list[Any] = [None] * len(tasks)
        text_indices: list[int] = []
        text_inputs: list[str] = []
        thumbnail_indices: list[int] = []
        thumbnail_inputs: list[bytes] = []
        for index, task in enumerate(tasks):
            if task.operation == "text":
                text_indices.append(index)
                text_inputs.append(str(task.payload or ""))
            elif task.operation == "thumbnail":
                thumbnail_indices.append(index)
                thumbnail_inputs.append(bytes(task.payload or b""))
            else:
                raise ValueError(f"unsupported embedding operation '{task.operation}'")
        if text_inputs:
            text_vectors = self._embed_texts(text_inputs)
            for index, vector in zip(text_indices, text_vectors, strict=True):
                results[index] = vector
        if thumbnail_inputs:
            vision_vectors = self._embed_images(thumbnail_inputs)
            for index, vector in zip(thumbnail_indices, vision_vectors, strict=True):
                results[index] = vector
        return results

    def _submit(
        self,
        operation: str,
        payload: Any,
        *,
        lane: EmbeddingLane = EmbeddingLane.BACKGROUND,
        timeout: float | None = None,
    ) -> list[float]:
        task = EmbeddingTask(
            operation=operation,
            payload=payload,
            lane=lane,
            timeout=timeout,
            batch_key=operation,
        )
        try:
            future = self._pool.submit(task, timeout=timeout)
            result = future.result(timeout=timeout)
        except Exception as exc:
            self._errors += 1
            raise EdgeSemanticError(f"{operation} embedding failed: {exc}") from exc
        return _normalize_embedding(result)

    @staticmethod
    def _event_key(event_or_id: Any) -> str | None:
        if event_or_id is None:
            return None
        if hasattr(event_or_id, "event_id"):
            value = getattr(event_or_id, "event_id")
            return str(value) if value is not None else None
        return str(event_or_id)

    def _cache_vector(
        self, cache: OrderedDict[str, list[float]], key: str | None, vector: list[float]
    ) -> None:
        if key is None:
            return
        cache[key] = vector
        cache.move_to_end(key)
        while len(cache) > _EMBEDDING_CACHE_SIZE:
            cache.popitem(last=False)

    def embed_text(
        self,
        text: str,
        *,
        lane: EmbeddingLane = EmbeddingLane.BACKGROUND,
        timeout: float | None = None,
    ) -> list[float]:
        return self._submit("text", text, lane=lane, timeout=timeout)

    def embed_image(
        self,
        data: bytes,
        *,
        lane: EmbeddingLane = EmbeddingLane.BACKGROUND,
        timeout: float | None = None,
    ) -> list[float]:
        return self._submit("thumbnail", bytes(data), lane=lane, timeout=timeout)

    def embed_thumbnail(
        self,
        event_or_id: Any,
        thumbnail: bytes,
        *,
        upsert: bool = False,
        timeout: float | None = None,
    ) -> list[float]:
        key = self._event_key(event_or_id)
        if key is not None and not upsert:
            with self._lock:
                cached = self._thumbnail_cache.get(key)
                if cached is not None:
                    return list(cached)
        vector = self._submit(
            "thumbnail",
            bytes(thumbnail),
            lane=EmbeddingLane.BACKGROUND,
            timeout=timeout,
        )
        with self._lock:
            self._cache_vector(self._thumbnail_cache, key, vector)
        return vector

    def embed_description(
        self,
        event_or_id: Any,
        description: str,
        *,
        upsert: bool = False,
        timeout: float | None = None,
    ) -> list[float]:
        key = self._event_key(event_or_id)
        if key is not None and not upsert:
            with self._lock:
                cached = self._description_cache.get(key)
                if cached is not None:
                    return list(cached)
        vector = self._submit(
            "text",
            str(description),
            lane=EmbeddingLane.BACKGROUND,
            timeout=timeout,
        )
        with self._lock:
            self._cache_vector(self._description_cache, key, vector)
        return vector

    def cached_thumbnail_embedding(self, event_id: str | None) -> list[float] | None:
        if event_id is None:
            return None
        with self._lock:
            return self._thumbnail_cache.get(event_id)

    def cached_description_embedding(self, event_id: str | None) -> list[float] | None:
        if event_id is None:
            return None
        with self._lock:
            return self._description_cache.get(event_id)

    def configure_camera(
        self, camera_id: str, camera_config: Mapping[str, Any]
    ) -> Any | None:
        """Compile camera trigger definitions into versioned trigger vectors."""
        with self._lock:
            self._camera_configs[camera_id] = dict(camera_config)
        cache = self._trigger_cache
        if cache is None:
            return None
        semantic = camera_config.get("semantic_search")
        triggers = semantic.get("triggers") if isinstance(semantic, Mapping) else None
        if not isinstance(triggers, Mapping) or not triggers:
            try:
                cache.remove_config(camera_id)
            except Exception:
                pass
            return None
        if not self._semantic_enabled or self._model_version is None:
            return None
        embeddings: dict[str, Any] = {}
        try:
            for name, trigger in triggers.items():
                values = self._trigger_mapping(trigger)
                if not values:
                    continue
                enabled = bool(values.get("enabled", True))
                trigger_type = str(values.get("type", "description"))
                data = str(values.get("data", ""))
                if not data:
                    if enabled:
                        raise EdgeSemanticError(f"trigger '{name}' has no data")
                    continue
                try:
                    if trigger_type == "description":
                        embedding = self.embed_text(data)
                    else:
                        image_bytes = self._load_trigger_thumbnail(camera_id, data)
                        embedding = self.embed_image(image_bytes)
                except Exception as exc:
                    if enabled:
                        raise EdgeSemanticError(
                            f"unable to embed trigger '{name}': {exc}"
                        ) from exc
                    continue
                embeddings[str(name)] = embedding
            vectors = build_trigger_vectors(self._model_version, triggers, embeddings)
            existing = cache.get_config(camera_id)
            if existing is not None:
                candidate = TriggerVectorConfig(
                    camera_id=camera_id,
                    model=self._model_version,
                    triggers=vectors,
                    version=existing.version,
                )
                if (
                    existing.etag == candidate.etag
                    and existing.model == self._model_version
                ):
                    return None
                version = existing.version + 1
            else:
                version = 1
            config = TriggerVectorConfig(
                camera_id=camera_id,
                model=self._model_version,
                triggers=vectors,
                version=version,
            )
            return cache.apply_config(config)
        except Exception as exc:
            self._trigger_config_errors += 1
            raise EdgeSemanticError(
                f"unable to configure triggers for camera '{camera_id}': {exc}"
            ) from exc

    def remove_camera(self, camera_id: str) -> None:
        """Forget cached trigger and face configuration for a removed camera."""
        with self._lock:
            self._camera_configs.pop(camera_id, None)
        cache = self._trigger_cache
        if cache is None:
            return
        try:
            cache.remove_config(camera_id)
        except Exception as err:
            logger.debug(
                "Unable to remove edge trigger config for %s: %s",
                camera_id,
                err,
            )

    @staticmethod
    def _trigger_mapping(value: Any) -> Mapping[str, Any] | None:
        if isinstance(value, Mapping):
            return value
        mapping: dict[str, Any] = {}
        for key in ("type", "data", "threshold", "friendly_name", "enabled", "actions"):
            if hasattr(value, key):
                mapping[key] = getattr(value, key)
        return mapping or None

    def _load_trigger_thumbnail(self, camera_id: str, data: str) -> bytes:
        candidates: list[Path] = [Path(data)]
        try:
            from myVision.const import TRIGGER_DIR

            trigger_root = Path(TRIGGER_DIR)
            candidates.extend(
                [
                    trigger_root / camera_id / data,
                    trigger_root / data,
                    trigger_root / camera_id / f"{data}.webp",
                    trigger_root / f"{data}.webp",
                ]
            )
        except Exception:
            pass
        for candidate in candidates:
            try:
                if candidate.is_file():
                    return candidate.read_bytes()
            except OSError:
                continue
        raise EdgeSemanticError(f"trigger thumbnail '{data}' was not found")

    def evaluate_event(
        self,
        event_id: str,
        camera_id: str,
        *,
        thumbnail: bytes | None = None,
        description: str | None = None,
        model: ModelVersion | None = None,
    ) -> tuple[Any, ...]:
        evaluator = self._trigger_evaluator
        if evaluator is None:
            return ()
        model_version = model or self._model_version
        if model_version is None:
            return ()
        thumbnail_embedding = self.cached_thumbnail_embedding(event_id)
        description_embedding = self.cached_description_embedding(event_id)
        try:
            if thumbnail is not None and thumbnail_embedding is None:
                thumbnail_embedding = self.embed_thumbnail(event_id, thumbnail)
            if description and description_embedding is None:
                description_embedding = self.embed_description(event_id, description)
            if thumbnail_embedding is None and description_embedding is None:
                return ()
            return evaluator.evaluate(
                camera_id,
                thumbnail_embedding=thumbnail_embedding,
                description_embedding=description_embedding,
                model=model_version,
            )
        except Exception as exc:
            raise EdgeSemanticError(
                f"trigger evaluation failed for camera '{camera_id}': {exc}"
            ) from exc

    def _ensure_face_detector(self) -> Any:
        if self._face_detector is not None:
            return self._face_detector
        with self._lock:
            if self._face_detector is not None:
                return self._face_detector
            try:
                from myVision.data_processing.common.face.detector import (
                    FaceDetector,
                )

                self._face_detector = FaceDetector()
            except Exception as exc:
                raise EdgeSemanticError(
                    f"unable to initialize face detector: {exc}"
                ) from exc
            return self._face_detector

    def _face_model(self) -> tuple[ModelVersion, int]:
        face_cfg = getattr(self.config, "face_recognition", None)
        model_size = str(getattr(face_cfg, "model_size", "small"))
        if model_size == "large":
            return (
                ModelVersion(
                    model_id="arcface",
                    model_version="1",
                    dimensions=512,
                    preprocessing_version="face-embedding-v1",
                ),
                112,
            )
        return (
            ModelVersion(
                model_id="facenet",
                model_version="1",
                dimensions=128,
                preprocessing_version="face-embedding-v1",
            ),
            160,
        )

    def _ensure_face_embedder(self) -> tuple[Any, int]:
        if self._face_embedder is not None:
            with self._lock:
                if self._face_model_version is None:
                    self._face_model_version, input_size = self._face_model()
                else:
                    input_size = (
                        112 if self._face_model_version.model_id == "arcface" else 160
                    )
            return self._face_embedder, input_size
        with self._lock:
            if self._face_embedder is not None:
                input_size = (
                    112
                    if self._face_model_version
                    and self._face_model_version.model_id == "arcface"
                    else 160
                )
                return self._face_embedder, input_size
            self._face_model_version, input_size = self._face_model()
            try:
                if self._face_model_version.model_id == "arcface":
                    from myVision.embeddings.onnx.face_embedding import (
                        ArcfaceEmbedding,
                    )

                    self._face_embedder = ArcfaceEmbedding(self.config.face_recognition)
                else:
                    from myVision.embeddings.onnx.face_embedding import (
                        FaceNetEmbedding,
                    )

                    self._face_embedder = FaceNetEmbedding()
            except Exception as exc:
                raise EdgeSemanticError(
                    f"unable to initialize face embedder: {exc}"
                ) from exc
            return self._face_embedder, input_size

    def _ensure_face_directory(self) -> FaceIdentityDirectory | None:
        if self._face_dir is not None:
            return self._face_dir
        if self._face_directory_path is None:
            return None
        model, _ = self._face_model()
        with self._lock:
            if self._face_dir is not None:
                return self._face_dir
            try:
                self._face_dir = FaceIdentityDirectory(self._face_directory_path, model)
            except Exception as exc:
                raise EdgeSemanticError(
                    f"unable to initialize face identity directory: {exc}"
                ) from exc
            return self._face_dir

    @staticmethod
    def _align_face(
        crop: np.ndarray, landmarks: Any | None, output_size: int
    ) -> np.ndarray | None:
        if landmarks is None:
            return None
        points = np.asarray(landmarks, dtype=np.float32).reshape(-1, 2)
        if points.shape[0] != 5:
            return None
        target = _FACE_TEMPLATE * (output_size / _FACE_TEMPLATE_SIZE)
        matrix, _ = cv2.estimateAffinePartial2D(
            points, target.astype(np.float32), method=cv2.LMEDS
        )
        if matrix is None:
            return None
        return cv2.warpAffine(
            crop,
            matrix,
            (output_size, output_size),
            flags=cv2.INTER_CUBIC,
        )

    def match_faces(
        self,
        frame: bytes,
        *,
        camera_id: str | None = None,
        min_area: int | None = None,
        detection_threshold: float | None = None,
        recognition_threshold: float | None = None,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        """Detect faces in a frame and match them to the local identity directory."""
        if not self._face_enabled:
            return []
        face_cfg = getattr(self.config, "face_recognition", None)
        camera_face_cfg: Mapping[str, Any] | None = None
        if camera_id is not None:
            with self._lock:
                camera_config = self._camera_configs.get(camera_id)
            if isinstance(camera_config, Mapping):
                raw_face = camera_config.get("face_recognition")
                if isinstance(raw_face, Mapping):
                    camera_face_cfg = raw_face
            if camera_face_cfg is None or not bool(
                camera_face_cfg.get("enabled", False)
            ):
                return []
        if min_area is None:
            if camera_face_cfg is not None:
                min_area = int(
                    camera_face_cfg.get("min_area", getattr(face_cfg, "min_area", 0))
                )
            else:
                min_area = int(getattr(face_cfg, "min_area", 0))
        if detection_threshold is None:
            detection_threshold = float(getattr(face_cfg, "detection_threshold", 0.7))
        if recognition_threshold is None:
            recognition_threshold = float(
                getattr(face_cfg, "recognition_threshold", 0.9)
            )
        try:
            directory = self._ensure_face_directory()
            if directory is None or directory.count() == 0:
                return []
            detector = self._ensure_face_detector()
            embedder, input_size = self._ensure_face_embedder()
            image = cv2.imdecode(np.frombuffer(frame, dtype=np.uint8), cv2.IMREAD_COLOR)
            if image is None:
                return []
            detections = detector.detect_all(image, threshold=detection_threshold)
        except Exception as exc:
            self._face_errors += 1
            raise EdgeSemanticError(f"face detection failed: {exc}") from exc

        results: list[dict[str, Any]] = []
        for detection in detections:
            face = getattr(detection, "face", None)
            if face is None or len(face) < 4:
                continue
            x1, y1, x2, y2 = (int(round(float(value))) for value in face[:4])
            x1, y1 = max(0, x1), max(0, y1)
            x2, y2 = min(image.shape[1], x2), min(image.shape[0], y2)
            if x2 <= x1 or y2 <= y1:
                continue
            if (x2 - x1) * (y2 - y1) < min_area:
                continue
            crop = image[y1:y2, x1:x2]
            try:
                landmarks = detector.get_face_landmarks(crop, threshold=0.5)
                aligned = self._align_face(crop, landmarks, input_size)
                if aligned is None:
                    continue
                raw = embedder([aligned])
                if isinstance(raw, np.ndarray):
                    if raw.ndim >= 2:
                        raw = raw[0]
                    embedding = _normalize_embedding(raw)
                else:
                    embedding = _normalize_embedding(raw[0])
                matches = directory.match(
                    embedding,
                    threshold=recognition_threshold,
                    limit=limit,
                )
            except Exception as exc:
                self._face_errors += 1
                logger.debug("Face match failed for a detection: %s", exc)
                continue
            for match in matches:
                item = match.to_dict()
                item["box"] = [x1, y1, x2, y2]
                results.append(item)
        return results

    def stats(self) -> dict[str, Any]:
        pool_stats = self._pool.stats()
        with self._lock:
            trigger_count = 0
            if self._trigger_cache is not None:
                try:
                    trigger_count = len(self._trigger_cache.list_configs())
                except Exception:
                    trigger_count = 0
            face_count = 0
            if self._face_dir is not None:
                try:
                    face_count = self._face_dir.count()
                except Exception:
                    face_count = 0
            return {
                "semantic_enabled": self._semantic_enabled,
                "face_enabled": self._face_enabled,
                "model_version": _json_value(self._model_version),
                "allow_download": self._allow_download,
                "text_model_loaded": self._text_embedder is not None,
                "vision_model_loaded": self._vision_embedder is not None,
                "face_model_loaded": self._face_embedder is not None,
                "trigger_configs": trigger_count,
                "face_identities": face_count,
                "errors": self._errors,
                "trigger_config_errors": self._trigger_config_errors,
                "face_errors": self._face_errors,
                "embedding_pool": _json_value(pool_stats),
            }

    def close(self) -> None:
        try:
            self._pool.shutdown(wait=True)
        except Exception:
            pass
        finally:
            try:
                self._pool.close()
            except Exception:
                pass


def build_edge_semantic_runtime(
    config: Any,
    *,
    root_dir: str | Path | None = None,
    state_store: Any | None = None,
    allow_download: bool = False,
    **kwargs: Any,
) -> EdgeSemanticRuntime | None:
    """Build an edge semantic runtime only when a related feature is configured."""
    semantic_cfg = getattr(config, "semantic_search", None)
    face_cfg = getattr(config, "face_recognition", None)
    cameras = getattr(config, "cameras", {}) or {}
    has_triggers = False
    for camera in cameras.values():
        semantic = getattr(camera, "semantic_search", None)
        triggers = getattr(semantic, "triggers", None)
        if triggers:
            has_triggers = True
            break
    semantic_enabled = bool(semantic_cfg and semantic_cfg.enabled)
    face_enabled = bool(face_cfg and face_cfg.enabled)
    if not (semantic_enabled or has_triggers or face_enabled):
        return None
    model_cfg = getattr(semantic_cfg, "model", "jinav1")
    if isinstance(model_cfg, SemanticSearchModelEnum):
        model_value = model_cfg.value
    else:
        model_value = str(model_cfg or "jinav1")
    if semantic_enabled and model_value not in ("jinav1", "jinav2"):
        logger.warning(
            "Edge semantic search supports only jinav1/jinav2 models, got %s",
            model_value,
        )
    face_directory = Path(root_dir) / "faces" if root_dir is not None else None
    try:
        return EdgeSemanticRuntime(
            config,
            state_store=state_store,
            face_directory=face_directory,
            allow_download=allow_download,
            **kwargs,
        )
    except Exception as exc:
        logger.warning("Unable to initialize edge semantic runtime: %s", exc)
        return None
