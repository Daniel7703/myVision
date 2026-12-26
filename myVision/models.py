from peewee import (
    BigIntegerField,
    BlobField,
    BooleanField,
    CharField,
    CompositeKey,
    DateTimeField,
    FloatField,
    ForeignKeyField,
    IntegerField,
    Model,
    TextField,
)
from playhouse.sqlite_ext import JSONField


class Event(Model):
    id = CharField(null=False, primary_key=True, max_length=30)
    label = CharField(index=True, max_length=20)
    sub_label = CharField(max_length=100, null=True)
    camera = CharField(index=True, max_length=20)
    start_time = DateTimeField()
    end_time = DateTimeField()
    top_score = (
        FloatField()
    )  # TODO remove when columns can be dropped without rebuilding table
    score = (
        FloatField()
    )  # TODO remove when columns can be dropped without rebuilding table
    false_positive = BooleanField()
    zones = JSONField()
    thumbnail = TextField()
    has_clip = BooleanField(default=True)
    has_snapshot = BooleanField(default=True)
    region = (
        JSONField()
    )  # TODO remove when columns can be dropped without rebuilding table
    box = (
        JSONField()
    )  # TODO remove when columns can be dropped without rebuilding table
    area = (
        IntegerField()
    )  # TODO remove when columns can be dropped without rebuilding table
    ratio = FloatField(
        default=1.0
    )  # TODO remove when columns can be dropped without rebuilding table
    plus_id = CharField(max_length=30)
    model_hash = CharField(max_length=32)
    detector_type = CharField(max_length=32)
    model_type = CharField(max_length=32)
    data = JSONField()  # ex: tracked object box, region, etc.


class Timeline(Model):
    timestamp = DateTimeField()
    camera = CharField(index=True, max_length=20)
    source = CharField(index=True, max_length=20)  # ex: tracked object, audio, external
    source_id = CharField(index=True, max_length=30)
    class_type = CharField(max_length=50)  # ex: entered_zone, audio_heard
    data = JSONField()  # ex: tracked object id, region, box, etc.


class Regions(Model):
    camera = CharField(null=False, primary_key=True, max_length=20)
    grid = JSONField()  # json blob of grid
    last_update = DateTimeField()


class Recordings(Model):
    id = CharField(null=False, primary_key=True, max_length=30)
    camera = CharField(index=True, max_length=20)
    path = CharField(unique=True)
    start_time = DateTimeField()
    end_time = DateTimeField()
    duration = FloatField()
    motion = IntegerField(null=True)
    objects = IntegerField(null=True)
    dBFS = IntegerField(null=True)
    segment_size = FloatField(default=0)  # this should be stored as MB
    regions = IntegerField(null=True)
    motion_heatmap = JSONField(null=True)  # 16x16 grid, 256 values (0-255)
    keyframes = JSONField(null=True)  # ms offsets; NULL = unprobed (legacy rows)
    stream_type = CharField(default="main", max_length=8)
    has_audio = BooleanField(null=True)  # NULL = unknown (legacy rows)
    audio_rate = IntegerField(null=True)  # Hz; NULL = unknown (legacy rows)
    audio_codec = CharField(null=True, max_length=20)  # NULL = unknown (legacy rows)
    video_codec = CharField(null=True, max_length=20)  # NULL = unknown (legacy rows)
    audio_duration = FloatField(null=True)  # seconds of audio samples; NULL = unknown


class ExportCase(Model):
    id = CharField(null=False, primary_key=True, max_length=30)
    name = CharField(index=True, max_length=100)
    description = TextField(null=True)
    created_at = DateTimeField()
    updated_at = DateTimeField()


class Export(Model):
    id = CharField(null=False, primary_key=True, max_length=30)
    camera = CharField(index=True, max_length=20)
    name = CharField(index=True, max_length=100)
    date = DateTimeField()
    video_path = CharField(unique=True)
    thumb_path = CharField(unique=True)
    in_progress = BooleanField()
    export_case = ForeignKeyField(
        ExportCase,
        null=True,
        backref="exports",
        column_name="export_case_id",
    )
    # peewee adds this accessor for the export_case column at runtime
    export_case_id: str | None


class ReviewSegment(Model):
    id = CharField(null=False, primary_key=True, max_length=30)
    camera = CharField(index=True, max_length=20)
    start_time = DateTimeField()
    end_time = DateTimeField()
    severity = CharField(max_length=30)  # alert, detection
    thumb_path = CharField(unique=True)
    data = JSONField()  # additional data about detection like list of labels, zone, areas of significant motion


class UserReviewStatus(Model):
    user_id = CharField(max_length=30)
    review_segment = ForeignKeyField(ReviewSegment, backref="user_reviews")
    has_been_reviewed = BooleanField(default=False)

    class Meta:
        indexes = ((("user_id", "review_segment"), True),)


class Previews(Model):
    id = CharField(null=False, primary_key=True, max_length=30)
    camera = CharField(index=True, max_length=20)
    path = CharField(unique=True)
    start_time = DateTimeField()
    end_time = DateTimeField()
    duration = FloatField()


# Used for temporary table in record/cleanup.py
class RecordingsToDelete(Model):
    id = CharField(null=False, primary_key=False, max_length=30)

    class Meta:
        temporary = True


class User(Model):
    username = CharField(null=False, primary_key=True, max_length=30)
    role = CharField(
        max_length=20,
        default="admin",
    )
    password_hash = CharField(null=False, max_length=120)
    password_changed_at = DateTimeField(null=True)
    notification_tokens = JSONField()

    @classmethod
    def get_allowed_cameras(
        cls, role: str, roles_dict: dict[str, list[str]], all_camera_names: set[str]
    ) -> list[str]:
        if role not in roles_dict:
            return []  # Invalid role grants no access
        allowed = roles_dict[role]
        if not allowed:  # Empty list means all cameras
            return list(all_camera_names)

        return [cam for cam in allowed if cam in all_camera_names]


class Trigger(Model):
    camera = CharField(max_length=20)
    name = CharField()
    type = CharField(max_length=10)
    data = TextField()
    threshold = FloatField()
    model = CharField(max_length=30)
    embedding = BlobField()
    triggering_event_id = CharField(max_length=30)
    last_triggered = DateTimeField()

    class Meta:
        primary_key = CompositeKey("camera", "name")


class Notice(Model):
    id = CharField(null=False, primary_key=True, max_length=150)
    kind = CharField(index=True, max_length=50)
    scope = CharField(max_length=100, null=True)
    params = JSONField()
    first_seen = DateTimeField()
    last_seen = DateTimeField()
    count = IntegerField(default=1)
    # hidden until the next occurrence
    acknowledged_at = DateTimeField(null=True)
    # hidden for good
    muted_at = DateTimeField(null=True)


class NoticeStats(Model):
    kind = CharField(null=False, primary_key=True, max_length=50)
    occurrences = IntegerField(default=0)
    acknowledgements = IntegerField(default=0)
    mutes = IntegerField(default=0)
    first_seen = DateTimeField()
    last_seen = DateTimeField()
    # lifetime counts when the current analytics install ID was created
    reported_occurrences = IntegerField(default=0)
    reported_acknowledgements = IntegerField(default=0)
    reported_mutes = IntegerField(default=0)


class FlowCount(Model):
    id = CharField(null=False, primary_key=True, max_length=32)
    camera = CharField(index=True, max_length=20)
    line = CharField(max_length=100)
    direction = CharField(max_length=100)
    label = CharField(max_length=20)
    bucket_start = DateTimeField(index=True)
    count = IntegerField(default=0)

    class Meta:
        indexes = ((("camera", "line", "direction", "label", "bucket_start"), True),)


class TrackedTarget(Model):
    """A face or plate that triggers an alert when matched in realtime."""

    id = CharField(null=False, primary_key=True, max_length=32)
    name = CharField(max_length=100)
    kind = CharField(max_length=10)
    enabled = BooleanField(default=True, index=True)
    cameras = JSONField(default=list)
    face_name = CharField(null=True, max_length=100)
    plate_pattern = CharField(null=True, max_length=32)
    match_mode = CharField(default="exact", max_length=10)
    match_distance = IntegerField(null=True)
    cooldown = IntegerField(default=60)
    notify = BooleanField(default=True)
    thumbnail_path = CharField(null=True, max_length=500)
    notes = TextField(null=True)
    created_at = DateTimeField()
    updated_at = DateTimeField()


class TrackedTargetHit(Model):
    """A realtime match of a tracked target against a recognized identity."""

    id = CharField(null=False, primary_key=True, max_length=32)
    target_id = CharField(max_length=32)
    camera = CharField(max_length=20)
    event_id = CharField(null=True, max_length=30)
    object_id = CharField(null=True, max_length=30)
    kind = CharField(max_length=10)
    value = CharField(max_length=100)
    score = FloatField(null=True)
    snapshot_path = CharField(null=True, max_length=500)
    timestamp = DateTimeField()

    class Meta:
        indexes = (
            (("target_id", "timestamp"), False),
            (("camera", "timestamp"), False),
        )


class ChatConversation(Model):
    """A server-side chat conversation owned by the user who created it."""

    id = CharField(null=False, primary_key=True, max_length=32)
    user = CharField(max_length=30)
    title = CharField(null=True, max_length=200)
    # Timestamp frozen into the system prompt so its prefix stays stable
    frozen_at = DateTimeField()
    created_at = DateTimeField()
    updated_at = DateTimeField()

    class Meta:
        indexes = ((("user", "updated_at"), False),)


class ChatMessage(Model):
    """One message of a chat conversation, in transcript order."""

    id = CharField(null=False, primary_key=True, max_length=32)
    conversation_id = CharField(max_length=32)
    seq = IntegerField()
    role = CharField(max_length=20)
    # May be a string or a multimodal content list, so it is stored as JSON
    content = JSONField(null=True)
    tool_calls = JSONField(null=True)
    tool_call_id = CharField(null=True, max_length=64)
    name = CharField(null=True, max_length=100)
    created_at = DateTimeField()

    class Meta:
        indexes = ((("conversation_id", "seq"), True),)


class ChatTraceBlock(Model):
    """A collapsible block of agent thinking attached to a chat message."""

    id = CharField(null=False, primary_key=True, max_length=32)
    conversation_id = CharField(max_length=32)
    # Set once the message the block belongs to has been stored
    message_id = CharField(null=True, max_length=32)
    seq = IntegerField()
    # plan, step, thought, tool, observation, memory, skill, verify or error
    kind = CharField(max_length=20)
    parent_id = CharField(null=True, max_length=32)
    title = CharField(null=True, max_length=200)
    # running, complete or failed
    status = CharField(max_length=20)
    started_at = DateTimeField()
    ended_at = DateTimeField(null=True)
    content = TextField(null=True)
    meta = JSONField(null=True)

    class Meta:
        indexes = (
            (("conversation_id", "seq"), False),
            (("message_id", "seq"), False),
        )


class ChatPendingApproval(Model):
    """A write tool call paused until the user approves or rejects it."""

    id = CharField(null=False, primary_key=True, max_length=32)
    conversation_id = CharField(max_length=32)
    run_id = CharField(max_length=32)
    call_id = CharField(max_length=64)
    tool_name = CharField(max_length=100)
    arguments = JSONField()
    # pending, approved, rejected or failed
    status = CharField(default="pending", max_length=20)
    created_at = DateTimeField()
    decided_at = DateTimeField(null=True)

    class Meta:
        indexes = (
            (("run_id", "call_id"), True),
            (("conversation_id", "status"), False),
        )


class ChatAttachment(Model):
    """A media file uploaded by a user for a chat message."""

    id = CharField(null=False, primary_key=True, max_length=32)
    user = CharField(max_length=30)
    conversation_id = CharField(null=True, max_length=32)
    message_id = CharField(null=True, max_length=32)
    # image or video
    kind = CharField(max_length=20)
    name = CharField(max_length=200)
    media_type = CharField(max_length=100)
    storage_path = CharField(max_length=500)
    size_bytes = IntegerField(default=0)
    # pending, bound or failed
    status = CharField(default="pending", max_length=20)
    preview = JSONField(null=True)
    created_at = DateTimeField()
    expires_at = DateTimeField(null=True)

    class Meta:
        indexes = (
            (("user",), False),
            (("conversation_id", "created_at"), False),
            (("message_id",), False),
            (("status",), False),
            (("expires_at",), False),
        )


class ChatArtifact(Model):
    """A downloadable file produced during a chat conversation."""

    id = CharField(null=False, primary_key=True, max_length=32)
    conversation_id = CharField(max_length=32)
    # Set once the assistant message the artifact belongs to has been stored
    message_id = CharField(null=True, max_length=32)
    # video, image, docx, xlsx, pdf, markdown, yaml or json
    kind = CharField(max_length=20)
    name = CharField(max_length=200)
    media_type = CharField(max_length=100)
    storage_path = CharField(max_length=500)
    size_bytes = IntegerField(default=0)
    # queued, ready or failed
    status = CharField(default="ready", max_length=20)
    # Cameras whose scope the artifact was created under
    cameras = JSONField(null=True)
    preview = JSONField(null=True)
    created_at = DateTimeField()
    expires_at = DateTimeField(null=True)

    class Meta:
        indexes = (
            (("conversation_id", "created_at"), False),
            (("expires_at",), False),
        )


class Site(Model):
    """Logical site grouping cameras and edge nodes for policy and placement."""

    site_id = CharField(null=False, primary_key=True, max_length=64)
    name = CharField(null=True, max_length=200)
    semantic_search_enabled = BooleanField(null=True)
    retention_days = IntegerField(null=True)
    created_at = DateTimeField()
    updated_at = DateTimeField()


class EdgeNode(Model):
    """Registered edge node and its advertised capabilities and health."""

    node_id = CharField(null=False, primary_key=True, max_length=64)
    site_id = CharField(null=True, max_length=64, index=True)
    version = CharField(max_length=64, default="0.0.0")
    capabilities = JSONField(default=list)
    healthy = BooleanField(default=True)
    cordoned = BooleanField(default=False)
    draining = BooleanField(default=False)
    registered_at = DateTimeField()
    last_heartbeat_at = DateTimeField(null=True)
    updated_at = DateTimeField()


class CameraPlacement(Model):
    """Camera site ownership and current edge-node assignment with fencing epoch."""

    camera_id = CharField(null=False, primary_key=True, max_length=64)
    site_id = CharField(max_length=64, index=True)
    node_id = CharField(null=True, max_length=64, index=True)
    epoch = IntegerField(default=0)
    lease_expires_at = DateTimeField(null=True)
    created_at = DateTimeField()
    updated_at = DateTimeField()


class NodeLease(Model):
    """Lease held by an edge node for control-plane ownership and fencing."""

    node_id = CharField(null=False, primary_key=True, max_length=64)
    lease_token = CharField(max_length=64)
    epoch = IntegerField(default=0)
    expires_at = DateTimeField()
    last_heartbeat_at = DateTimeField()
    released = BooleanField(default=False)
    updated_at = DateTimeField()


class CapacityBudget(Model):
    """Persisted capacity budget for a global, site, node, or camera scope."""

    scope_type = CharField(max_length=16)
    scope_id = CharField(max_length=64)
    max_cameras = IntegerField(null=True)
    max_event_rate = FloatField(null=True)
    max_embedding_rate = FloatField(null=True)
    max_storage_bytes = BigIntegerField(null=True)
    max_accelerator_slots = IntegerField(null=True)
    reserved_ratio = FloatField(default=0.3)
    updated_at = DateTimeField()

    class Meta:
        primary_key = CompositeKey("scope_type", "scope_id")


class EventVector(Model):
    """Persisted event embedding scoped by modality, model version, and partition."""

    event_id = CharField(max_length=64)
    site_id = CharField(max_length=64)
    camera_id = CharField(max_length=64)
    modality = CharField(max_length=32)
    model_id = CharField(max_length=128)
    model_version = CharField(max_length=128)
    dimensions = IntegerField()
    preprocessing_version = CharField(max_length=64)
    embedding = BlobField()
    event_time = FloatField()
    label = CharField(max_length=128, default="")
    attributes = JSONField(default=dict)
    time_partition = CharField(max_length=32)

    class Meta:
        primary_key = CompositeKey(
            "event_id",
            "modality",
            "model_id",
            "model_version",
            "dimensions",
            "preprocessing_version",
        )
        indexes = (
            (("time_partition",), False),
            (("site_id", "camera_id", "event_time"), False),
            (
                ("model_id", "model_version", "dimensions", "preprocessing_version"),
                False,
            ),
        )
