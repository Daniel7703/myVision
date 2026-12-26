"""Peewee migrations -- 048_create_scale_vectors.py.

Creates the persistent event vector table with model identity, preprocessing
version, modality, and time partition columns. Vectors remain derived data and
do not alter existing event tables.
"""

import peewee as pw

SQL = pw.SQL


def migrate(migrator, database, fake=False, **kwargs):
    migrator.sql(
        'CREATE TABLE IF NOT EXISTS "eventvector" ('
        '"event_id" VARCHAR(64) NOT NULL, '
        '"site_id" VARCHAR(64) NOT NULL, '
        '"camera_id" VARCHAR(64) NOT NULL, '
        '"modality" VARCHAR(32) NOT NULL, '
        '"model_id" VARCHAR(128) NOT NULL, '
        '"model_version" VARCHAR(128) NOT NULL, '
        '"dimensions" INTEGER NOT NULL, '
        '"preprocessing_version" VARCHAR(64) NOT NULL, '
        '"embedding" BLOB NOT NULL, '
        '"event_time" REAL NOT NULL, '
        "\"label\" VARCHAR(128) NOT NULL DEFAULT '', "
        '"attributes" TEXT NOT NULL, '
        '"time_partition" VARCHAR(32) NOT NULL, '
        "PRIMARY KEY ("
        '"event_id", "modality", "model_id", "model_version", '
        '"dimensions", "preprocessing_version"))'
    )
    migrator.sql(
        'CREATE INDEX IF NOT EXISTS "eventvector_time_partition" '
        'ON "eventvector" ("time_partition")'
    )
    migrator.sql(
        'CREATE INDEX IF NOT EXISTS "eventvector_scope_time" '
        'ON "eventvector" ("site_id", "camera_id", "event_time")'
    )
    migrator.sql(
        'CREATE INDEX IF NOT EXISTS "eventvector_model_identity" '
        'ON "eventvector" ('
        '"model_id", "model_version", "dimensions", "preprocessing_version")'
    )


def rollback(migrator, database, fake=False, **kwargs):
    migrator.sql('DROP TABLE IF EXISTS "eventvector"')
