"""Peewee migrations -- 045_create_chat_attachments.py.

Creates the registry of media files uploaded by users for chat messages,
including pending uploads awaiting a message and bound conversation attachments.
"""

import peewee as pw

SQL = pw.SQL


def migrate(migrator, database, fake=False, **kwargs):
    migrator.sql(
        'CREATE TABLE IF NOT EXISTS "chatattachment" ('
        '"id" VARCHAR(32) NOT NULL PRIMARY KEY, '
        '"user" VARCHAR(30) NOT NULL, '
        '"conversation_id" VARCHAR(32), '
        '"message_id" VARCHAR(32), '
        '"kind" VARCHAR(20) NOT NULL, '
        '"name" VARCHAR(200) NOT NULL, '
        '"media_type" VARCHAR(100) NOT NULL, '
        '"storage_path" VARCHAR(500) NOT NULL, '
        '"size_bytes" INTEGER NOT NULL DEFAULT 0, '
        "\"status\" VARCHAR(20) NOT NULL DEFAULT 'pending', "
        '"preview" TEXT, '
        '"created_at" DATETIME NOT NULL, '
        '"expires_at" DATETIME)'
    )
    migrator.sql(
        'CREATE INDEX IF NOT EXISTS "chatattachment_user" '
        'ON "chatattachment" ("user")'
    )
    migrator.sql(
        'CREATE INDEX IF NOT EXISTS "chatattachment_conversation_created" '
        'ON "chatattachment" ("conversation_id", "created_at")'
    )
    migrator.sql(
        'CREATE INDEX IF NOT EXISTS "chatattachment_message" '
        'ON "chatattachment" ("message_id")'
    )
    migrator.sql(
        'CREATE INDEX IF NOT EXISTS "chatattachment_status" '
        'ON "chatattachment" ("status")'
    )
    migrator.sql(
        'CREATE INDEX IF NOT EXISTS "chatattachment_expires_at" '
        'ON "chatattachment" ("expires_at")'
    )


def rollback(migrator, database, fake=False, **kwargs):
    migrator.sql('DROP TABLE IF EXISTS "chatattachment"')
