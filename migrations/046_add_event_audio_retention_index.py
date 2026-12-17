"""Peewee migrations -- 046_add_event_audio_retention_index.py.

Adds a composite (camera, end_time, start_time) index to speed up audio event
overlap lookups used by recording retention and cleanup.
"""

import peewee as pw

SQL = pw.SQL


def migrate(migrator, database, fake=False, **kwargs):
    migrator.sql(
        'CREATE INDEX IF NOT EXISTS "event_camera_end_time" '
        'ON "event" ("camera", "end_time", "start_time")'
    )


def rollback(migrator, database, fake=False, **kwargs):
    migrator.sql('DROP INDEX IF EXISTS "event_camera_end_time"')
