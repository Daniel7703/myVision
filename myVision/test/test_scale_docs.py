"""Validate configuration examples and fields embedded in scale docs."""

from __future__ import annotations

import json
import math
import re
import unittest
from enum import Enum
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML

from myVision.config import (
    DeploymentModeEnum,
    FrigateConfig,
    RetentionTemplateEnum,
)
from myVision.config.scale import EdgeNodeConfig, SiteConfig
from myVision.models import (
    CameraPlacement,
    CapacityBudget,
    EdgeNode,
    EventVector,
    NodeLease,
    Site,
)
from myVision.scale.ws_subscriptions import WebSocketSubscriptionManager

REPO_ROOT = Path(__file__).resolve().parents[2]
SCALE_CONFIG_DOC = REPO_ROOT / "docs" / "docs" / "configuration" / "scale.md"
SCALE_BASELINE_DOC = REPO_ROOT / "docs" / "docs" / "development" / "scale-baseline.md"
SCALE_CAPACITY_VALIDATION_DOC = (
    REPO_ROOT / "docs" / "docs" / "development" / "scale-capacity-validation.md"
)
SCALE_RESILIENCE_DRILLS_DOC = (
    REPO_ROOT / "docs" / "docs" / "development" / "scale-resilience-drills.md"
)
SCALE_OPERATIONS_RUNBOOK_DOC = (
    REPO_ROOT / "docs" / "docs" / "development" / "scale-operations-runbook.md"
)
SCALE_ARCHITECTURE_DOC = (
    REPO_ROOT / "docs" / "docs" / "development" / "scale-architecture.md"
)
CONFIG_REFERENCE_DOC = (
    REPO_ROOT / "docs" / "docs" / "configuration" / "advanced" / "reference.md"
)
CONFIG_DOC = REPO_ROOT / "docs" / "docs" / "configuration" / "config.md"
SCALE_DEPLOYMENT_GUIDE_DOC = (
    REPO_ROOT / "docs" / "docs" / "guides" / "scale_deployment.md"
)
SCALE_DEPLOY_README = REPO_ROOT / "deploy" / "scale" / "README.md"
PLANNING_SETUP_DOC = REPO_ROOT / "docs" / "docs" / "myVision" / "planning_setup.md"
INSTALLATION_DOC = REPO_ROOT / "docs" / "docs" / "myVision" / "installation.md"
SIDEBAR_DOC = REPO_ROOT / "docs" / "sidebars.ts"


def load_first_yaml_block(path: Path) -> dict[str, Any]:
    """Extract and parse the first fenced YAML block from a docs page."""
    content = path.read_text(encoding="utf-8")
    match = re.search(r"```yaml\n(.*?)\n```", content, re.DOTALL)
    if match is None:
        raise AssertionError(f"no YAML example block found in {path}")
    loaded = YAML(typ="safe").load(match.group(1))
    if not isinstance(loaded, dict):
        raise AssertionError(f"YAML example in {path} did not parse to a mapping")
    return loaded


def load_yaml_blocks(path: Path, *, section: str) -> list[dict[str, Any]]:
    """Extract and parse fenced YAML blocks from one Markdown section."""
    content = path.read_text(encoding="utf-8")
    start = content.find(f"## {section}")
    if start == -1:
        raise AssertionError(f"section {section!r} not found in {path}")
    next_heading = re.search(r"\n## ", content[start + 1 :])
    if next_heading is None:
        section_content = content[start:]
    else:
        section_content = content[start : start + 1 + next_heading.start()]
    matches = re.findall(r"```yaml\n(.*?)\n```", section_content, re.DOTALL)
    if not matches:
        raise AssertionError(f"no YAML example block found in {section!r} in {path}")
    blocks: list[dict[str, Any]] = []
    for raw in matches:
        loaded = YAML(typ="safe").load(raw)
        if not isinstance(loaded, dict):
            raise AssertionError(
                f"YAML example in {section!r} did not parse to a mapping"
            )
        blocks.append(loaded)
    return blocks


def load_json_blocks(path: Path, *, section: str) -> list[Any]:
    """Extract and parse fenced JSON blocks from one Markdown section."""
    content = path.read_text(encoding="utf-8")
    start = content.find(f"## {section}")
    if start == -1:
        raise AssertionError(f"section {section!r} not found in {path}")
    next_heading = re.search(r"\n## ", content[start + 1 :])
    if next_heading is None:
        section_content = content[start:]
    else:
        section_content = content[start : start + 1 + next_heading.start()]
    matches = re.findall(r"```json\n(.*?)\n```", section_content, re.DOTALL)
    blocks: list[Any] = []
    for raw in matches:
        blocks.append(json.loads(raw))
    return blocks


def _canonical(value: object) -> str:
    if isinstance(value, Enum):
        value = value.value
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value, separators=(",", ":"), sort_keys=True)
    return str(value)


def _field_reference_defaults(content: str) -> dict[str, str]:
    defaults: dict[str, str] = {}
    in_section = False
    for line in content.splitlines():
        if line.startswith("## Configuration Field Reference"):
            in_section = True
            continue
        if in_section and line.startswith("## "):
            break
        if not in_section or not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 3:
            continue
        field_cell = cells[0]
        if not (field_cell.startswith("`") and field_cell.endswith("`")):
            continue
        field_name = field_cell.strip("`")
        defaults[field_name] = cells[2].strip("`")
    return defaults


def _runtime_defaults() -> dict[str, str]:
    config = FrigateConfig(
        **{
            "mqtt": {"host": "mqtt"},
            "cameras": {
                "back": {
                    "ffmpeg": {
                        "inputs": [
                            {
                                "path": "rtsp://10.0.0.1:554/video",
                                "roles": ["detect"],
                            }
                        ]
                    },
                    "detect": {"height": 1080, "width": 1920, "fps": 5},
                }
            },
        }
    )
    site = SiteConfig()
    edge_node = EdgeNodeConfig()
    camera = config.cameras["back"]
    values: dict[str, object] = {
        "deployment.mode": config.deployment.mode,
        "deployment.node_id": config.deployment.node_id,
        "deployment.control_plane_url": config.deployment.control_plane_url,
        "deployment.media_access.mode": config.deployment.media_access.mode,
        "deployment.media_access.signing_key": (
            config.deployment.media_access.signing_key
        ),
        "deployment.media_access.public_base_url": (
            config.deployment.media_access.public_base_url
        ),
        "deployment.media_access.gateway_url": (
            config.deployment.media_access.gateway_url
        ),
        "deployment.media_access.gateway_token": (
            config.deployment.media_access.gateway_token
        ),
        "deployment.media_access.grant_ttl_seconds": (
            config.deployment.media_access.grant_ttl_seconds
        ),
        "semantic_search.enabled": config.semantic_search.enabled,
        "semantic_search.candidate_limit": config.semantic_search.candidate_limit,
        "semantic_search.fusion_version": config.semantic_search.fusion_version,
        "semantic_search.visual_weight": config.semantic_search.visual_weight,
        "semantic_search.description_weight": (
            config.semantic_search.description_weight
        ),
        "retention_policy.template": config.retention_policy.template,
        "retention_policy.retention_days": config.retention_policy.retention_days,
        "capacity_budget.max_cameras": config.capacity_budget.max_cameras,
        "capacity_budget.max_event_rate": config.capacity_budget.max_event_rate,
        "capacity_budget.max_embedding_rate": (
            config.capacity_budget.max_embedding_rate
        ),
        "capacity_budget.max_storage_bytes": config.capacity_budget.max_storage_bytes,
        "capacity_budget.max_accelerator_slots": (
            config.capacity_budget.max_accelerator_slots
        ),
        "capacity_budget.reserved_ratio": config.capacity_budget.reserved_ratio,
        "capacity_alert_thresholds.event_rate": (
            config.capacity_alert_thresholds.event_rate
        ),
        "capacity_alert_thresholds.capacity_ratio": (
            config.capacity_alert_thresholds.capacity_ratio
        ),
        "capacity_alert_thresholds.embedding_latency_ms": (
            config.capacity_alert_thresholds.embedding_latency_ms
        ),
        "capacity_alert_thresholds.retention_warning_days": (
            config.capacity_alert_thresholds.retention_warning_days
        ),
        "sites": config.sites,
        "edge_nodes": config.edge_nodes,
        "camera_groups": config.camera_groups,
        "sites.<site>.name": site.name,
        "sites.<site>.semantic_search.enabled": site.semantic_search.enabled,
        "sites.<site>.retention_policy": site.retention_policy,
        "sites.<site>.capacity_budget": site.capacity_budget,
        "sites.<site>.capacity_alert_thresholds": site.capacity_alert_thresholds,
        "edge_nodes.<node>.site": edge_node.site,
        "edge_nodes.<node>.capabilities": edge_node.capabilities,
        "edge_nodes.<node>.capacity_budget": edge_node.capacity_budget,
        "cameras.<camera>.site": camera.site,
        "cameras.<camera>.semantic_search.enabled": camera.semantic_search.enabled,
        "cameras.<camera>.retention_policy": camera.retention_policy,
        "cameras.<camera>.capacity_budget": camera.capacity_budget,
    }
    return {key: _canonical(value) for key, value in values.items()}


class TestScaleDocs(unittest.TestCase):
    def test_scale_configuration_example_parses(self) -> None:
        data = load_first_yaml_block(SCALE_CONFIG_DOC)
        config = FrigateConfig(**data)

        self.assertEqual(config.deployment.mode, DeploymentModeEnum.all_in_one)
        self.assertFalse(config.semantic_search.enabled)
        self.assertEqual(
            config.retention_policy.template,
            RetentionTemplateEnum.government_90,
        )
        self.assertEqual(config.retention_policy.resolved_days(), 90)
        self.assertEqual(config.capacity_budget.max_cameras, 70)
        self.assertEqual(config.capacity_budget.reserved_ratio, 0.3)

        self.assertIn("site-a", config.sites)
        self.assertTrue(config.sites["site-a"].semantic_search.enabled)
        self.assertEqual(config.sites["site-a"].capacity_budget.max_cameras, 120)

        self.assertIn("edge-1", config.edge_nodes)
        edge = config.edge_nodes["edge-1"]
        self.assertEqual(edge.site, "site-a")
        self.assertEqual(edge.capabilities, ["gpu", "npu"])
        self.assertEqual(edge.capacity_budget.max_accelerator_slots, 4)

        camera = config.cameras["front_gate"]
        self.assertEqual(camera.site, "site-a")
        self.assertTrue(camera.semantic_search.enabled)
        self.assertEqual(camera.retention_policy.retention_days, 45)
        self.assertEqual(camera.retention_policy.resolved_days(), 45)

    def test_nat_firewall_deployment_example_matches_config_fields(self) -> None:
        blocks = load_yaml_blocks(
            SCALE_CONFIG_DOC, section="NAT and Firewall Deployment Example"
        )
        configs = [FrigateConfig(**block) for block in blocks]
        by_mode = {config.deployment.mode: config for config in configs}
        self.assertIn(DeploymentModeEnum.control_plane, by_mode)
        self.assertIn(DeploymentModeEnum.edge_agent, by_mode)

        center = by_mode[DeploymentModeEnum.control_plane]
        self.assertEqual(center.deployment.media_access.mode.value, "tunnel-gateway")
        self.assertEqual(
            center.deployment.media_access.gateway_url,
            "https://nvr.example.com/media-gateway",
        )
        self.assertEqual(
            center.deployment.media_access.gateway_token,
            "replace-with-shared-secret",
        )
        self.assertEqual(center.deployment.media_access.grant_ttl_seconds, 300)
        self.assertIn("site-a", center.sites)
        self.assertIn("edge-1", center.edge_nodes)
        self.assertEqual(center.edge_nodes["edge-1"].site, "site-a")
        self.assertEqual(center.cameras["front_gate"].site, "site-a")

        edge = by_mode[DeploymentModeEnum.edge_agent]
        self.assertEqual(edge.deployment.node_id, "edge-1")
        self.assertEqual(
            edge.deployment.control_plane_url,
            "wss://nvr.example.com/edge/connect",
        )
        self.assertEqual(edge.deployment.media_access.mode.value, "tunnel-gateway")
        self.assertEqual(
            edge.deployment.media_access.gateway_url,
            "https://nvr.example.com/media-gateway",
        )
        self.assertEqual(
            edge.deployment.media_access.gateway_token,
            "replace-with-shared-secret",
        )
        self.assertEqual(edge.deployment.media_access.grant_ttl_seconds, 300)
        self.assertIn("front_gate", edge.cameras)
        self.assertEqual(edge.cameras["front_gate"].site, "site-a")

        content = SCALE_CONFIG_DOC.read_text(encoding="utf-8")
        normalized = " ".join(content.split())
        for phrase in (
            "The edge agent always initiates the control connection",
            "no inbound connection is required or assumed",
            "Do not forward or expose any inbound port on the edge private network",
            "outbox_max_records",
            "outbox_overflow_policy",
            "drop_lowest_priority",
            "backpressure_total",
            "acknowledged contiguous checkpoint",
            "Edge Connection and Network Assumptions",
            "Outbox Operations and Recovery",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, normalized)

    def test_architecture_doc_covers_modes_and_boundaries(self) -> None:
        content = SCALE_ARCHITECTURE_DOC.read_text(encoding="utf-8")
        for phrase in (
            "All-in-one mode",
            "Cluster mode",
            "Interface Boundaries",
            "Migration Constraints",
            "ConfigQuery",
            "MetadataRepository",
            "VectorStore",
            "EventBus",
            "MediaLocator",
            "NodeScheduler",
            "PolicyResolver",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, content)

    def test_architecture_doc_documents_embedding_worker_pool(self) -> None:
        content = SCALE_ARCHITECTURE_DOC.read_text(encoding="utf-8")
        for phrase in (
            "Embedding Worker Pool",
            "EmbeddingWorkerPool",
            "interactive lane",
            "background workers",
            "per-lane",
            "backpressure",
            "per-task timeouts",
            "cancellation",
            "max_embedding_rate",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, content)

    def test_scale_config_doc_mentions_compatibility_defaults(self) -> None:
        content = SCALE_CONFIG_DOC.read_text(encoding="utf-8")
        for phrase in (
            "all-in-one",
            "control-plane",
            "edge-agent",
            "90d",
            "camera_groups",
            "Single-node compatibility",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, content)

    def test_field_reference_defaults_match_parser_defaults(self) -> None:
        content = SCALE_CONFIG_DOC.read_text(encoding="utf-8")
        documented = _field_reference_defaults(content)
        actual = _runtime_defaults()

        self.assertEqual(documented, actual)

    def test_retention_asset_overrides_and_expired_media_hints_are_documented(
        self,
    ) -> None:
        config_content = SCALE_CONFIG_DOC.read_text(encoding="utf-8")
        normalized_config = " ".join(config_content.split())
        for phrase in (
            "asset_overrides",
            "recordings",
            "event_clips",
            "event_metadata",
            "thumbnails",
            "semantic_vectors",
            "GET /retention/policies",
            "media_metadata_difference",
            "media_metadata_retention_hint",
            "metadata remains queryable after media expires",
            "query_status",
            "expired_count",
            "retention_hint",
        ):
            with self.subTest(doc="configuration", phrase=phrase):
                self.assertIn(phrase, normalized_config)
        arch_content = SCALE_ARCHITECTURE_DOC.read_text(encoding="utf-8")
        normalized_arch = " ".join(arch_content.split())
        for phrase in (
            "RetentionPolicyConfig.asset_overrides",
            "ConfigPolicyResolver.retention_assets",
            "retention_media_metadata_hint",
            "describe_location",
            "expired_count",
        ):
            with self.subTest(doc="architecture", phrase=phrase):
                self.assertIn(phrase, normalized_arch)

    def test_capacity_admission_and_backpressure_are_documented(self) -> None:
        config_content = SCALE_CONFIG_DOC.read_text(encoding="utf-8")
        normalized_config = " ".join(config_content.split())
        for phrase in (
            "POST /scheduler/admission",
            "allow_degraded: true",
            "storage_pressure",
            "event_outbox_backpressure",
            "embedding_backlog",
            "drop_counters",
            "storage_headroom_bytes",
            "degraded_reasons",
            "backpressure",
            "blocked_dimensions",
        ):
            with self.subTest(doc="configuration", phrase=phrase):
                self.assertIn(phrase, normalized_config)
        arch_content = SCALE_ARCHITECTURE_DOC.read_text(encoding="utf-8")
        normalized_arch = " ".join(arch_content.split())
        for phrase in (
            "CapacityAwareScheduler",
            "persists heartbeat runtime status",
            "EmbeddingWorkerPool.capacity_status",
            "backpressure_rejections",
            "observable drop counters",
            "POST /scheduler/admission",
        ):
            with self.subTest(doc="architecture", phrase=phrase):
                self.assertIn(phrase, normalized_arch)

    def test_capacity_metrics_are_documented(self) -> None:
        config_content = SCALE_CONFIG_DOC.read_text(encoding="utf-8")
        normalized_config = " ".join(config_content.split())
        for phrase in (
            "GET /capacity/metrics",
            "window_seconds",
            "event_rate",
            "events_in_window",
            "recording_storage_bytes",
            "storage_growth_bytes_per_day",
            "estimated_retention_days",
            "required_storage_bytes",
            "vector_count",
            "vector_index_bytes",
            "embedding_latency_ms",
            "gpu_utilization",
            "npu_utilization",
            "capacity_headroom",
        ):
            with self.subTest(doc="configuration", phrase=phrase):
                self.assertIn(phrase, normalized_config)
        arch_content = SCALE_ARCHITECTURE_DOC.read_text(encoding="utf-8")
        normalized_arch = " ".join(arch_content.split())
        for phrase in (
            "myVision/scale/capacity_metrics.py",
            "grouped aggregate queries",
            "average and maximum end-to-end and queue",
            "GET /capacity/metrics",
            "scope filters consistently",
        ):
            with self.subTest(doc="architecture", phrase=phrase):
                self.assertIn(phrase, normalized_arch)

    def test_metrics_cache_and_stats_scoping_are_documented(self) -> None:
        config_content = SCALE_CONFIG_DOC.read_text(encoding="utf-8")
        normalized_config = " ".join(config_content.split())
        for phrase in (
            "MetricsAggregationCache",
            "15 second TTL",
            "X-Metrics-Cache",
            "GET /metrics/cache",
            "2000 camera/label series",
            "100 labels per camera",
            "other",
            "GET /stats",
            "node_id",
            "camera_id",
        ):
            with self.subTest(doc="configuration", phrase=phrase):
                self.assertIn(phrase, normalized_config)
        arch_content = SCALE_ARCHITECTURE_DOC.read_text(encoding="utf-8")
        normalized_arch = " ".join(arch_content.split())
        for phrase in (
            "myVision/scale/metrics_cache.py",
            "MetricsAggregationCache",
            "bound_event_counts",
            "scope_global_stats",
            "GET /metrics/cache",
        ):
            with self.subTest(doc="architecture", phrase=phrase):
                self.assertIn(phrase, normalized_arch)

    def test_capacity_alerts_and_retention_view_are_documented(self) -> None:
        config_content = SCALE_CONFIG_DOC.read_text(encoding="utf-8")
        normalized_config = " ".join(config_content.split())
        for phrase in (
            "capacity_alert_thresholds",
            "event_rate",
            "capacity_ratio",
            "embedding_latency_ms",
            "retention_warning_days",
            "GET /capacity/summary",
            "GET /capacity/alerts",
            "capacity-retention",
            "alerts_by_severity",
            "event_rate_exceeded",
            "capacity_ratio_exceeded",
            "embedding_latency_exceeded",
            "retention_below_target",
            "affected_node_ids",
            "affected_site_id",
        ):
            with self.subTest(doc="configuration", phrase=phrase):
                self.assertIn(phrase, normalized_config)
        arch_content = SCALE_ARCHITECTURE_DOC.read_text(encoding="utf-8")
        normalized_arch = " ".join(arch_content.split())
        for phrase in (
            "CapacityAlertThresholdsConfig",
            "ConfigPolicyResolver.capacity_alert_thresholds_for_site",
            "GET /capacity/summary",
            "GET /capacity/alerts",
            "has_alerts",
        ):
            with self.subTest(doc="architecture", phrase=phrase):
                self.assertIn(phrase, normalized_arch)

    def test_inheritance_rules_are_documented(self) -> None:
        content = SCALE_CONFIG_DOC.read_text(encoding="utf-8")
        normalized = " ".join(content.split())
        for phrase in (
            "always resolves to `false`",
            "precedence order is camera, then site, then global",
            "recursively merged in the order default,",
            "global, site, camera",
            "explicit `retention_days` overrides the template value",
            "custom` template without",
            "Single-node compatibility",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, normalized)

    def test_management_operations_are_documented(self) -> None:
        content = SCALE_CONFIG_DOC.read_text(encoding="utf-8")
        self.assertIn("## Management API and Operations", content)
        for endpoint in (
            "/sites",
            "/scheduler/status",
            "/capacity",
            "/nodes/register",
            "/nodes/edge-1/heartbeat",
            "/nodes/edge-1/cordon",
            "/nodes/edge-1/uncordon",
            "/nodes/edge-1/drain",
            "/nodes/edge-1/drain/cancel",
            "/migrations",
            "/migrations/interruptions",
            "/migrations/reassign",
        ):
            with self.subTest(endpoint=endpoint):
                self.assertIn(endpoint, content)
        for phrase in (
            "unmigrated_cameras",
            "in_progress_segments",
            "failure_reasons",
            "reassignable time",
            "higher fencing epoch",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, content)

    def test_semantic_search_switch_and_index_lifecycle_are_documented(
        self,
    ) -> None:
        config_content = SCALE_CONFIG_DOC.read_text(encoding="utf-8")
        normalized_config = " ".join(config_content.split())
        for phrase in (
            "stops generating new embeddings",
            "stops local semantic triggers",
            "rejects semantic search entry points",
            "incremental backfill",
            "disabled",
            "backfilling",
            "ready",
            "degraded",
            "coverage start and end",
            "normalized progress",
            "incompleteness metadata",
        ):
            with self.subTest(doc="configuration", phrase=phrase):
                self.assertIn(phrase, normalized_config)

        arch_content = SCALE_ARCHITECTURE_DOC.read_text(encoding="utf-8")
        normalized_arch = " ".join(arch_content.split())
        for phrase in (
            "Semantic Search Switch and Index Lifecycle",
            "SemanticSearchIndexStateMachine",
            "SemanticIndexStatus",
            "SemanticIndexState",
            "is_semantic_search_enabled",
            "semantic_search_enabled_cameras",
            "disabled",
            "backfilling",
            "ready",
            "degraded",
            "incremental backfill",
            "failing closed",
        ):
            with self.subTest(doc="architecture", phrase=phrase):
                self.assertIn(phrase, normalized_arch)

    def test_retained_history_vector_backfill_is_documented(self) -> None:
        config_content = SCALE_CONFIG_DOC.read_text(encoding="utf-8")
        normalized_config = " ".join(config_content.split())
        for phrase in (
            "sharding by camera and aligned time windows",
            "processing recent shards first",
            "idempotent upserts",
            "repeated runs never create duplicate vectors",
            "persisted as checkpoints",
            "continue from the last processed event",
            "rate limited",
            "recorded as non-vectorizable",
        ):
            with self.subTest(doc="configuration", phrase=phrase):
                self.assertIn(phrase, normalized_config)

        arch_content = SCALE_ARCHITECTURE_DOC.read_text(encoding="utf-8")
        normalized_arch = " ".join(arch_content.split())
        for phrase in (
            "myVision/scale/vector_backfill.py",
            "VectorBackfillEngine",
            "PeeweeEventSource",
            "EmbeddingsBackfillEmbedder",
            "plan_backfill_shards",
            "resolve_backfill_targets",
            "TokenBucketRateLimiter",
            "NonVectorizableRecord",
            "BackfillProgress",
            "idempotent",
            "checkpoint cursor",
            "degraded state on failure",
        ):
            with self.subTest(doc="architecture", phrase=phrase):
                self.assertIn(phrase, normalized_arch)

    def test_shadow_index_model_upgrades_are_documented(self) -> None:
        config_content = SCALE_CONFIG_DOC.read_text(encoding="utf-8")
        normalized_config = " ".join(config_content.split())
        for phrase in (
            "new generation shadow index",
            "dual-written",
            "Coverage and quality validation",
            "active alias switches atomically",
            "consistent active model version",
            "rollback without rebuilding vectors",
            "cleaned up only after a configurable delay",
        ):
            with self.subTest(doc="configuration", phrase=phrase):
                self.assertIn(phrase, normalized_config)

        arch_content = SCALE_ARCHITECTURE_DOC.read_text(encoding="utf-8")
        normalized_arch = " ".join(arch_content.split())
        for phrase in (
            "myVision/scale/shadow_index.py",
            "ShadowIndexManager",
            "ShadowIndexGeneration",
            "ShadowGenerationState",
            "generation_id_for_model",
            "ShadowIndexStateStore",
            "MemoryShadowIndexStateStore",
            "LocalStateShadowIndexStateStore",
            "validate_generation",
            "dual-written",
            "rollback",
            "cleanup_expired",
            "pin one active model version",
        ):
            with self.subTest(doc="architecture", phrase=phrase):
                self.assertIn(phrase, normalized_arch)

    def test_vector_retention_and_explicit_cleanup_are_documented(self) -> None:
        config_content = SCALE_CONFIG_DOC.read_text(encoding="utf-8")
        normalized_config = " ".join(config_content.split())
        for phrase in (
            "independently of the semantic search switch",
            "releasing whole UTC time partitions in batches",
            "partially expired partitions",
            "without affecting retained vectors",
            "explicit cleanup",
            "even when semantic search is disabled",
        ):
            with self.subTest(doc="configuration", phrase=phrase):
                self.assertIn(phrase, normalized_config)

        arch_content = SCALE_ARCHITECTURE_DOC.read_text(encoding="utf-8")
        normalized_arch = " ".join(arch_content.split())
        for phrase in (
            "myVision/scale/vector_retention.py",
            "VectorRetentionManager",
            "VectorRetentionTarget",
            "resolve_retention_targets",
            "VectorCleanupResult",
            "PartitionPrunableVectorStore",
            "time_partition_bounds",
            "partition_cutoff",
            "list_time_partitions",
            "delete_time_partitions",
            "delete_vectors",
            "delete_expired_before",
            "regardless of semantic search enablement",
            "retained-period vectors remain intact",
            "max_partitions",
            "cleanup_explicit",
            "independent of retention or semantic search switch state",
        ):
            with self.subTest(doc="architecture", phrase=phrase):
                self.assertIn(phrase, normalized_arch)

    def test_edge_vector_generation_and_outbox_delivery_are_documented(self) -> None:
        config_content = SCALE_CONFIG_DOC.read_text(encoding="utf-8")
        normalized_config = " ".join(config_content.split())
        for phrase in (
            "generate event vectors locally",
            "compact vector records",
            "persistent outbox in bounded batches",
            "idempotent delivery continue while the edge is offline",
            "SingleNodeVectorIndexer",
            "complete local embedding path",
            "Compact vector upload",
        ):
            with self.subTest(doc="configuration", phrase=phrase):
                self.assertIn(phrase, normalized_config)

        arch_content = SCALE_ARCHITECTURE_DOC.read_text(encoding="utf-8")
        normalized_arch = " ".join(arch_content.split())
        for phrase in (
            "myVision/scale/edge_vectors.py",
            "EdgeVectorGenerator",
            "vector_record_to_payload",
            "vector_record_from_payload",
            "EdgeVectorPublisher",
            "deterministic token-safe item IDs and idempotency keys",
            "VectorIngestApplier",
            "IdempotentBatchIngestor",
            "newly applied items",
            "SingleNodeVectorIndexer",
            "full embedding path",
            "non-vectorizable event reports",
        ):
            with self.subTest(doc="architecture", phrase=phrase):
                self.assertIn(phrase, normalized_arch)

    def test_vector_access_filter_pushdown_and_starvation_protection_are_documented(
        self,
    ) -> None:
        config_content = SCALE_CONFIG_DOC.read_text(encoding="utf-8")
        normalized_config = " ".join(config_content.split())
        for phrase in (
            "pushes access-control camera scopes",
            "time bounds, labels, and event attribute predicates",
            "before ranking",
            "prefilters authorized and eligible event IDs",
            "expands KNN candidates",
            "cannot occupy the global top candidates",
            "Unauthorized matches are never returned",
        ):
            with self.subTest(doc="configuration", phrase=phrase):
                self.assertIn(phrase, normalized_config)

        arch_content = SCALE_ARCHITECTURE_DOC.read_text(encoding="utf-8")
        normalized_arch = " ".join(arch_content.split())
        for phrase in (
            "myVision/scale/vector_query.py",
            "VectorAccessScope",
            "fails closed when no cameras are allowed",
            "apply_vector_access_scope",
            "AuthorizedVectorSearch",
            "prevent unauthorized leakage",
            "typed JSON attribute predicates",
            "expands KNN candidate windows",
            "fixed-top-100 starvation",
            "fail-closed boundary",
        ):
            with self.subTest(doc="architecture", phrase=phrase):
                self.assertIn(phrase, normalized_arch)

    def test_semantic_search_cursor_pagination_and_candidate_limit_are_documented(
        self,
    ) -> None:
        config_content = SCALE_CONFIG_DOC.read_text(encoding="utf-8")
        normalized_config = " ".join(config_content.split())
        for phrase in (
            "cursor pagination and configurable candidate expansion",
            "fixed 100-result truncation",
            "X-Next-Cursor",
            "explicit tie breaker",
            "do not duplicate or omit results",
            "semantic_search.candidate_limit",
            "default is 500",
        ):
            with self.subTest(doc="configuration", phrase=phrase):
                self.assertIn(phrase, normalized_config)

        arch_content = SCALE_ARCHITECTURE_DOC.read_text(encoding="utf-8")
        normalized_arch = " ".join(arch_content.split())
        for phrase in (
            "keyset cursors over explicit event id tie breakers",
            "sort by distance, event id, and modality",
            "X-Next-Cursor",
            "semantic_search_candidate_limit",
            "removing the fixed 100-result truncation",
        ):
            with self.subTest(doc="architecture", phrase=phrase):
                self.assertIn(phrase, normalized_arch)

    def test_versioned_shared_normalization_and_fusion_are_documented(self) -> None:
        config_content = SCALE_CONFIG_DOC.read_text(encoding="utf-8")
        normalized_config = " ".join(config_content.split())
        for phrase in (
            "shares versioned normalization statistics and fusion weights",
            "across control-plane replicas",
            "node-local `.search_stats.json` file",
            "semantic_search.fusion_version",
            "semantic_search.visual_weight",
            "semantic_search.description_weight",
            "fused score, fusion version, source modalities",
            "explicit missing modalities",
            "available modality score is used unchanged",
            "rather than treated as zero or a default high score",
        ):
            with self.subTest(doc="configuration", phrase=phrase):
                self.assertIn(phrase, normalized_config)

        arch_content = SCALE_ARCHITECTURE_DOC.read_text(encoding="utf-8")
        normalized_arch = " ".join(arch_content.split())
        for phrase in (
            "myVision/scale/semantic_scoring.py",
            "NormalizationStats",
            "FusionWeights",
            "SqliteSemanticScoringStore",
            "SemanticSearchScoring",
            "SharedNormalizationStats",
            "fuse_modality_results",
            "missing modalities",
            "search_missing_modalities",
            "search_fusion_version",
            "configured weights rather than hardcoded constants",
        ):
            with self.subTest(doc="architecture", phrase=phrase):
                self.assertIn(phrase, normalized_arch)

    def test_semantic_index_query_metadata_and_store_errors_are_documented(
        self,
    ) -> None:
        config_content = SCALE_CONFIG_DOC.read_text(encoding="utf-8")
        normalized_config = " ".join(config_content.split())
        for phrase in (
            "Semantic search query responses include index metadata",
            "X-Semantic-Index-State",
            "X-Semantic-Active-Model-Version",
            "X-Semantic-Index-Metadata",
            "backfill progress, data lag",
            "degraded reason and affected coverage range",
            "without marking coverage complete",
            "HTTP 503",
            "vector_store_unavailable",
            "instead of a successful empty result list",
        ):
            with self.subTest(doc="configuration", phrase=phrase):
                self.assertIn(phrase, normalized_config)

        arch_content = SCALE_ARCHITECTURE_DOC.read_text(encoding="utf-8")
        normalized_arch = " ".join(arch_content.split())
        for phrase in (
            "SemanticIndexScopeRegistry",
            "aggregate_semantic_index_status",
            "active model version",
            "backfill progress, data lag",
            "X-Semantic-Index-Metadata",
            "VectorStoreError",
            "vector_store_unavailable",
            "rather than a successful empty list",
        ):
            with self.subTest(doc="architecture", phrase=phrase):
                self.assertIn(phrase, normalized_arch)

    def test_isolated_trigger_face_and_agent_memory_vector_domains_are_documented(
        self,
    ) -> None:
        config_content = SCALE_CONFIG_DOC.read_text(encoding="utf-8")
        normalized_config = " ".join(config_content.split())
        for phrase in (
            "isolated vector domains",
            "lifecycles independent from the event vector table",
            "versioned configuration",
            "synchronized on demand to edge nodes",
            "evaluated offline",
            "local identity directory",
            "not merged into the global event vector index",
            "separate namespace store",
            "user and conversation scope isolation",
            "rejects dimension or model mismatches",
        ):
            with self.subTest(doc="configuration", phrase=phrase):
                self.assertIn(phrase, normalized_config)

        arch_content = SCALE_ARCHITECTURE_DOC.read_text(encoding="utf-8")
        normalized_arch = " ".join(arch_content.split())
        for phrase in (
            "myVision/scale/vector_domains.py",
            "explicit namespaces isolated from the event vector table",
            "TriggerVectorConfig",
            "TriggerVectorConfigPublisher",
            "EdgeTriggerConfigCache",
            "stale and conflict rejection",
            "EdgeTriggerEvaluator",
            "local offline evaluation",
            "FaceIdentityDirectory",
            "local manifest directory",
            "never writes to the global event vector store",
            "NamespacedAgentMemoryStore",
            "per-namespace model metadata",
            "namespace, user, and conversation scope",
        ):
            with self.subTest(doc="architecture", phrase=phrase):
                self.assertIn(phrase, normalized_arch)

    def test_semantic_search_api_request_example_and_fusion_docs_are_documented(
        self,
    ) -> None:
        config_content = SCALE_CONFIG_DOC.read_text(encoding="utf-8")
        normalized_config = " ".join(config_content.split())
        for phrase in (
            "### Search Events Semantically",
            "/events/search?query=person%20at%20gate&search_type=description,thumbnail&cameras=front_door&limit=25&sort=relevance",
            "Pass the `X-Next-Cursor` response header value",
            "Do not combine `cursor` with `offset`",
            "search_score",
            "search_distance",
            "search_source",
            "search_sources",
            "search_missing_modalities",
            "search_fusion_version",
            "Permission semantics are enforced before vector ranking",
            "Unauthorized events are never returned",
            "closer unauthorized match cannot displace",
            "X-Semantic-Active-Model-Version",
            "backfilling",
            "degraded",
            "affected coverage range",
            '{"success":false,"error":"vector_store_unavailable", ...}',
        ):
            with self.subTest(doc="configuration", phrase=phrase):
                self.assertIn(phrase, normalized_config)

        arch_content = SCALE_ARCHITECTURE_DOC.read_text(encoding="utf-8")
        normalized_arch = " ".join(arch_content.split())
        for phrase in (
            "documented `/events/search` request example",
            "same query parameters and fields",
            "semantic search API regression tests",
            "permission-scoped cameras",
            "`description,thumbnail` modalities",
            "cursor pagination through `X-Next-Cursor`",
            "fused score fields",
            "semantic index metadata headers",
        ):
            with self.subTest(doc="architecture", phrase=phrase):
                self.assertIn(phrase, normalized_arch)

    def test_vector_operations_runbook_and_capacity_estimation_are_documented(
        self,
    ) -> None:
        config_content = SCALE_CONFIG_DOC.read_text(encoding="utf-8")
        normalized_config = " ".join(config_content.split())
        for phrase in (
            "## Vector Operations Runbook",
            "eventvector",
            "preprocessing_version",
            "time_partition",
            "create_shadow_generation",
            "dual_write",
            "backfill_generation",
            "validate_generation",
            "activate",
            "rollback",
            "cleanup_expired",
            "LocalStateBackfillCheckpointStore",
            "NonVectorizableRecord",
            "cleanup_expired",
            "max_partitions",
            "cleanup_explicit",
            "Capacity Estimation Method",
            "estimated_bytes_per_record = (raw_embedding_bytes + metadata_overhead_bytes) * write_amplification",
            "retained_bytes = bytes_per_day * retention_days * active_generations",
            "provisioned_bytes = retained_bytes / (1 - reserved_ratio)",
            "estimated_bytes_per_record = (512 * 4 + 512) * 1.25 = 3200 bytes",
            "retained_bytes = 3.2 GB * 90 * 1 = 288 GB",
            "provisioned_bytes = 288 GB / 0.7 = 411.4 GB",
            "576 GB retained or approximately 822.9 GB provisioned",
            "Calibrate the estimate on the target hardware and dataset",
        ):
            with self.subTest(doc="configuration", phrase=phrase):
                self.assertIn(phrase, normalized_config)

        dimensions = 512
        metadata_overhead = 512
        write_amplification = 1.25
        events_per_day = 1_000_000
        retention_days = 90
        reserved_ratio = 0.3
        bytes_per_record = int(
            (dimensions * 4 + metadata_overhead) * write_amplification
        )
        bytes_per_day = events_per_day * bytes_per_record
        retained_bytes = bytes_per_day * retention_days
        provisioned_gb = retained_bytes / (1 - reserved_ratio) / 1_000_000_000
        self.assertEqual(bytes_per_record, 3200)
        self.assertEqual(bytes_per_day / 1_000_000_000, 3.2)
        self.assertEqual(retained_bytes / 1_000_000_000, 288.0)
        self.assertAlmostEqual(provisioned_gb, 411.4, places=1)

    def test_capacity_planning_baseline_formulas_and_regulatory_notice(
        self,
    ) -> None:
        content = SCALE_BASELINE_DOC.read_text(encoding="utf-8")
        normalized = " ".join(content.split())
        for phrase in (
            "## Capacity Planning Baseline",
            "1,000,000",
            "2,000,000",
            "5,000,000",
            "90-day retention",
            "50 to 70 cameras per edge node",
            "30 percent reserved headroom",
            "raw_embedding_bytes = dimensions * 4",
            "estimated_bytes_per_record = (raw_embedding_bytes + metadata_overhead_bytes) * write_amplification",
            "bytes_per_day = events_per_day * average_indexed_modalities * estimated_bytes_per_record",
            "retained_bytes = bytes_per_day * retention_days * active_generations",
            "provisioned_bytes = retained_bytes / (1 - reserved_ratio)",
            "recording_bytes_per_day_per_camera = bitrate_mbps * 1_000_000 / 8 * 86400",
            "recording_retained_bytes = recording_bytes_per_day_per_camera * retention_days * cameras_per_node",
            "recording_provisioned_bytes = recording_retained_bytes / (1 - reserved_ratio)",
            "2244"
            if False
            else "recording_bytes_per_day_per_camera = 4 * 1_000_000 / 8 * 86400 = 43.2 GB",
            "Calibration Method",
            "storage_growth_bytes_per_day",
            "estimated_retention_days",
            "Regulatory Notice",
            "法规提示",
            "不构成合规法律意见",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, normalized)

        dimensions = 512
        metadata_overhead = 512
        write_amplification = 1.25
        retention_days = 90
        reserved_ratio = 0.3
        modalities = 2
        bytes_per_record = (dimensions * 4 + metadata_overhead) * write_amplification
        self.assertEqual(bytes_per_record, 3200)
        vector_expected = {
            1_000_000: ("6.4", "576", "822.9"),
            2_000_000: ("12.8", "1152", "1645.7"),
            5_000_000: ("32.0", "2880", "4114.3"),
        }
        for events_per_day, (per_day, retained, provisioned) in vector_expected.items():
            bytes_per_day = events_per_day * modalities * bytes_per_record
            retained_bytes = bytes_per_day * retention_days
            provisioned_bytes = retained_bytes / (1 - reserved_ratio)
            row = (
                f"| {events_per_day:,} | 2 | {bytes_per_day / 1e9:.1f} | "
                f"{retained_bytes / 1e9:g} | {provisioned_bytes / 1e9:.1f} |"
            )
            with self.subTest(events_per_day=events_per_day):
                self.assertIn(row, normalized)
            self.assertEqual(f"{bytes_per_day / 1e9:.1f}", per_day)
            self.assertEqual(f"{retained_bytes / 1e9:g}", retained)
            self.assertEqual(f"{provisioned_bytes / 1e9:.1f}", provisioned)

        recording_gb_per_day_per_camera = 4 * 1_000_000 / 8 * 86400 / 1e9
        self.assertAlmostEqual(recording_gb_per_day_per_camera, 43.2)
        for cameras_per_node, per_day, retained_tb, provisioned_tb in (
            (50, "2160", "194.4", "277.7"),
            (70, "3024", "272.16", "388.8"),
        ):
            retained = (
                recording_gb_per_day_per_camera * cameras_per_node * retention_days
            )
            provisioned = retained / (1 - reserved_ratio)
            row = (
                f"| {cameras_per_node} | {retained / retention_days:g} | "
                f"{retained / 1000:g} | {provisioned / 1000:.1f} |"
            )
            with self.subTest(cameras=cameras_per_node):
                self.assertIn(row, normalized)
            self.assertEqual(f"{retained / retention_days:g}", per_day)
            self.assertEqual(f"{retained / 1000:g}", retained_tb)
            self.assertEqual(f"{provisioned / 1000:.1f}", provisioned_tb)

        nodes_min = math.ceil(1000 / 70)
        nodes_max = math.ceil(1000 / 50)
        self.assertEqual((nodes_min, nodes_max), (15, 20))
        self.assertIn("1,000 cameras require 15 to 20 edge nodes", normalized)

    def test_architecture_doc_documents_scoped_websocket_subscriptions(
        self,
    ) -> None:
        content = " ".join(SCALE_ARCHITECTURE_DOC.read_text(encoding="utf-8").split())
        for phrase in (
            "Scoped WebSocket Subscriptions",
            "WebSocketSubscriptionManager",
            "SqliteEventBus",
            '"type": "subscribe"',
            '"type": "unsubscribe"',
            "snapshot",
            "delta",
            "replay_gap",
            "last_sent_sequence",
            "invalid_scope",
            "forbidden",
            "replayed: true",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, content)

    def test_architecture_doc_documents_config_versioning_and_notifications(
        self,
    ) -> None:
        content = " ".join(SCALE_ARCHITECTURE_DOC.read_text(encoding="utf-8").split())
        for phrase in (
            "Config Versioning, ETag Reads, and Change Notifications",
            "ConfigState",
            "GET /config",
            "If-None-Match",
            "304 Not Modified",
            "X-Config-Version",
            "GET /config/version",
            "GET /config/changes",
            "full_reload",
            "update_config_state",
            "publish_config_change_notification",
            "config_changes",
            "SqliteEventBus",
            "`camera_id` or `site_id`",
            "_subscription_topic_allowed",
            "excluded from legacy wildcard broadcasts",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, content)

    def test_architecture_doc_documents_persistence_model(self) -> None:
        content = SCALE_ARCHITECTURE_DOC.read_text(encoding="utf-8")
        for phrase in (
            "Persistence Data Model",
            "047_create_scale_topology.py",
            "048_create_scale_vectors.py",
            "display-only",
            "camera_groups",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, content)

        for model in (
            Site,
            EdgeNode,
            CameraPlacement,
            NodeLease,
            CapacityBudget,
            EventVector,
        ):
            with self.subTest(model=model.__name__):
                self.assertIn(model.__name__, content)
                for field in model._meta.fields:
                    self.assertIn(field, content)
        self.assertNotIn("camera_groups", CameraPlacement._meta.fields)

    def test_architecture_doc_documents_stateless_replicas_and_task_leases(
        self,
    ) -> None:
        content = " ".join(SCALE_ARCHITECTURE_DOC.read_text(encoding="utf-8").split())
        for phrase in (
            "Stateless Control-Plane Replicas",
            "scale_config_state",
            "scale_config_history",
            "swap_runtime_config",
            "CONTROL_PLANE_REPLICA_ID",
            "BackgroundTaskCoordinator",
            "BackgroundTaskRunner",
            "BackgroundTaskService",
            "scale_background_tasks",
            "camera_lease_expiry",
            "fencing epoch",
            "SqliteEventBus",
            "WebSocketClient",
            "without requiring an external database or message broker",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, content)

    def test_architecture_doc_documents_list_pagination_and_query_scaling(
        self,
    ) -> None:
        content = " ".join(SCALE_ARCHITECTURE_DOC.read_text(encoding="utf-8").split())
        for phrase in (
            "List Pagination, Field Trimming, and Query Amplification",
            "myVision/scale/list_pagination.py",
            "X-Next-Cursor",
            "GET /cameras",
            "GET /nodes",
            "GET /stats/history",
            "List responses trim detail fields by default",
            "Events omit `data`, `box`, and `thumbnail`",
            "recordings omit `segment_size` and `motion_heatmap`",
            "reviews omit `data`",
            "GET /recordings/summary",
            "GET /recordings/unavailable",
            "number of executed SELECT statements stays constant",
            "test_http_scale_list_pagination.py",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, content)

    def test_architecture_doc_websocket_examples_match_manager_frames(self) -> None:
        config = FrigateConfig(
            mqtt={"host": "mqtt"},
            sites={
                "site-a": {"name": "Site A"},
                "site-b": {"name": "Site B"},
            },
            cameras={
                "front_door": {
                    "site": "site-a",
                    "ffmpeg": {
                        "inputs": [
                            {
                                "path": "rtsp://10.0.0.1:554/video",
                                "roles": ["detect"],
                            }
                        ]
                    },
                    "detect": {"height": 720, "width": 1280, "fps": 5},
                },
                "back_yard": {
                    "site": "site-b",
                    "ffmpeg": {
                        "inputs": [
                            {
                                "path": "rtsp://10.0.0.2:554/video",
                                "roles": ["detect"],
                            }
                        ]
                    },
                    "detect": {"height": 720, "width": 1280, "fps": 5},
                },
            },
        )

        class FakeWebSocket:
            def __init__(self) -> None:
                self.messages: list[dict[str, Any]] = []

            def send(self, message: str) -> None:
                self.messages.append(json.loads(message))

        docs_blocks = load_json_blocks(
            SCALE_ARCHITECTURE_DOC, section="Scoped WebSocket Subscriptions"
        )
        doc_frames = [
            block
            for block in docs_blocks
            if isinstance(block, dict) and "type" in block
        ]
        doc_requests = [
            block
            for block in docs_blocks
            if isinstance(block, dict)
            and block.get("type") in ("subscribe", "unsubscribe")
        ]
        for expected_request in (
            {
                "type": "subscribe",
                "subscription_id": "sub-1",
                "scope": {"cameras": ["front_door"]},
            },
            {
                "type": "subscribe",
                "subscription_id": "site-sub",
                "scope": {"sites": ["site-b"], "topics": ["events", "back_yard/*"]},
            },
            {
                "type": "subscribe",
                "subscription_id": "sub-2",
                "scope": {"cameras": ["front_door"]},
                "cursor": 1,
            },
            {"type": "unsubscribe", "subscription_id": "sub-1"},
        ):
            with self.subTest(request=expected_request):
                self.assertIn(expected_request, doc_requests)
        self.assertIn({"topic": "stats", "payload": {"cameras": {}}}, docs_blocks)

        manager = WebSocketSubscriptionManager(config, version_provider=lambda: 4)
        ws = FakeWebSocket()
        try:
            manager.handle_message(
                ws,
                {
                    "type": "subscribe",
                    "subscription_id": "sub-1",
                    "scope": {"cameras": ["front_door"]},
                },
            )
            manager.handle_local_event("front_door/motion/state", "on")
            manager.handle_message(
                ws, {"type": "unsubscribe", "subscription_id": "sub-1"}
            )
            manager.handle_message(
                ws,
                {"type": "subscribe", "subscription_id": "bad", "scope": {}},
            )
            manager.handle_message(
                ws, {"type": "unsubscribe", "subscription_id": "missing"}
            )
            expected_frames = list(ws.messages)
        finally:
            manager.close()
        for frame in expected_frames:
            with self.subTest(frame=frame):
                self.assertIn(frame, doc_frames)

        manager = WebSocketSubscriptionManager(config)
        site_ws = FakeWebSocket()
        try:
            manager.handle_message(
                site_ws,
                {
                    "type": "subscribe",
                    "subscription_id": "site-sub",
                    "scope": {
                        "sites": ["site-b"],
                        "topics": ["events", "back_yard/*"],
                    },
                },
            )
            manager.handle_local_event("back_yard/motion/state", "on")
            site_frames = list(site_ws.messages)
        finally:
            manager.close()
        for frame in site_frames:
            with self.subTest(site_frame=frame):
                self.assertIn(frame, doc_frames)

        manager = WebSocketSubscriptionManager(config)
        first = FakeWebSocket()
        second = FakeWebSocket()
        try:
            manager.handle_message(
                first,
                {
                    "type": "subscribe",
                    "subscription_id": "sub-1",
                    "scope": {"cameras": ["front_door"]},
                },
            )
            manager.handle_local_event("front_door/motion/state", "first")
            cursor = first.messages[-1]["cursor"]
            manager.remove_connection(first)
            manager.handle_local_event("front_door/motion/state", "missed-1")
            manager.handle_local_event("back_yard/motion/state", "unrelated")
            manager.handle_local_event("front_door/motion/state", "missed-2")
            manager.handle_message(
                second,
                {
                    "type": "subscribe",
                    "subscription_id": "sub-2",
                    "scope": {"cameras": ["front_door"]},
                    "cursor": cursor,
                },
            )
            manager.handle_local_event("front_door/motion/state", "live")
            replay_frames = list(second.messages)
        finally:
            manager.close()
        for frame in replay_frames:
            with self.subTest(replay_frame=frame):
                self.assertIn(frame, doc_frames)

        manager = WebSocketSubscriptionManager(
            config, allowed_cameras_provider=lambda _ws: {"front_door"}
        )
        forbidden_ws = FakeWebSocket()
        try:
            manager.handle_message(
                forbidden_ws,
                {
                    "type": "subscribe",
                    "subscription_id": "sub-denied",
                    "scope": {"cameras": ["back_yard"]},
                },
            )
            self.assertIn(forbidden_ws.messages[0], doc_frames)
        finally:
            manager.close()

    def test_scale_config_doc_documents_list_api_and_semantic_status_examples(
        self,
    ) -> None:
        content = " ".join(SCALE_CONFIG_DOC.read_text(encoding="utf-8").split())
        for phrase in (
            "List Pagination, Filtering, and Field Trimming",
            "X-Next-Cursor",
            "Invalid cursor",
            "/events?limit=2&fields=id,label,camera&sort=date_desc&has_clip=1",
            "/cameras?site=site-a&fields=camera,site,detect_fps,record_enabled",
            "/nodes?site=site-a&limit=1&fields=node_id,site_id",
            "Default responses trim detail fields",
            "constant number of SELECT statements",
            "myVision/test/http_api/test_http_scale_list_pagination.py",
            "Inspect Semantic Index Status",
            "GET /semantic/index/status",
            "enabled_cameras",
            "active_model_version",
            "test_semantic_index_status_endpoint",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, content)

        blocks = load_json_blocks(
            SCALE_CONFIG_DOC, section="Management API and Operations"
        )
        dict_blocks = [block for block in blocks if isinstance(block, dict)]
        self.assertIn({"success": False, "message": "Invalid cursor"}, dict_blocks)
        cameras_example = {
            "cameras": [
                {
                    "camera": "front_door",
                    "site": "site-a",
                    "detect_fps": 5,
                    "record_enabled": False,
                }
            ],
            "count": 1,
            "total": 1,
            "next_cursor": None,
        }
        self.assertIn(cameras_example, dict_blocks)
        nodes_example = next(
            (
                block
                for block in dict_blocks
                if block.get("nodes")
                and block.get("total") == 2
                and block.get("next_cursor") == "<opaque-cursor>"
            ),
            None,
        )
        self.assertIsNotNone(nodes_example)
        semantic_example = next(
            (
                block
                for block in dict_blocks
                if block.get("enabled") is True
                and block.get("enabled_cameras") == ["front_door"]
            ),
            None,
        )
        self.assertIsNotNone(semantic_example)
        self.assertEqual(
            set(semantic_example["status"]),
            {
                "active_model_version",
                "state",
                "queryable",
                "incomplete",
                "coverage_start",
                "coverage_end",
                "backfill_completed",
                "backfill_total",
                "backfill_progress",
                "lag_seconds",
                "degraded_reason",
                "warning",
            },
        )
        self.assertEqual(
            set(semantic_example["status"]["active_model_version"]),
            {"model_id", "model_version", "dimensions", "preprocessing_version"},
        )

    def test_scale_config_doc_documents_runtime_entrypoints(self) -> None:
        content = " ".join(SCALE_CONFIG_DOC.read_text(encoding="utf-8").split())
        for phrase in (
            "Runtime Entrypoints and Deployment",
            "python3 -u -m myVision --mode all-in-one",
            "python3 -u -m myVision --mode control-plane",
            "python3 -u -m myVision --mode edge-agent",
            "deploy/scale/",
            "FRIGATE_DEPLOYMENT_MODE",
            "FRIGATE_API_HOST",
            "FRIGATE_API_PORT",
            "FRIGATE_CONTROL_PLANE_URL",
            "/edge/connect",
            "no external",
            "Home Assistant",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, content)
        for directory in ("all-in-one", "control-plane", "edge-agent"):
            self.assertTrue(
                (
                    REPO_ROOT / "deploy" / "scale" / directory / "docker-compose.yml"
                ).is_file()
            )
            self.assertTrue(
                (
                    REPO_ROOT / "deploy" / "scale" / directory / "config" / "config.yml"
                ).is_file()
            )

    def test_scale_config_doc_documents_single_node_migration(self) -> None:
        content = " ".join(SCALE_CONFIG_DOC.read_text(encoding="utf-8").split())
        for phrase in (
            "Single-Node to Cluster Migration",
            "myVision/scale/migration.py",
            "python3 -m myVision.scale.migration migrate",
            "--source-config",
            "--source-database",
            "--control-plane-config",
            "--control-plane-database",
            "--control-plane-url",
            "python3 -m myVision.scale.migration rollback",
            "--manifest",
            "already_rolled_back",
            "scale_*",
            "GET /events",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, content)

    def test_architecture_doc_documents_single_node_migration(self) -> None:
        content = " ".join(SCALE_ARCHITECTURE_DOC.read_text(encoding="utf-8").split())
        for phrase in (
            "Single-Node Migration Architecture",
            "migrate_single_node_to_cluster",
            "rollback_single_node_migration",
            "INSERT OR IGNORE",
            "manifest.json",
            "migratehistory",
            "failed-rolled-back",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, content)

    def test_architecture_doc_documents_deployment_entrypoints(self) -> None:
        content = " ".join(SCALE_ARCHITECTURE_DOC.read_text(encoding="utf-8").split())
        for phrase in (
            "Deployment Entrypoints",
            "myVision/scale/entrypoints.py",
            "resolve_deployment_mode",
            "run_all_in_one",
            "ControlPlaneRuntime",
            "EdgeAgentRuntime",
            "/edge/connect",
            "desired_state_report",
            "deploy/scale/",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, content)

    def test_architecture_doc_documents_frontend_state_management(self) -> None:
        content = " ".join(SCALE_ARCHITECTURE_DOC.read_text(encoding="utf-8").split())
        for phrase in (
            "Frontend State Management",
            "web/src/api/ws.ts",
            "wsState",
            "processWsMessage",
            "dispatchLegacyMessage",
            "camera_activity",
            "web/src/api/WsProvider.tsx",
            "WsSubscriptionContext",
            "getSubscriptionCursor",
            "resetWsStore",
            "web/src/utils/wsSubscriptionProtocol.ts",
            "isSubscriptionFrame",
            "nextSubscriptionCursor",
            "buildCameraStatusSubscription",
            "CAMERA_STATUS_TOPICS",
            "camera-status:back_yard,front_door",
            "useCameraStatusSubscription",
            "cameraPagination.ts",
            "DEFAULT_CAMERA_PAGE_SIZE = 12",
            "clampCameraPage",
            "paginateCameras",
            "LiveDashboardView.tsx",
            'data-testid="camera-pagination"',
            "IntersectionObserver",
            "ScaleManagementMetrics.tsx",
            "documentTitle.scale",
            "npm run i18n:extract",
            "ws-subscription-protocol.test.ts",
            "camera-pagination.test.ts",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, content)

        blocks = load_json_blocks(
            SCALE_ARCHITECTURE_DOC, section="Frontend State Management"
        )
        status_request = {
            "type": "subscribe",
            "subscription_id": "camera-status:back_yard,front_door",
            "scope": {
                "cameras": ["back_yard", "front_door"],
                "topics": [
                    "camera_activity",
                    "camera_activity/*",
                    "*/+/state",
                ],
            },
        }
        self.assertIn(status_request, blocks)

    def test_capacity_validation_doc_documents_measured_report(self) -> None:
        content = " ".join(
            SCALE_CAPACITY_VALIDATION_DOC.read_text(encoding="utf-8").split()
        )
        for phrase in (
            "Scale Capacity Validation",
            "collect_scale_capacity_report.py --preset full",
            "1000 cameras",
            "16 edge nodes",
            "1M, 2M, and 5M events per day",
            "90 day retention",
            "62.5 percent",
            "89.286 percent",
            "1000 cameras",
            "12,597 items per second",
            "3.737 ms",
            "5.765 ms",
            "0.039 ms",
            "0.035 ms",
            "1761.723 embeddings per second",
            "23.148 embeddings per second",
            "2.083 days",
            "4.167 days",
            "6.4 GB",
            "576 GB",
            "822.857 GB",
            "3888 TB",
            "5554.286 TB",
            "-33.333 percent",
            "+4.167 percent",
            "+100 percent",
            "GPU and NPU utilization MUST be measured",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, content)

    def test_resilience_drill_doc_documents_drills_and_conclusions(self) -> None:
        content = " ".join(
            SCALE_RESILIENCE_DRILLS_DOC.read_text(encoding="utf-8").split()
        )
        for phrase in (
            "Scale Resilience Drills",
            "scripts/run_scale_resilience_drills.py",
            "--output /tmp/scale-resilience-drills.json",
            "test_scale_resilience_drills",
            "control_plane_loss",
            "edge_node_loss",
            "network_partition_lease_expiry",
            "cordon_drain_migration",
            "model_shadow_switch_and_rollback",
            "No silent data loss",
            "Duplicates explainable",
            "Recovery executable",
            "stale_epoch",
            "lease_expired",
            "five duplicates",
            "Lost events: `0`",
            "embed:v2:3:prep-1",
            "embed:v1:3:prep-1",
            "all five drills",
            "when any drill check fails",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, content)

    def test_operations_runbook_documents_switches_rollback_and_compatibility(
        self,
    ) -> None:
        content = " ".join(
            SCALE_OPERATIONS_RUNBOOK_DOC.read_text(encoding="utf-8").split()
        )
        for phrase in (
            "Scale Operations Runbook",
            "scripts/run_scale_operations_drill.py",
            "myVision.test.test_scale_operations_drill",
            "FRIGATE_DEPLOYMENT_MODE",
            "semantic_search.enabled",
            "MYVISION_RUNTIME_COMPATIBILITY",
            "legacy-per-camera",
            "node-pool",
            "python3 -m myVision.scale.migration migrate",
            "python3 -m myVision.scale.migration rollback",
            "--source-config",
            "--source-database",
            "--control-plane-config",
            "--control-plane-database",
            "--node-id",
            "--site-id",
            "--control-plane-url",
            "--migration-dir",
            "--capability",
            "--manifest",
            "failed-rolled-back",
            "already_rolled_back",
            "INSERT OR IGNORE",
            "scale_*",
            "eventvector",
            "29 individual checks",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, content)
        scale_content = " ".join(SCALE_CONFIG_DOC.read_text(encoding="utf-8").split())
        self.assertIn("../development/scale-operations-runbook.md", scale_content)

    def test_config_reference_documents_scale_fields_and_defaults(self) -> None:
        reference = load_first_yaml_block(CONFIG_REFERENCE_DOC)
        deployment = reference["deployment"]
        self.assertEqual(deployment["mode"], "all-in-one")
        self.assertIsNone(deployment["node_id"])
        self.assertIsNone(deployment["control_plane_url"])
        self.assertEqual(deployment["media_access"]["mode"], "direct-signed")
        self.assertEqual(deployment["media_access"]["grant_ttl_seconds"], 300)

        semantic = reference["semantic_search"]
        self.assertFalse(semantic["enabled"])
        self.assertEqual(semantic["candidate_limit"], 500)
        self.assertEqual(semantic["fusion_version"], "v1")
        self.assertEqual(semantic["visual_weight"], 0.65)
        self.assertEqual(semantic["description_weight"], 0.35)

        sites = reference["sites"]
        self.assertIn("site-a", sites)
        self.assertEqual(sites["site-a"]["name"], "Site A")
        self.assertIn("enabled", sites["site-a"]["semantic_search"])
        self.assertEqual(sites["site-a"]["retention_policy"]["template"], "90d")
        self.assertEqual(sites["site-a"]["capacity_budget"]["reserved_ratio"], 0.3)
        self.assertIn(
            "retention_warning_days",
            sites["site-a"]["capacity_alert_thresholds"],
        )

        edge_nodes = reference["edge_nodes"]
        self.assertEqual(edge_nodes["edge-1"]["site"], "site-a")
        self.assertEqual(edge_nodes["edge-1"]["capabilities"], ["gpu"])
        self.assertEqual(edge_nodes["edge-1"]["capacity_budget"]["max_cameras"], 70)
        self.assertNotIn("capacity_alert_thresholds", edge_nodes["edge-1"])

        self.assertEqual(reference["retention_policy"]["template"], "90d")
        self.assertIn("asset_overrides", reference["retention_policy"])
        self.assertEqual(reference["capacity_budget"]["reserved_ratio"], 0.3)
        self.assertIn("event_rate", reference["capacity_alert_thresholds"])
        camera = reference["cameras"]["back"]
        self.assertIn("site", camera)
        self.assertIn("semantic_search", camera)
        self.assertIn("retention_policy", camera)
        self.assertIn("capacity_budget", camera)

        config = FrigateConfig(
            mqtt={"host": "mqtt"},
            deployment=deployment,
            semantic_search=semantic,
            sites=sites,
            edge_nodes=edge_nodes,
            retention_policy=reference["retention_policy"],
            capacity_budget=reference["capacity_budget"],
            capacity_alert_thresholds=reference["capacity_alert_thresholds"],
            cameras={
                "back": {
                    "ffmpeg": {
                        "inputs": [
                            {
                                "path": "rtsp://10.0.0.1:554/video",
                                "roles": ["detect"],
                            }
                        ]
                    },
                    "detect": {"height": 1080, "width": 1920, "fps": 5},
                    "site": camera["site"],
                    "semantic_search": camera["semantic_search"],
                    "retention_policy": camera["retention_policy"],
                    "capacity_budget": camera["capacity_budget"],
                }
            },
        )
        self.assertEqual(config.deployment.mode, DeploymentModeEnum.all_in_one)
        self.assertEqual(config.semantic_search.candidate_limit, 500)
        self.assertEqual(config.sites["site-a"].name, "Site A")
        self.assertEqual(config.edge_nodes["edge-1"].site, "site-a")
        self.assertEqual(config.capacity_budget.reserved_ratio, 0.3)
        self.assertEqual(config.cameras["back"].retention_policy.template.value, "90d")

        content = " ".join(CONFIG_REFERENCE_DOC.read_text(encoding="utf-8").split())
        for phrase in (
            "../scale.md",
            "deployment:",
            "media_access:",
            "sites:",
            "edge_nodes:",
            "retention_policy:",
            "capacity_budget:",
            "capacity_alert_thresholds:",
            "candidate_limit:",
            "fusion_version:",
            "visual_weight:",
            "description_weight:",
            "asset_overrides:",
            "reserved_ratio:",
            "Site that owns this camera",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, content)

    def test_deployment_guide_documents_modes_network_rollback_and_capacity(
        self,
    ) -> None:
        content = " ".join(
            SCALE_DEPLOYMENT_GUIDE_DOC.read_text(encoding="utf-8").split()
        )
        for phrase in (
            "Scale Deployment Guide",
            "Deployment Modes",
            "all-in-one",
            "control-plane",
            "edge-agent",
            "python3 -u -m myVision --validate-config",
            "FRIGATE_DEPLOYMENT_MODE",
            "FRIGATE_API_HOST",
            "FRIGATE_API_PORT",
            "FRIGATE_NODE_ID",
            "FRIGATE_CONTROL_PLANE_URL",
            "FRIGATE_EDGE_ROOT_DIR",
            "MYVISION_RUNTIME_COMPATIBILITY",
            "node-pool",
            "legacy-per-camera",
            "docker compose up -d",
            "deploy/scale/all-in-one",
            "deploy/scale/control-plane",
            "deploy/scale/edge-agent",
            "direct-signed",
            "tunnel-gateway",
            "gateway_url",
            "gateway_token",
            "signing_key",
            "No inbound connection to an edge private network is required",
            "never requires inbound access to the edge private network",
            "/edge/connect",
            "python3 -m myVision.scale.migration migrate",
            "python3 -m myVision.scale.migration rollback",
            "--source-config",
            "--source-database",
            "--control-plane-config",
            "--control-plane-database",
            "--node-id",
            "--site-id",
            "--control-plane-url",
            "--migration-dir",
            "--capability",
            "--manifest",
            "already_rolled_back",
            "failed-rolled-back",
            "collect_scale_baseline.py --preset scale",
            "collect_scale_capacity_report.py --preset full",
            "1,000 cameras require 15 to 20 edge nodes",
            "GPU and NPU utilization MUST be measured",
            "capacity_budget",
            "capacity_alert_thresholds",
            "retention_policy",
            "../configuration/scale.md",
            "../development/scale-operations-runbook.md",
            "../development/scale-baseline.md",
            "../development/scale-capacity-validation.md",
            "../development/scale-resilience-drills.md",
            "../development/scale-architecture.md",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, content)
        sidebar = SIDEBAR_DOC.read_text(encoding="utf-8")
        self.assertIn('"guides/scale_deployment"', sidebar)

    def test_configuration_and_installation_pages_link_scale_guides(self) -> None:
        config_content = " ".join(CONFIG_DOC.read_text(encoding="utf-8").split())
        for phrase in (
            "Scale and multi-site deployments",
            "./scale.md",
            "../guides/scale_deployment.md",
            "../development/scale-operations-runbook.md",
        ):
            with self.subTest(config_phrase=phrase):
                self.assertIn(phrase, config_content)

        planning_content = " ".join(
            PLANNING_SETUP_DOC.read_text(encoding="utf-8").split()
        )
        for phrase in (
            "../guides/scale_deployment.md",
            "../configuration/scale.md",
            "../development/scale-baseline.md",
            "../development/scale-capacity-validation.md",
        ):
            with self.subTest(planning_phrase=phrase):
                self.assertIn(phrase, planning_content)

        installation_content = " ".join(
            INSTALLATION_DOC.read_text(encoding="utf-8").split()
        )
        for phrase in (
            "../guides/scale_deployment.md",
            "../configuration/scale.md",
        ):
            with self.subTest(installation_phrase=phrase):
                self.assertIn(phrase, installation_content)

        readme = " ".join(SCALE_DEPLOY_README.read_text(encoding="utf-8").split())
        for phrase in (
            "../../docs/docs/guides/scale_deployment.md",
            "../../docs/docs/configuration/scale.md",
            "../../docs/docs/development/scale-operations-runbook.md",
            "../../docs/docs/development/scale-baseline.md",
            "../../docs/docs/development/scale-capacity-validation.md",
            "../../docs/docs/development/scale-resilience-drills.md",
            "CONFIG_FILE=",
            "--validate-config",
            "FRIGATE_DEPLOYMENT_MODE",
            "MYVISION_RUNTIME_COMPATIBILITY",
            "python3 -m myVision.scale.migration migrate",
            "python3 -m myVision.scale.migration rollback",
            "--migration-dir",
            "--manifest",
            "already_rolled_back",
            "scripts/run_scale_operations_drill.py",
            "GPU and NPU utilization MUST be measured",
        ):
            with self.subTest(readme_phrase=phrase):
                self.assertIn(phrase, readme)

    def test_capacity_planning_docs_cross_link_deployment_and_sizing(self) -> None:
        baseline = " ".join(SCALE_BASELINE_DOC.read_text(encoding="utf-8").split())
        validation = " ".join(
            SCALE_CAPACITY_VALIDATION_DOC.read_text(encoding="utf-8").split()
        )
        for phrase in (
            "../guides/scale_deployment.md",
            "../configuration/scale.md",
            "scale-capacity-validation.md",
            "scale-operations-runbook.md",
            "capacity_budget",
            "capacity_alert_thresholds",
            "retention_policy",
        ):
            with self.subTest(baseline_phrase=phrase):
                self.assertIn(phrase, baseline)
        for phrase in (
            "../guides/scale_deployment.md",
            "scale-baseline.md",
            "../configuration/scale.md",
            "scale-operations-runbook.md",
            "Deployment Sizing Checklist",
            "capacity_budget.max_cameras",
            "reserved_ratio",
            "max_event_rate",
            "max_embedding_rate",
            "max_storage_bytes",
            "max_accelerator_slots",
            "asset_overrides",
            "capacity_alert_thresholds",
            "collect_scale_baseline.py --preset scale",
            "collect_scale_capacity_report.py --preset full",
            "GET /capacity/metrics",
            "GET /capacity/summary",
            "POST /scheduler/admission",
            "GPU and NPU utilization MUST be measured",
        ):
            with self.subTest(validation_phrase=phrase):
                self.assertIn(phrase, validation)


if __name__ == "__main__":
    unittest.main()
