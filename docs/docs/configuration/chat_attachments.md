---
id: chat_attachments
title: Chat Attachments
---

Chat attachments let users upload images and videos for analysis in a conversation. Files are stored on disk under `BASE_DIR/chat-attachments/<attachment_id>/` and tracked in the `ChatAttachment` table.

## Lifecycle

- Uploads create a `pending` attachment row owned by the uploading user. Pending attachments expire after 24 hours.
- Sending a message binds the listed attachment ids to the stored user message and changes their status to `bound`; bound attachments are retained with the conversation and are not removed by pending TTL cleanup.
- Deleting a conversation removes its attachment rows and files. Other conversations' attachments are untouched.
- The application runs startup cleanup and a background maintenance task that removes expired pending attachments and orphaned attachment directories. Single-entry failures are logged and do not stop the rest of the cleanup or the application.

## Configuration

Background cleanup can be controlled under `chat.attachments`:

```yaml
chat:
  attachments:
    cleanup_enabled: true # default
    cleanup_interval_minutes: 60 # 1 to 1440
```

Set `cleanup_enabled: false` to keep only startup and upload-triggered cleanup. Attachment uploads still validate file type and size limits (images up to 20 MiB, videos up to 300 MiB and 10 minutes, max 8 attachments per message).

The attachment model must be included when the application database is initialized; startup maintenance and upload endpoints require the table to be bound.
