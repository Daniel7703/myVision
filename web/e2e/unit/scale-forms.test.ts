import assert from "node:assert/strict";
import { test } from "node:test";

import { AxiosError } from "axios";

import {
  ScaleApiError,
  isScaleAuthError,
  isScaleLeaseConflict,
  isScaleNodeInUse,
  isScaleNotFound,
  isScalePlacementConflict,
  isScalePlacementServiceUnavailable,
  isScalePlacementUnavailable,
  isScaleReferenceConflict,
  isScaleRetryableError,
  isScaleVersionConflict,
} from "../../src/api/scale.ts";
import {
  addTags,
  buildEdgeNodePayload,
  buildNodeRegistrationPayload,
  buildSitePayload,
  edgeNodeFormFromConfig,
  emptyEdgeNodeForm,
  emptyNodeRegistrationForm,
  emptySiteForm,
  isValidIdentifier,
  removeTag,
  siteFormFromSite,
  validateEdgeNodeForm,
  validateNodeRegistrationForm,
  validateSiteForm,
} from "../../src/views/system/scale/forms.ts";

test("site form validates identifiers and custom retention days", () => {
  assert.equal(isValidIdentifier("front-yard"), true);
  assert.equal(isValidIdentifier("no spaces"), false);
  assert.equal(isValidIdentifier("slash/id"), false);
  assert.equal(isValidIdentifier("back\\slash"), false);
  assert.equal(isValidIdentifier(".."), false);
  assert.equal(isValidIdentifier("a".repeat(128)), true);
  assert.equal(isValidIdentifier("a".repeat(129)), false);

  const form = emptySiteForm("front-yard");
  assert.deepEqual(validateSiteForm(form), {});

  const invalid = emptySiteForm();
  invalid.retentionEnabled = true;
  invalid.retentionTemplate = "custom";
  const errors = validateSiteForm(invalid);
  assert.equal(errors.site_id, "identifier");
  assert.equal(errors["retention_policy.retention_days"], "required");

  invalid.retentionDays = "0";
  invalid.assetOverrides.recordings = "1.5";
  assert.equal(
    validateSiteForm(invalid)["retention_policy.retention_days"],
    "positive_integer",
  );
  assert.equal(
    validateSiteForm(invalid)["retention_policy.asset_overrides.recordings"],
    "positive_integer",
  );
});

test("site form validates budget ratios and alert thresholds", () => {
  const form = emptySiteForm("site-a");
  form.budgetEnabled = true;
  form.budget.maxCameras = "-1";
  form.budget.reservedRatio = "1";
  form.alertsEnabled = true;
  form.alerts.capacityRatio = "1.1";
  form.alerts.retentionWarningDays = "0";

  const errors = validateSiteForm(form);
  assert.equal(errors["capacity_budget.max_cameras"], "non_negative_integer");
  assert.equal(errors["capacity_budget.reserved_ratio"], "ratio");
  assert.equal(
    errors["capacity_alert_thresholds.capacity_ratio"],
    "ratio_inclusive",
  );
  assert.equal(
    errors["capacity_alert_thresholds.retention_warning_days"],
    "positive_integer",
  );

  form.budget.reservedRatio = "0";
  form.alerts.capacityRatio = "1";
  form.alerts.retentionWarningDays = "7";
  form.budget.maxCameras = "0";
  assert.deepEqual(validateSiteForm(form), {});
});

test("site payload serializes inheritance and configured sections", () => {
  const inherited = emptySiteForm("site-a");
  assert.deepEqual(buildSitePayload(inherited), {
    name: null,
    semantic_search: { enabled: null },
    retention_policy: null,
    capacity_budget: null,
    capacity_alert_thresholds: null,
  });

  const configured = emptySiteForm("site-b");
  configured.name = "  Warehouse  ";
  configured.semanticMode = "enabled";
  configured.retentionEnabled = true;
  configured.retentionTemplate = "custom";
  configured.retentionDays = "45";
  configured.assetOverrides.recordings = "30";
  configured.budgetEnabled = true;
  configured.budget.maxCameras = "12";
  configured.budget.maxEventRate = "4.5";
  configured.budget.reservedRatio = "";
  configured.alertsEnabled = true;
  configured.alerts.eventRate = "2";
  configured.alerts.capacityRatio = "0.85";

  assert.deepEqual(buildSitePayload(configured), {
    name: "Warehouse",
    semantic_search: { enabled: true },
    retention_policy: {
      template: "custom",
      retention_days: 45,
      asset_overrides: {
        recordings: 30,
        event_clips: null,
        event_metadata: null,
        thumbnails: null,
        semantic_vectors: null,
      },
    },
    capacity_budget: {
      max_cameras: 12,
      max_event_rate: 4.5,
      max_embedding_rate: null,
      max_storage_bytes: null,
      max_accelerator_slots: null,
      reserved_ratio: 0.3,
    },
    capacity_alert_thresholds: {
      event_rate: 2,
      capacity_ratio: 0.85,
      embedding_latency_ms: null,
      retention_warning_days: null,
    },
  });

  configured.semanticMode = "disabled";
  assert.equal(buildSitePayload(configured).semantic_search.enabled, false);
});

test("site form round-trips a configured site response", () => {
  const form = siteFormFromSite({
    site_id: "site-a",
    name: "Main site",
    configured: true,
    semantic_search: { enabled: false },
    retention_policy: {
      template: "90d",
      retention_days: 90,
      asset_overrides: { recordings: 60 },
    },
    capacity_budget: {
      max_cameras: 8,
      max_event_rate: 3.25,
      max_embedding_rate: null,
      max_storage_bytes: 1000,
      max_accelerator_slots: 4,
      reserved_ratio: 0.25,
    },
    capacity_alert_thresholds: {
      event_rate: 2.5,
      capacity_ratio: 0.9,
      embedding_latency_ms: 250,
      retention_warning_days: 10,
    },
    node_ids: [],
    camera_ids: [],
    camera_count: 0,
    node_count: 0,
  });

  assert.equal(form.siteId, "site-a");
  assert.equal(form.name, "Main site");
  assert.equal(form.semanticMode, "disabled");
  assert.equal(form.retentionEnabled, true);
  assert.equal(form.retentionTemplate, "90d");
  assert.equal(form.assetOverrides.recordings, "60");
  assert.equal(form.budget.reservedRatio, "0.25");
  assert.equal(form.alerts.retentionWarningDays, "10");
});

test("edge node tags normalize and edge node forms serialize", () => {
  const tags = addTags(["gpu", "gpu"], "npu, embedding \n inference");
  assert.deepEqual(tags, ["gpu", "npu", "embedding", "inference"]);
  assert.deepEqual(removeTag(tags, "npu"), ["gpu", "embedding", "inference"]);

  const empty = emptyEdgeNodeForm("edge-1");
  assert.deepEqual(validateEdgeNodeForm(empty), {});
  assert.deepEqual(buildEdgeNodePayload(empty), {
    site: null,
    capabilities: [],
    capacity_budget: null,
    deployment: null,
  });

  empty.site = "missing-site";
  empty.capabilities = ["", "valid"];
  empty.budgetEnabled = true;
  empty.budget.reservedRatio = "1.2";
  const errors = validateEdgeNodeForm(empty, { siteIds: ["site-a"] });
  assert.equal(errors.site, "unknown_site");
  assert.equal(errors.capabilities, "invalid_capabilities");
  assert.equal(errors["capacity_budget.reserved_ratio"], "ratio");

  const configured = edgeNodeFormFromConfig({
    node_id: "edge-1",
    site: "site-a",
    capabilities: ["gpu", "npu"],
    capacity_budget: { max_cameras: 4, reserved_ratio: 0.2 },
  });
  assert.equal(configured.budgetEnabled, true);
  assert.equal(configured.site, "site-a");
  configured.site = " site-a ";
  configured.capabilities = [" gpu ", "gpu"];
  assert.deepEqual(buildEdgeNodePayload(configured), {
    site: "site-a",
    capabilities: ["gpu"],
    capacity_budget: {
      max_cameras: 4,
      max_event_rate: null,
      max_embedding_rate: null,
      max_storage_bytes: null,
      max_accelerator_slots: null,
      reserved_ratio: 0.2,
    },
    deployment: null,
  });
});

test("edge node deployment form validates and serializes SSH deployment settings", () => {
  const form = emptyEdgeNodeForm("edge-1");
  form.deploymentEnabled = true;
  form.deployment.host = "bad host";
  form.deployment.sshPort = "70000";
  form.deployment.username = "-bad";
  form.deployment.password = "bad\npassword";
  form.deployment.remoteDir = "relative/../bad";
  form.deployment.controlPlaneUrl = "ftp://control-plane";
  form.deployment.mediaPort = "0";
  form.deployment.publicBaseUrl = "http://edge-1:5002?x=1";
  const errors = validateEdgeNodeForm(form);
  assert.equal(errors["deployment.host"], "deployment_host");
  assert.equal(errors["deployment.ssh_port"], "port");
  assert.equal(errors["deployment.username"], "deployment_username");
  assert.equal(errors["deployment.password"], "deployment_password");
  assert.equal(errors["deployment.remote_dir"], "deployment_remote_dir");
  assert.equal(
    errors["deployment.control_plane_url"],
    "deployment_control_plane_url",
  );
  assert.equal(errors["deployment.media_port"], "port");
  assert.equal(
    errors["deployment.public_base_url"],
    "deployment_public_base_url",
  );

  form.deployment.host = "edge-1.local";
  form.deployment.sshPort = "2222";
  form.deployment.username = "deploy";
  form.deployment.identityFile = "/root/.ssh/id_ed25519";
  form.deployment.password = "s3cret pass";
  form.deployment.remoteDir = "/opt/frigate-edge/edge-1";
  form.deployment.image = "ghcr.io/example/frigate:edge";
  form.deployment.controlPlaneUrl = "wss://control.example.com/edge/connect";
  form.deployment.mediaPort = "5002";
  form.deployment.publicBaseUrl = "https://edge.example.com/media";
  assert.deepEqual(validateEdgeNodeForm(form), {});
  assert.deepEqual(buildEdgeNodePayload(form), {
    site: null,
    capabilities: [],
    capacity_budget: null,
    deployment: {
      host: "edge-1.local",
      ssh_port: 2222,
      username: "deploy",
      identity_file: "/root/.ssh/id_ed25519",
      password: "s3cret pass",
      remote_dir: "/opt/frigate-edge/edge-1",
      image: "ghcr.io/example/frigate:edge",
      control_plane_url: "wss://control.example.com/edge/connect",
      media_port: 5002,
      public_base_url: "https://edge.example.com/media",
    },
  });

  const roundTrip = edgeNodeFormFromConfig({
    node_id: "edge-1",
    site: null,
    capabilities: [],
    capacity_budget: null,
    deployment: {
      host: "edge-1.local",
      ssh_port: 2222,
      username: "deploy",
      identity_file: "/root/.ssh/id_ed25519",
      password: "s3cret pass",
      remote_dir: "/opt/frigate-edge/edge-1",
      image: "ghcr.io/example/frigate:edge",
      control_plane_url: "wss://control.example.com/edge/connect",
      media_port: 5002,
      public_base_url: "https://edge.example.com/media",
    },
  });
  assert.equal(roundTrip.deploymentEnabled, true);
  assert.deepEqual(roundTrip.deployment, form.deployment);

  const defaults = emptyEdgeNodeForm("edge-2");
  defaults.deploymentEnabled = true;
  defaults.deployment.host = " edge-2.local ";
  assert.deepEqual(validateEdgeNodeForm(defaults), {});
  assert.deepEqual(buildEdgeNodePayload(defaults).deployment, {
    host: "edge-2.local",
    ssh_port: 22,
    username: "root",
    identity_file: null,
    password: null,
    remote_dir: null,
    image: "ghcr.io/daniel7703/myvision:stable",
    control_plane_url: null,
    media_port: 5002,
    public_base_url: null,
  });

  const legacy = edgeNodeFormFromConfig({
    node_id: "edge-2",
    site: null,
    capabilities: [],
    capacity_budget: null,
    deployment: {
      host: "edge-2.local",
      image: "ghcr.io/blakeblackshear/frigate:stable",
    },
  });
  assert.equal(legacy.deployment.image, "ghcr.io/daniel7703/myvision:stable");
  assert.equal(
    buildEdgeNodePayload(legacy).deployment?.image,
    "ghcr.io/daniel7703/myvision:stable",
  );
});

test("node registration validates and serializes structured capabilities", () => {
  const defaultForm = emptyNodeRegistrationForm();
  assert.equal(defaultForm.version, "0.0.0");
  assert.equal(validateNodeRegistrationForm(defaultForm).node_id, "identifier");
  assert.deepEqual(buildNodeRegistrationPayload(defaultForm), {
    node_id: "",
    site_id: null,
    version: "0.0.0",
    capabilities: {
      gpu: false,
      npu: false,
      embedding_models: [],
      stream_capacity: 0,
      cpu_cores: 0,
      memory_bytes: 0,
      disk_bytes: 0,
      network_mbps: 0,
      features: [],
    },
  });

  const invalidForm = emptyNodeRegistrationForm();
  invalidForm.nodeId = "edge-1";
  invalidForm.siteId = "bad site";
  invalidForm.version = "v".repeat(65);
  invalidForm.embeddingModels = [""];
  invalidForm.features = ["x".repeat(129)];
  invalidForm.streamCapacity = "-1";
  invalidForm.cpuCores = "-0.5";
  invalidForm.memoryBytes = "1.5";
  invalidForm.diskBytes = "not-a-number";
  invalidForm.networkMbps = "-2";
  const errors = validateNodeRegistrationForm(invalidForm);
  assert.equal(errors.site_id, "identifier");
  assert.equal(errors.version, "version_too_long");
  assert.equal(errors["capabilities.embedding_models"], "invalid_capabilities");
  assert.equal(errors["capabilities.features"], "invalid_capabilities");
  assert.equal(errors["capabilities.stream_capacity"], "non_negative_integer");
  assert.equal(errors["capabilities.cpu_cores"], "non_negative_number");
  assert.equal(errors["capabilities.memory_bytes"], "invalid_number");
  assert.equal(errors["capabilities.disk_bytes"], "invalid_number");
  assert.equal(errors["capabilities.network_mbps"], "non_negative_number");

  const validForm = emptyNodeRegistrationForm();
  validForm.nodeId = "edge-1";
  validForm.siteId = "site-a";
  validForm.version = " 1.2.3 ";
  validForm.gpu = true;
  validForm.npu = true;
  validForm.embeddingModels = ["clip", "clip"];
  validForm.streamCapacity = "16";
  validForm.cpuCores = "8.5";
  validForm.memoryBytes = "32000000000";
  validForm.diskBytes = "1000000000000";
  validForm.networkMbps = "2500";
  validForm.features = ["recording", "inference"];
  assert.deepEqual(validateNodeRegistrationForm(validForm), {});
  assert.deepEqual(buildNodeRegistrationPayload(validForm), {
    node_id: "edge-1",
    site_id: "site-a",
    version: "1.2.3",
    capabilities: {
      gpu: true,
      npu: true,
      embedding_models: ["clip"],
      stream_capacity: 16,
      cpu_cores: 8.5,
      memory_bytes: 32000000000,
      disk_bytes: 1000000000000,
      network_mbps: 2500,
      features: ["recording", "inference"],
    },
  });
});

function apiError(status: number, data: unknown) {
  return new AxiosError(
    "Request failed",
    "ERR_BAD_REQUEST",
    undefined,
    undefined,
    {
      status,
      statusText: "error",
      data,
      headers: {},
      config: {},
    } as never,
  );
}

test("API errors parse structured, FastAPI, and network formats", () => {
  const conflict = ScaleApiError.from(
    apiError(409, {
      error: {
        code: "version_conflict",
        message: "stale etag",
        current_version: 7,
        current_etag: '"abc"',
      },
    }),
  );
  assert.equal(conflict.status, 409);
  assert.equal(conflict.code, "version_conflict");
  assert.equal(conflict.currentVersion, 7);
  assert.equal(conflict.currentEtag, '"abc"');
  assert.equal(isScaleVersionConflict(conflict), true);
  assert.equal(isScaleReferenceConflict(conflict), false);

  const reference = ScaleApiError.from(
    apiError(409, {
      error: {
        code: "reference_conflict",
        message: "in use",
        references: { cameras: ["front"], edge_nodes: ["edge-1"] },
      },
    }),
  );
  assert.deepEqual(reference.references, {
    cameras: ["front"],
    edge_nodes: ["edge-1"],
  });
  assert.equal(isScaleReferenceConflict(reference), true);

  const nodeInUse = ScaleApiError.from(
    apiError(409, {
      error: {
        code: "node_in_use",
        message: "busy",
        node_id: "edge-1",
        draining: true,
        active_cameras: ["front", "driveway", 4],
      },
    }),
  );
  assert.equal(nodeInUse.status, 409);
  assert.equal(nodeInUse.code, "node_in_use");
  assert.equal(nodeInUse.draining, true);
  assert.deepEqual(nodeInUse.activeCameras, ["front", "driveway"]);
  assert.equal(isScaleNodeInUse(nodeInUse), true);
  assert.equal(isScaleNodeInUse(reference), false);

  const validation = ScaleApiError.from(
    apiError(422, {
      detail: [
        {
          loc: ["body", "retention_policy", "retention_days"],
          msg: "must be positive",
        },
      ],
    }),
  );
  assert.equal(validation.code, "validation_error");
  assert.equal(validation.fieldPath, "retention_policy.retention_days");
  assert.deepEqual(validation.fieldErrors, [
    {
      path: "retention_policy.retention_days",
      message: "must be positive",
    },
  ]);

  const forbidden = ScaleApiError.from(apiError(403, { detail: "admin only" }));
  assert.equal(forbidden.code, "permission_denied");
  assert.equal(isScaleAuthError(forbidden), true);

  const locked = ScaleApiError.from(
    apiError(503, {
      error: { code: "config_locked", message: "try again" },
    }),
  );
  assert.equal(isScaleRetryableError(locked), true);

  const network = ScaleApiError.from(
    new AxiosError("Network Error", "ERR_NETWORK"),
  );
  assert.equal(network.code, "network_error");
  assert.equal(isScaleRetryableError(network), true);
});

test("placement API errors parse structured diagnostics and helpers", () => {
  const conflict = ScaleApiError.from(
    apiError(409, {
      error: { code: "placement_conflict", message: "already assigned" },
    }),
  );
  assert.equal(conflict.status, 409);
  assert.equal(isScalePlacementConflict(conflict), true);
  assert.equal(isScalePlacementUnavailable(conflict), false);

  const unavailable = ScaleApiError.from(
    apiError(409, {
      error: {
        code: "placement_unavailable",
        message: "required node unavailable",
        reason: "required_node_unavailable",
        blocked_dimensions: ["cameras", "required_node_missing"],
        required_node_id: "edge-1",
        preferred_node_id: "edge-2",
        preferred_node_honored: false,
        camera_id: "front",
      },
    }),
  );
  assert.equal(unavailable.code, "placement_unavailable");
  assert.equal(unavailable.reason, "required_node_unavailable");
  assert.deepEqual(unavailable.blockedDimensions, [
    "cameras",
    "required_node_missing",
  ]);
  assert.equal(unavailable.requiredNodeId, "edge-1");
  assert.equal(unavailable.preferredNodeId, "edge-2");
  assert.equal(unavailable.preferredNodeHonored, false);
  assert.equal(unavailable.cameraId, "front");
  assert.equal(isScalePlacementUnavailable(unavailable), true);

  const lease = ScaleApiError.from(
    apiError(409, {
      error: {
        code: "lease_conflict",
        message: "stale epoch",
        current_epoch: 3,
        camera_id: "front",
      },
    }),
  );
  assert.equal(lease.currentEpoch, 3);
  assert.equal(lease.cameraId, "front");
  assert.equal(isScaleLeaseConflict(lease), true);
  assert.equal(isScaleLeaseConflict(conflict), false);

  const serviceUnavailable = ScaleApiError.from(
    apiError(503, {
      error: {
        code: "placement_unavailable_service",
        message: "leases unavailable",
      },
    }),
  );
  assert.equal(isScalePlacementServiceUnavailable(serviceUnavailable), true);
  assert.equal(isScaleRetryableError(serviceUnavailable), true);

  const missing = ScaleApiError.from(
    apiError(404, { error: { code: "not_found", message: "missing" } }),
  );
  assert.equal(isScaleNotFound(missing), true);
  assert.equal(isScaleNotFound(conflict), false);
});
