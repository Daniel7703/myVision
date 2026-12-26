"""Single-node to cluster configuration and metadata migration tool."""

from __future__ import annotations

import argparse
import copy
import datetime
import hashlib
import json
import logging
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
from typing import Any, cast

from peewee import SqliteDatabase
from peewee_migrate import Router
from ruamel.yaml import YAML

logger = logging.getLogger(__name__)

_MANIFEST_VERSION = 1
_EXCLUDED_SOURCE_TABLES = frozenset({"migratehistory"})
_EXCLUDED_PREFIXES = ("sqlite_", "scale_")


class MigrationError(RuntimeError):
    """Base error for single-node to cluster migration operations."""


class InvalidMigrationInputError(MigrationError, ValueError):
    """Raised when migration inputs or source state are invalid."""


class MigrationConflictError(MigrationError):
    """Raised when source and control-plane state cannot be merged safely."""


class RollbackError(MigrationError):
    """Raised when a migration cannot be rolled back safely."""


@dataclass(frozen=True)
class MigrationResult:
    manifest_path: Path
    migration_directory: Path
    source_config_path: Path
    source_database_path: Path
    control_plane_config_path: Path
    control_plane_database_path: Path
    node_id: str
    site_id: str
    control_plane_url: str
    metadata_stats: dict[str, dict[str, int]]
    skipped_tables: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": "migrated",
            "manifest_path": str(self.manifest_path),
            "migration_directory": str(self.migration_directory),
            "source_config": str(self.source_config_path),
            "source_database": str(self.source_database_path),
            "control_plane_config": str(self.control_plane_config_path),
            "control_plane_database": str(self.control_plane_database_path),
            "node_id": self.node_id,
            "site_id": self.site_id,
            "control_plane_url": self.control_plane_url,
            "metadata_stats": self.metadata_stats,
            "skipped_tables": list(self.skipped_tables),
        }


@dataclass(frozen=True)
class RollbackResult:
    manifest_path: Path
    restored_paths: tuple[str, ...]
    removed_paths: tuple[str, ...]
    already_rolled_back: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": "rolled-back",
            "manifest_path": str(self.manifest_path),
            "restored_paths": list(self.restored_paths),
            "removed_paths": list(self.removed_paths),
            "already_rolled_back": self.already_rolled_back,
        }


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _yaml_parser() -> YAML:
    parser = YAML(typ="rt")
    parser.preserve_quotes = True
    parser.width = 4096
    return parser


def _load_yaml_mapping(path: Path, *, label: str) -> Any:
    text = path.read_text(encoding="utf-8")
    try:
        loaded = _yaml_parser().load(text)
    except Exception as err:
        raise InvalidMigrationInputError(f"{label} is not valid YAML: {err}") from err
    if not isinstance(loaded, Mapping):
        raise InvalidMigrationInputError(f"{label} must contain a YAML mapping")
    return loaded


def _dump_yaml_text(data: Any) -> str:
    stream = StringIO()
    _yaml_parser().dump(data, stream)
    return stream.getvalue()


def _write_text_atomic(path: Path, text: str, *, mode_from: Path | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        mode_source = (
            mode_from if mode_from is not None and mode_from.exists() else path
        )
        if mode_source.exists():
            shutil.copymode(mode_source, temporary_path)
        os.replace(temporary_path, path)
    except BaseException:
        temporary_path.unlink(missing_ok=True)
        raise


def _copy_file_atomic(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".tmp", dir=str(destination.parent)
    )
    os.close(descriptor)
    temporary_path = Path(temporary_name)
    try:
        shutil.copy2(source, temporary_path)
        os.replace(temporary_path, destination)
    except BaseException:
        temporary_path.unlink(missing_ok=True)
        raise


def _backup_database(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    source_connection = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    destination_connection = sqlite3.connect(str(destination))
    try:
        source_connection.backup(destination_connection)
        destination_connection.commit()
    finally:
        destination_connection.close()
        source_connection.close()


def _restore_database(backup: Path, destination: Path) -> None:
    for suffix in ("-wal", "-shm"):
        Path(f"{destination}{suffix}").unlink(missing_ok=True)
    _copy_file_atomic(backup, destination)


def _remove_sqlite_database(path: Path) -> None:
    path.unlink(missing_ok=True)
    for suffix in ("-wal", "-shm", "-journal"):
        Path(f"{path}{suffix}").unlink(missing_ok=True)


def _resolve_path(value: str | os.PathLike[str], *, label: str) -> Path:
    if not str(value).strip():
        raise InvalidMigrationInputError(f"{label} must not be empty")
    return Path(value).expanduser().resolve()


def _validate_identifier(value: str, *, label: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise InvalidMigrationInputError(
            f"{label} must be non-empty without surrounding whitespace"
        )
    if len(value) > 128:
        raise InvalidMigrationInputError(f"{label} is too long")
    if any(character.isspace() or character in "/\\" for character in value):
        raise InvalidMigrationInputError(f"{label} contains invalid characters")
    return value


def _validate_control_plane_url(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InvalidMigrationInputError("control_plane_url must not be empty")
    normalized = value.strip()
    if not normalized.startswith(("ws://", "wss://", "http://", "https://")):
        raise InvalidMigrationInputError(
            "control_plane_url must use ws, wss, http, or https"
        )
    return normalized


def _ensure_mapping(parent: dict[str, Any] | Any, key: str) -> Any:
    current = parent.get(key)
    if current is None:
        current = {}
        parent[key] = current
    elif not isinstance(current, Mapping):
        raise InvalidMigrationInputError(f"'{key}' must be a mapping")
    return current


def _deployment_mode(data: Mapping[str, Any]) -> str:
    deployment = data.get("deployment")
    if not isinstance(deployment, Mapping):
        return "all-in-one"
    value = deployment.get("mode", "all-in-one")
    return str(value)


def _normalize_source_config(
    source_data: Any,
    *,
    source_database_path: Path,
    node_id: str,
    site_id: str,
    control_plane_url: str,
    signing_key: str | None,
) -> Any:
    normalized = copy.deepcopy(source_data)
    cameras = _ensure_mapping(normalized, "cameras")
    sites = _ensure_mapping(normalized, "sites")
    if not sites:
        sites[site_id] = {"name": site_id}
    elif site_id not in sites:
        sites[site_id] = {"name": site_id}

    for camera_name, camera in cameras.items():
        if not isinstance(camera, Mapping):
            raise InvalidMigrationInputError(
                f"camera '{camera_name}' must be a mapping"
            )
        camera_site = camera.get("site")
        if camera_site is None or camera_site == "":
            cast(dict[str, Any], camera)["site"] = site_id
        elif camera_site != site_id:
            raise MigrationConflictError(
                f"camera '{camera_name}' belongs to site '{camera_site}', "
                f"but the edge node site is '{site_id}'; one edge node can only "
                "serve cameras from one site"
            )

    deployment = _ensure_mapping(normalized, "deployment")
    deployment["mode"] = "edge-agent"
    deployment["node_id"] = node_id
    deployment["control_plane_url"] = control_plane_url
    if signing_key:
        media_access = _ensure_mapping(deployment, "media_access")
        media_access["signing_key"] = signing_key
    database = _ensure_mapping(normalized, "database")
    database["path"] = str(source_database_path)
    return normalized


def _merge_control_plane_config(
    target_data: Any | None,
    source_data: Mapping[str, Any],
    *,
    normalized_source: Mapping[str, Any],
    control_plane_database_path: Path,
    node_id: str,
    site_id: str,
    capabilities: list[str],
) -> Any:
    if target_data is None:
        merged = copy.deepcopy(normalized_source)
        deployment = _ensure_mapping(merged, "deployment")
        deployment.pop("node_id", None)
        deployment.pop("control_plane_url", None)
        deployment["mode"] = "control-plane"
    else:
        merged = copy.deepcopy(target_data)
        deployment = _ensure_mapping(merged, "deployment")
        deployment["mode"] = "control-plane"

    sites = _ensure_mapping(merged, "sites")
    target_sites = copy.deepcopy(source_data.get("sites") or {})
    if not isinstance(target_sites, Mapping):
        target_sites = {}
    for site_name, site_value in target_sites.items():
        if site_name in sites and sites[site_name] != site_value:
            raise MigrationConflictError(
                f"site '{site_name}' already exists in the control-plane "
                "configuration with a different definition"
            )
        if site_name not in sites:
            sites[site_name] = copy.deepcopy(site_value)
    if site_id not in sites:
        sites[site_id] = {"name": site_id}

    cameras = _ensure_mapping(merged, "cameras")
    source_cameras = normalized_source.get("cameras") or {}
    if isinstance(source_cameras, Mapping):
        for camera_name, camera_value in source_cameras.items():
            if camera_name in cameras and cameras[camera_name] != camera_value:
                raise MigrationConflictError(
                    f"camera '{camera_name}' already exists in the "
                    "control-plane configuration with a different definition"
                )
            if camera_name not in cameras:
                cameras[camera_name] = copy.deepcopy(camera_value)

    edge_nodes = _ensure_mapping(merged, "edge_nodes")
    existing_node = edge_nodes.get(node_id)
    if existing_node is not None:
        if not isinstance(existing_node, Mapping):
            raise MigrationConflictError(f"edge node '{node_id}' is invalid")
        existing_site = existing_node.get("site")
        if existing_site != site_id:
            raise MigrationConflictError(
                f"edge node '{node_id}' is already assigned to site "
                f"'{existing_site}' instead of '{site_id}'"
            )
        node_payload = cast(dict[str, Any], copy.deepcopy(existing_node))
        if capabilities and not node_payload.get("capabilities"):
            node_payload["capabilities"] = list(capabilities)
    else:
        node_payload = {"site": site_id}
        if capabilities:
            node_payload["capabilities"] = list(capabilities)
    edge_nodes[node_id] = node_payload

    database = _ensure_mapping(merged, "database")
    database["path"] = str(control_plane_database_path)
    return merged


def _apply_target_migrations(database_path: Path) -> None:
    database_path.parent.mkdir(parents=True, exist_ok=True)
    logging.getLogger("peewee_migrate").handlers.clear()
    migrate_database = SqliteDatabase(str(database_path))
    try:
        Router(migrate_database).run()
    finally:
        migrate_database.close()


def _table_columns(
    connection: sqlite3.Connection, schema: str, table: str
) -> list[str]:
    quoted_table = table.replace('"', '""')
    rows = connection.execute(
        f'PRAGMA {schema}."table_info"("{quoted_table}")'
    ).fetchall()
    return [str(row[1]) for row in rows]


def _metadata_source_tables(path: Path) -> list[str]:
    connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        rows = connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
        ).fetchall()
    finally:
        connection.close()
    tables: list[str] = []
    for (raw_name,) in rows:
        name = str(raw_name)
        if name in _EXCLUDED_SOURCE_TABLES:
            continue
        if any(name.startswith(prefix) for prefix in _EXCLUDED_PREFIXES):
            continue
        tables.append(name)
    return tables


def _merge_metadata(
    source_database_path: Path,
    target_database_path: Path,
) -> tuple[dict[str, dict[str, int]], tuple[str, ...]]:
    _apply_target_migrations(target_database_path)
    connection = sqlite3.connect(str(target_database_path))
    connection.row_factory = None
    stats: dict[str, dict[str, int]] = {}
    skipped: list[str] = []
    try:
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.execute(
            "ATTACH DATABASE ? AS migration_source", (str(source_database_path),)
        )
        target_tables = {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM main.sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        source_tables = _metadata_source_tables(source_database_path)
        connection.commit()
        connection.execute("BEGIN")
        for table in source_tables:
            if table not in target_tables:
                skipped.append(table)
                continue
            source_columns = _table_columns(connection, "migration_source", table)
            target_columns = set(_table_columns(connection, "main", table))
            common_columns = [
                column for column in source_columns if column in target_columns
            ]
            if not common_columns:
                skipped.append(table)
                continue
            quoted_table = table.replace('"', '""')
            quoted_columns = ", ".join(
                f'"{column.replace(chr(34), chr(34) * 2)}"' for column in common_columns
            )
            source_row = connection.execute(
                f'SELECT COUNT(*) FROM migration_source."{quoted_table}"'
            ).fetchone()
            source_rows = int(source_row[0]) if source_row is not None else 0
            before = connection.total_changes
            connection.execute(
                f'INSERT OR IGNORE INTO main."{quoted_table}" ({quoted_columns}) '
                f'SELECT {quoted_columns} FROM migration_source."{quoted_table}"'
            )
            inserted_rows = connection.total_changes - before
            stats[table] = {
                "source_rows": source_rows,
                "inserted_rows": inserted_rows,
                "skipped_rows": source_rows - inserted_rows,
            }
        connection.commit()
    except Exception as err:
        connection.rollback()
        raise MigrationError(f"failed to merge metadata: {err}") from err
    finally:
        connection.close()
    return stats, tuple(sorted(skipped))


def _write_manifest(path: Path, manifest: Mapping[str, Any]) -> None:
    _write_text_atomic(path, json.dumps(manifest, indent=2, sort_keys=True) + "\n")


def _restore_from_manifest(manifest: Mapping[str, Any]) -> tuple[list[str], list[str]]:
    restored: list[str] = []
    removed: list[str] = []
    backups = manifest.get("backups")
    if not isinstance(backups, Mapping):
        raise RollbackError("manifest is missing backup records")

    def backup_path(key: str) -> Path:
        raw = backups.get(key)
        if not isinstance(raw, str) or not raw:
            raise RollbackError(f"manifest is missing backup '{key}'")
        path = Path(raw)
        if not path.is_file():
            raise RollbackError(f"backup file is missing: {path}")
        return path

    source_config = Path(str(manifest["source_config"]))
    source_database = Path(str(manifest["source_database"]))
    target_config = Path(str(manifest["control_plane_config"]))
    target_database = Path(str(manifest["control_plane_database"]))

    restore_plan: list[tuple[str, Path, Path | None, bool]] = [
        (
            "source_config",
            backup_path("source_config"),
            source_config,
            True,
        ),
        (
            "source_database",
            backup_path("source_database"),
            source_database,
            True,
        ),
    ]
    if bool(manifest.get("control_plane_config_existed")):
        restore_plan.append(
            (
                "control_plane_config",
                backup_path("control_plane_config"),
                target_config,
                True,
            )
        )
    else:
        restore_plan.append(("control_plane_config", target_config, None, False))
    if bool(manifest.get("control_plane_database_existed")):
        restore_plan.append(
            (
                "control_plane_database",
                backup_path("control_plane_database"),
                target_database,
                True,
            )
        )
    else:
        restore_plan.append(("control_plane_database", target_database, None, False))

    for name, first, second, is_file_restore in restore_plan:
        if is_file_restore:
            assert second is not None
            _copy_file_atomic(first, second)
            restored.append(str(second))
        else:
            destination = first
            if destination.exists():
                destination.unlink()
            removed.append(str(destination))
            if name == "control_plane_database":
                for suffix in ("-wal", "-shm", "-journal"):
                    Path(f"{destination}{suffix}").unlink(missing_ok=True)
    return restored, removed


def migrate_single_node_to_cluster(
    source_config_path: str | os.PathLike[str],
    source_database_path: str | os.PathLike[str],
    control_plane_config_path: str | os.PathLike[str],
    control_plane_database_path: str | os.PathLike[str],
    *,
    node_id: str,
    site_id: str,
    control_plane_url: str,
    migration_directory: str | os.PathLike[str] | None = None,
    capabilities: list[str] | None = None,
) -> MigrationResult:
    """Migrate a single-node config and metadata store to a cluster layout.

    The source configuration is converted to an edge-agent configuration and
    registered as an edge node in the control-plane configuration. Historical
    metadata tables are merged into the control-plane SQLite database. A
    manifest and pre-migration backups allow rollback with
    :func:`rollback_single_node_migration`.
    """
    source_config = _resolve_path(source_config_path, label="source_config")
    source_database = _resolve_path(source_database_path, label="source_database")
    target_config = _resolve_path(
        control_plane_config_path, label="control_plane_config"
    )
    target_database = _resolve_path(
        control_plane_database_path, label="control_plane_database"
    )
    if source_config == target_config:
        raise InvalidMigrationInputError(
            "source and control-plane config paths must be different"
        )
    if source_database == target_database:
        raise InvalidMigrationInputError(
            "source and control-plane database paths must be different"
        )
    if not source_config.is_file():
        raise InvalidMigrationInputError(
            f"source config does not exist: {source_config}"
        )
    if not source_database.is_file():
        raise InvalidMigrationInputError(
            f"source database does not exist: {source_database}"
        )
    normalized_node_id = _validate_identifier(node_id, label="node_id")
    normalized_site_id = _validate_identifier(site_id, label="site_id")
    normalized_url = _validate_control_plane_url(control_plane_url)
    normalized_capabilities = sorted(
        {str(capability) for capability in (capabilities or []) if str(capability)}
    )

    source_data = _load_yaml_mapping(source_config, label="source config")
    source_mode = _deployment_mode(source_data)
    if source_mode != "all-in-one":
        raise InvalidMigrationInputError(
            f"source config deployment mode must be all-in-one, got '{source_mode}'"
        )

    if migration_directory is None:
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
        migration_directory_path = (
            source_database.parent
            / "cluster-migration"
            / f"{stamp}-{normalized_node_id}-{uuid.uuid4().hex[:8]}"
        )
    else:
        migration_directory_path = _resolve_path(
            migration_directory, label="migration_directory"
        )
    manifest_path = migration_directory_path / "manifest.json"
    if manifest_path.exists():
        raise MigrationConflictError(
            f"migration directory already contains a manifest: {manifest_path}"
        )
    backup_directory = migration_directory_path / "backup"
    backup_directory.mkdir(parents=True, exist_ok=True)

    target_config_existed = target_config.is_file()
    target_database_existed = target_database.is_file()
    target_data = (
        _load_yaml_mapping(target_config, label="control-plane config")
        if target_config_existed
        else None
    )
    signing_key: str | None = None
    media_access_candidate: Any = None
    if isinstance(target_data, Mapping):
        deployment = target_data.get("deployment")
        if isinstance(deployment, Mapping):
            media_access_candidate = deployment.get("media_access")
    if isinstance(media_access_candidate, Mapping):
        raw_key = media_access_candidate.get("signing_key")
        if isinstance(raw_key, str) and raw_key:
            signing_key = raw_key
    if signing_key is None:
        source_deployment = source_data.get("deployment")
        if isinstance(source_deployment, Mapping):
            source_media = source_deployment.get("media_access")
            if isinstance(source_media, Mapping):
                raw_key = source_media.get("signing_key")
                if isinstance(raw_key, str) and raw_key:
                    signing_key = raw_key

    normalized_source = _normalize_source_config(
        source_data,
        source_database_path=source_database,
        node_id=normalized_node_id,
        site_id=normalized_site_id,
        control_plane_url=normalized_url,
        signing_key=signing_key,
    )
    merged_target = _merge_control_plane_config(
        target_data,
        source_data,
        normalized_source=normalized_source,
        control_plane_database_path=target_database,
        node_id=normalized_node_id,
        site_id=normalized_site_id,
        capabilities=normalized_capabilities,
    )

    source_config_backup = backup_directory / "source-config.yml"
    source_database_backup = backup_directory / "source-database.sqlite"
    shutil.copy2(source_config, source_config_backup)
    _backup_database(source_database, source_database_backup)
    backups: dict[str, str] = {
        "source_config": str(source_config_backup),
        "source_database": str(source_database_backup),
    }
    if target_config_existed:
        target_config_backup = backup_directory / "control-plane-config.yml"
        shutil.copy2(target_config, target_config_backup)
        backups["control_plane_config"] = str(target_config_backup)
    if target_database_existed:
        target_database_backup = backup_directory / "control-plane-database.sqlite"
        _backup_database(target_database, target_database_backup)
        backups["control_plane_database"] = str(target_database_backup)

    manifest: dict[str, Any] = {
        "version": _MANIFEST_VERSION,
        "status": "in_progress",
        "created_at": datetime.datetime.now(datetime.UTC).isoformat(),
        "node_id": normalized_node_id,
        "site_id": normalized_site_id,
        "control_plane_url": normalized_url,
        "source_config": str(source_config),
        "source_database": str(source_database),
        "control_plane_config": str(target_config),
        "control_plane_database": str(target_database),
        "control_plane_config_existed": target_config_existed,
        "control_plane_database_existed": target_database_existed,
        "backups": backups,
        "before_sha256": {
            "source_config": _sha256(source_config_backup),
            "source_database": _sha256(source_database_backup),
        },
    }
    if target_config_existed:
        manifest["before_sha256"]["control_plane_config"] = _sha256(
            Path(backups["control_plane_config"])
        )
    if target_database_existed:
        manifest["before_sha256"]["control_plane_database"] = _sha256(
            Path(backups["control_plane_database"])
        )
    _write_manifest(manifest_path, manifest)

    try:
        metadata_stats, skipped_tables = _merge_metadata(
            source_database, target_database
        )
        _write_text_atomic(
            target_config,
            _dump_yaml_text(merged_target),
            mode_from=target_config if target_config_existed else source_config,
        )
        _write_text_atomic(
            source_config,
            _dump_yaml_text(normalized_source),
            mode_from=source_config,
        )
    except BaseException as err:
        logger.exception("Migration failed; restoring pre-migration files")
        try:
            restored, removed = _restore_from_manifest(manifest)
        except Exception as rollback_err:
            logger.exception("Automatic migration rollback failed")
            raise MigrationError(
                f"migration failed ({err}) and automatic rollback failed: {rollback_err}"
            ) from err
        manifest.update(
            {
                "status": "failed-rolled-back",
                "failed_at": datetime.datetime.now(datetime.UTC).isoformat(),
                "rollback_restored_paths": restored,
                "rollback_removed_paths": removed,
            }
        )
        _write_manifest(manifest_path, manifest)
        if isinstance(err, MigrationError):
            raise
        raise MigrationError(f"migration failed: {err}") from err

    manifest.update(
        {
            "status": "migrated",
            "completed_at": datetime.datetime.now(datetime.UTC).isoformat(),
            "metadata_stats": metadata_stats,
            "skipped_tables": list(skipped_tables),
            "after_sha256": {
                "source_config": _sha256(source_config),
                "source_database": _sha256(source_database),
                "control_plane_config": _sha256(target_config),
                "control_plane_database": _sha256(target_database),
            },
        }
    )
    _write_manifest(manifest_path, manifest)
    logger.info(
        "Migrated single node to edge node '%s' and merged %d metadata tables",
        normalized_node_id,
        len(metadata_stats),
    )
    return MigrationResult(
        manifest_path=manifest_path,
        migration_directory=migration_directory_path,
        source_config_path=source_config,
        source_database_path=source_database,
        control_plane_config_path=target_config,
        control_plane_database_path=target_database,
        node_id=normalized_node_id,
        site_id=normalized_site_id,
        control_plane_url=normalized_url,
        metadata_stats=metadata_stats,
        skipped_tables=skipped_tables,
    )


def rollback_single_node_migration(
    manifest_path: str | os.PathLike[str],
) -> RollbackResult:
    """Restore files backed up before a migration and mark it rolled back."""
    path = _resolve_path(manifest_path, label="manifest")
    if not path.is_file():
        raise RollbackError(f"migration manifest does not exist: {path}")
    try:
        manifest_value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as err:
        raise RollbackError(f"migration manifest is invalid: {err}") from err
    if not isinstance(manifest_value, dict):
        raise RollbackError("migration manifest must be a JSON object")
    status = manifest_value.get("status")
    if status == "rolled-back":
        return RollbackResult(
            manifest_path=path,
            restored_paths=(),
            removed_paths=(),
            already_rolled_back=True,
        )
    required_keys = (
        "source_config",
        "source_database",
        "control_plane_config",
        "control_plane_database",
        "backups",
    )
    for key in required_keys:
        if key not in manifest_value:
            raise RollbackError(f"migration manifest is missing '{key}'")

    restored, removed = _restore_from_manifest(manifest_value)
    manifest_value.update(
        {
            "status": "rolled-back",
            "rolled_back_at": datetime.datetime.now(datetime.UTC).isoformat(),
            "rollback_restored_paths": restored,
            "rollback_removed_paths": removed,
        }
    )
    _write_manifest(path, manifest_value)
    logger.info("Rolled back single-node migration recorded in %s", path)
    return RollbackResult(
        manifest_path=path,
        restored_paths=tuple(restored),
        removed_paths=tuple(removed),
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m myVision.scale.migration",
        description="Migrate a single-node Frigate deployment to a cluster "
        "control plane plus edge agent, with rollback support.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    migrate = subparsers.add_parser("migrate")
    migrate.add_argument("--source-config", required=True)
    migrate.add_argument("--source-database", required=True)
    migrate.add_argument("--control-plane-config", required=True)
    migrate.add_argument("--control-plane-database", required=True)
    migrate.add_argument("--node-id", required=True)
    migrate.add_argument("--site-id", required=True)
    migrate.add_argument("--control-plane-url", required=True)
    migrate.add_argument("--migration-dir", default=None)
    migrate.add_argument(
        "--capability",
        action="append",
        dest="capabilities",
        default=[],
        help="Edge node capability to record; may be passed multiple times.",
    )

    rollback = subparsers.add_parser("rollback")
    rollback.add_argument("--manifest", required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        if args.command == "migrate":
            result_dict = migrate_single_node_to_cluster(
                args.source_config,
                args.source_database,
                args.control_plane_config,
                args.control_plane_database,
                node_id=args.node_id,
                site_id=args.site_id,
                control_plane_url=args.control_plane_url,
                migration_directory=args.migration_dir,
                capabilities=args.capabilities,
            ).to_dict()
        else:
            result_dict = rollback_single_node_migration(args.manifest).to_dict()
    except MigrationError as err:
        print(
            json.dumps({"status": "error", "error": str(err)}, sort_keys=True),
            file=sys.stderr,
        )
        return 1
    print(json.dumps(result_dict, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
