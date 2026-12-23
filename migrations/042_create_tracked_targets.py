"""Peewee migrations -- 042_create_tracked_targets.py.

Creates the tracked target watchlist and its hit history.
"""

import peewee as pw

SQL = pw.SQL


def migrate(migrator, database, fake=False, **kwargs):
    migrator.sql(
        'CREATE TABLE IF NOT EXISTS "trackedtarget" ('
        '"id" VARCHAR(32) NOT NULL PRIMARY KEY, '
        '"name" VARCHAR(100) NOT NULL, '
        '"kind" VARCHAR(10) NOT NULL, '
        '"enabled" INTEGER NOT NULL DEFAULT 1, '
        '"cameras" TEXT NOT NULL, '
        '"face_name" VARCHAR(100), '
        '"plate_pattern" VARCHAR(32), '
        '"match_mode" VARCHAR(10) NOT NULL DEFAULT \'exact\', '
        '"match_distance" INTEGER, '
        '"cooldown" INTEGER NOT NULL DEFAULT 60, '
        '"notify" INTEGER NOT NULL DEFAULT 1, '
        '"thumbnail_path" VARCHAR(500), '
        '"notes" TEXT, '
        '"created_at" DATETIME NOT NULL, '
        '"updated_at" DATETIME NOT NULL)'
    )
    migrator.sql(
        'CREATE INDEX IF NOT EXISTS "trackedtarget_enabled" '
        'ON "trackedtarget" ("enabled")'
    )

    migrator.sql(
        'CREATE TABLE IF NOT EXISTS "trackedtargethit" ('
        '"id" VARCHAR(32) NOT NULL PRIMARY KEY, '
        '"target_id" VARCHAR(32) NOT NULL, '
        '"camera" VARCHAR(20) NOT NULL, '
        '"event_id" VARCHAR(30), '
        '"object_id" VARCHAR(30), '
        '"kind" VARCHAR(10) NOT NULL, '
        '"value" VARCHAR(100) NOT NULL, '
        '"score" REAL, '
        '"snapshot_path" VARCHAR(500), '
        '"timestamp" DATETIME NOT NULL)'
    )
    migrator.sql(
        'CREATE INDEX IF NOT EXISTS "trackedtargethit_target_id_timestamp" '
        'ON "trackedtargethit" ("target_id", "timestamp")'
    )
    migrator.sql(
        'CREATE INDEX IF NOT EXISTS "trackedtargethit_camera_timestamp" '
        'ON "trackedtargethit" ("camera", "timestamp")'
    )


def rollback(migrator, database, fake=False, **kwargs):
    migrator.sql('DROP TABLE IF EXISTS "trackedtargethit"')
    migrator.sql('DROP TABLE IF EXISTS "trackedtarget"')
