"""Peewee migrations -- 047_create_scale_topology.py.

Creates persistent topology tables for sites, edge nodes, camera placement,
node leases, and scoped capacity budgets. Existing camera configuration and
camera_groups display metadata stay untouched.
"""

import peewee as pw

SQL = pw.SQL


def migrate(migrator, database, fake=False, **kwargs):
    migrator.sql(
        'CREATE TABLE IF NOT EXISTS "site" ('
        '"site_id" VARCHAR(64) NOT NULL PRIMARY KEY, '
        '"name" VARCHAR(200), '
        '"semantic_search_enabled" INTEGER, '
        '"retention_days" INTEGER, '
        '"created_at" DATETIME NOT NULL, '
        '"updated_at" DATETIME NOT NULL)'
    )

    migrator.sql(
        'CREATE TABLE IF NOT EXISTS "edgenode" ('
        '"node_id" VARCHAR(64) NOT NULL PRIMARY KEY, '
        '"site_id" VARCHAR(64), '
        "\"version\" VARCHAR(64) NOT NULL DEFAULT '0.0.0', "
        '"capabilities" TEXT NOT NULL, '
        '"healthy" INTEGER NOT NULL DEFAULT 1, '
        '"cordoned" INTEGER NOT NULL DEFAULT 0, '
        '"draining" INTEGER NOT NULL DEFAULT 0, '
        '"registered_at" DATETIME NOT NULL, '
        '"last_heartbeat_at" DATETIME, '
        '"updated_at" DATETIME NOT NULL)'
    )
    migrator.sql(
        'CREATE INDEX IF NOT EXISTS "edgenode_site_id" ON "edgenode" ("site_id")'
    )

    migrator.sql(
        'CREATE TABLE IF NOT EXISTS "cameraplacement" ('
        '"camera_id" VARCHAR(64) NOT NULL PRIMARY KEY, '
        '"site_id" VARCHAR(64) NOT NULL, '
        '"node_id" VARCHAR(64), '
        '"epoch" INTEGER NOT NULL DEFAULT 0, '
        '"lease_expires_at" DATETIME, '
        '"created_at" DATETIME NOT NULL, '
        '"updated_at" DATETIME NOT NULL)'
    )
    migrator.sql(
        'CREATE INDEX IF NOT EXISTS "cameraplacement_site_id" '
        'ON "cameraplacement" ("site_id")'
    )
    migrator.sql(
        'CREATE INDEX IF NOT EXISTS "cameraplacement_node_id" '
        'ON "cameraplacement" ("node_id")'
    )

    migrator.sql(
        'CREATE TABLE IF NOT EXISTS "nodelease" ('
        '"node_id" VARCHAR(64) NOT NULL PRIMARY KEY, '
        '"lease_token" VARCHAR(64) NOT NULL, '
        '"epoch" INTEGER NOT NULL DEFAULT 0, '
        '"expires_at" DATETIME NOT NULL, '
        '"last_heartbeat_at" DATETIME NOT NULL, '
        '"released" INTEGER NOT NULL DEFAULT 0, '
        '"updated_at" DATETIME NOT NULL)'
    )
    migrator.sql(
        'CREATE INDEX IF NOT EXISTS "nodelease_expires_at" '
        'ON "nodelease" ("expires_at")'
    )

    migrator.sql(
        'CREATE TABLE IF NOT EXISTS "capacitybudget" ('
        '"scope_type" VARCHAR(16) NOT NULL, '
        '"scope_id" VARCHAR(64) NOT NULL, '
        '"max_cameras" INTEGER, '
        '"max_event_rate" REAL, '
        '"max_embedding_rate" REAL, '
        '"max_storage_bytes" INTEGER, '
        '"max_accelerator_slots" INTEGER, '
        '"reserved_ratio" REAL NOT NULL DEFAULT 0.3, '
        '"updated_at" DATETIME NOT NULL, '
        'PRIMARY KEY ("scope_type", "scope_id"))'
    )


def rollback(migrator, database, fake=False, **kwargs):
    migrator.sql('DROP TABLE IF EXISTS "capacitybudget"')
    migrator.sql('DROP TABLE IF EXISTS "nodelease"')
    migrator.sql('DROP TABLE IF EXISTS "cameraplacement"')
    migrator.sql('DROP TABLE IF EXISTS "edgenode"')
    migrator.sql('DROP TABLE IF EXISTS "site"')
