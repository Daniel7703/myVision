import type {
  CapacityAlertThresholds,
  CapacityBudget,
  EdgeNodeConfig,
  EdgeNodeConfigInput,
  EdgeNodeDeploymentConfig,
  NodeCapabilities,
  NodeCapabilitiesInput,
  NodeRegisterInput,
  RetentionTemplate,
  SiteConfigInput,
  SiteRow,
} from "@/api/scale";

export type FormErrors = Record<string, string>;

export type CapacityBudgetFormState = {
  maxCameras: string;
  maxEventRate: string;
  maxEmbeddingRate: string;
  maxStorageBytes: string;
  maxAcceleratorSlots: string;
  reservedRatio: string;
};

export function emptyBudgetForm(): CapacityBudgetFormState {
  return {
    maxCameras: "",
    maxEventRate: "",
    maxEmbeddingRate: "",
    maxStorageBytes: "",
    maxAcceleratorSlots: "",
    reservedRatio: "0.3",
  };
}

export function budgetFormFromBudget(
  budget: CapacityBudget | null | undefined,
): CapacityBudgetFormState {
  const value = (item: number | null | undefined) =>
    item === null || item === undefined ? "" : String(item);
  return {
    maxCameras: value(budget?.max_cameras),
    maxEventRate: value(budget?.max_event_rate),
    maxEmbeddingRate: value(budget?.max_embedding_rate),
    maxStorageBytes: value(budget?.max_storage_bytes),
    maxAcceleratorSlots: value(budget?.max_accelerator_slots),
    reservedRatio: value(budget?.reserved_ratio ?? 0.3),
  };
}

export type SiteSemanticMode = "inherit" | "enabled" | "disabled";

export type SiteFormState = {
  siteId: string;
  name: string;
  semanticMode: SiteSemanticMode;
  retentionEnabled: boolean;
  retentionTemplate: RetentionTemplate;
  retentionDays: string;
  assetOverrides: {
    recordings: string;
    eventClips: string;
    eventMetadata: string;
    thumbnails: string;
    semanticVectors: string;
  };
  budgetEnabled: boolean;
  budget: CapacityBudgetFormState;
  alertsEnabled: boolean;
  alerts: {
    eventRate: string;
    capacityRatio: string;
    embeddingLatencyMs: string;
    retentionWarningDays: string;
  };
};

export function emptySiteForm(siteId = ""): SiteFormState {
  return {
    siteId,
    name: "",
    semanticMode: "inherit",
    retentionEnabled: false,
    retentionTemplate: "30d",
    retentionDays: "",
    assetOverrides: {
      recordings: "",
      eventClips: "",
      eventMetadata: "",
      thumbnails: "",
      semanticVectors: "",
    },
    budgetEnabled: false,
    budget: emptyBudgetForm(),
    alertsEnabled: false,
    alerts: {
      eventRate: "",
      capacityRatio: "",
      embeddingLatencyMs: "",
      retentionWarningDays: "",
    },
  };
}

function isRetentionTemplate(value: string): value is RetentionTemplate {
  return (
    value === "30d" || value === "90d" || value === "180d" || value === "custom"
  );
}

function optionalString(value: number | null | undefined): string {
  return value === null || value === undefined ? "" : String(value);
}

export function siteFormFromSite(site: SiteRow): SiteFormState {
  const retention = site.retention_policy;
  const semanticEnabled = site.semantic_search?.enabled;
  const budget = site.capacity_budget;
  const alerts = site.capacity_alert_thresholds;
  return {
    siteId: site.site_id,
    name: site.name && site.name !== site.site_id ? String(site.name) : "",
    semanticMode:
      semanticEnabled === true
        ? "enabled"
        : semanticEnabled === false
          ? "disabled"
          : "inherit",
    retentionEnabled: retention !== null && retention !== undefined,
    retentionTemplate:
      retention && isRetentionTemplate(retention.template)
        ? retention.template
        : "30d",
    retentionDays: optionalString(retention?.retention_days),
    assetOverrides: {
      recordings: optionalString(retention?.asset_overrides?.recordings),
      eventClips: optionalString(retention?.asset_overrides?.event_clips),
      eventMetadata: optionalString(retention?.asset_overrides?.event_metadata),
      thumbnails: optionalString(retention?.asset_overrides?.thumbnails),
      semanticVectors: optionalString(
        retention?.asset_overrides?.semantic_vectors,
      ),
    },
    budgetEnabled: budget !== null && budget !== undefined,
    budget: budgetFormFromBudget(budget),
    alertsEnabled: alerts !== null && alerts !== undefined,
    alerts: {
      eventRate: optionalString(alerts?.event_rate),
      capacityRatio: optionalString(alerts?.capacity_ratio),
      embeddingLatencyMs: optionalString(alerts?.embedding_latency_ms),
      retentionWarningDays: optionalString(alerts?.retention_warning_days),
    },
  };
}

export function isValidIdentifier(value: string): boolean {
  const trimmed = value.trim();
  return (
    trimmed.length > 0 &&
    trimmed.length <= 128 &&
    trimmed === value &&
    !/\s/.test(trimmed) &&
    trimmed !== "." &&
    trimmed !== ".." &&
    !trimmed.includes("/") &&
    !trimmed.includes("\\")
  );
}

function integerValue(raw: string): number | undefined {
  const trimmed = raw.trim();
  if (!trimmed) {
    return undefined;
  }
  const parsed = Number(trimmed);
  if (!Number.isFinite(parsed) || !Number.isInteger(parsed)) {
    return undefined;
  }
  return parsed;
}

function numberValue(raw: string): number | undefined {
  const trimmed = raw.trim();
  if (!trimmed) {
    return undefined;
  }
  const parsed = Number(trimmed);
  if (!Number.isFinite(parsed)) {
    return undefined;
  }
  return parsed;
}

function validateInteger(
  raw: string,
  minimum: number,
  errors: FormErrors,
  path: string,
) {
  const trimmed = raw.trim();
  if (!trimmed) {
    return;
  }
  const value = integerValue(trimmed);
  if (value === undefined) {
    errors[path] = minimum >= 1 ? "positive_integer" : "invalid_number";
    return;
  }
  if (value < minimum) {
    errors[path] = minimum >= 1 ? "positive_integer" : "non_negative_integer";
  }
}

function validateNumber(
  raw: string,
  options: {
    minimum: number;
    maximumExclusive?: number;
    maximumInclusive?: number;
    minError: string;
    maxError?: string;
  },
  errors: FormErrors,
  path: string,
) {
  const trimmed = raw.trim();
  if (!trimmed) {
    return;
  }
  const value = numberValue(trimmed);
  if (value === undefined) {
    errors[path] = "invalid_number";
    return;
  }
  if (value < options.minimum) {
    errors[path] = options.minError;
    return;
  }
  if (
    options.maximumExclusive !== undefined &&
    value >= options.maximumExclusive
  ) {
    errors[path] = options.maxError ?? "ratio";
    return;
  }
  if (
    options.maximumInclusive !== undefined &&
    value > options.maximumInclusive
  ) {
    errors[path] = options.maxError ?? "ratio_inclusive";
  }
}

function validateBudget(budget: CapacityBudgetFormState, errors: FormErrors) {
  validateInteger(budget.maxCameras, 0, errors, "capacity_budget.max_cameras");
  validateNumber(
    budget.maxEventRate,
    { minimum: 0, minError: "non_negative_number" },
    errors,
    "capacity_budget.max_event_rate",
  );
  validateNumber(
    budget.maxEmbeddingRate,
    { minimum: 0, minError: "non_negative_number" },
    errors,
    "capacity_budget.max_embedding_rate",
  );
  validateInteger(
    budget.maxStorageBytes,
    0,
    errors,
    "capacity_budget.max_storage_bytes",
  );
  validateInteger(
    budget.maxAcceleratorSlots,
    0,
    errors,
    "capacity_budget.max_accelerator_slots",
  );
  validateNumber(
    budget.reservedRatio,
    {
      minimum: 0,
      maximumExclusive: 1,
      minError: "ratio",
      maxError: "ratio",
    },
    errors,
    "capacity_budget.reserved_ratio",
  );
}

export function validateSiteForm(
  form: SiteFormState,
  options: { requireSiteId?: boolean } = {},
): FormErrors {
  const errors: FormErrors = {};
  if (options.requireSiteId !== false && !isValidIdentifier(form.siteId)) {
    errors.site_id = "identifier";
  }
  if (form.retentionEnabled) {
    const retentionPath = "retention_policy.retention_days";
    if (form.retentionTemplate === "custom") {
      if (!form.retentionDays.trim()) {
        errors[retentionPath] = "required";
      } else {
        validateInteger(form.retentionDays, 1, errors, retentionPath);
      }
    } else {
      validateInteger(form.retentionDays, 1, errors, retentionPath);
    }
    validateInteger(
      form.assetOverrides.recordings,
      1,
      errors,
      "retention_policy.asset_overrides.recordings",
    );
    validateInteger(
      form.assetOverrides.eventClips,
      1,
      errors,
      "retention_policy.asset_overrides.event_clips",
    );
    validateInteger(
      form.assetOverrides.eventMetadata,
      1,
      errors,
      "retention_policy.asset_overrides.event_metadata",
    );
    validateInteger(
      form.assetOverrides.thumbnails,
      1,
      errors,
      "retention_policy.asset_overrides.thumbnails",
    );
    validateInteger(
      form.assetOverrides.semanticVectors,
      1,
      errors,
      "retention_policy.asset_overrides.semantic_vectors",
    );
  }
  if (form.budgetEnabled) {
    validateBudget(form.budget, errors);
  }
  if (form.alertsEnabled) {
    validateNumber(
      form.alerts.eventRate,
      { minimum: 0, minError: "non_negative_number" },
      errors,
      "capacity_alert_thresholds.event_rate",
    );
    validateNumber(
      form.alerts.capacityRatio,
      {
        minimum: 0,
        maximumInclusive: 1,
        minError: "ratio_inclusive",
        maxError: "ratio_inclusive",
      },
      errors,
      "capacity_alert_thresholds.capacity_ratio",
    );
    validateNumber(
      form.alerts.embeddingLatencyMs,
      { minimum: 0, minError: "non_negative_number" },
      errors,
      "capacity_alert_thresholds.embedding_latency_ms",
    );
    validateInteger(
      form.alerts.retentionWarningDays,
      1,
      errors,
      "capacity_alert_thresholds.retention_warning_days",
    );
  }
  return errors;
}

function serializeBudget(
  enabled: boolean,
  budget: CapacityBudgetFormState,
): CapacityBudget | null {
  if (!enabled) {
    return null;
  }
  return {
    max_cameras: integerValue(budget.maxCameras) ?? null,
    max_event_rate: numberValue(budget.maxEventRate) ?? null,
    max_embedding_rate: numberValue(budget.maxEmbeddingRate) ?? null,
    max_storage_bytes: integerValue(budget.maxStorageBytes) ?? null,
    max_accelerator_slots: integerValue(budget.maxAcceleratorSlots) ?? null,
    reserved_ratio: numberValue(budget.reservedRatio) ?? 0.3,
  };
}

export function buildSitePayload(form: SiteFormState): SiteConfigInput {
  return {
    name: form.name.trim() || null,
    semantic_search: {
      enabled:
        form.semanticMode === "enabled"
          ? true
          : form.semanticMode === "disabled"
            ? false
            : null,
    },
    retention_policy: form.retentionEnabled
      ? {
          template: form.retentionTemplate,
          retention_days: integerValue(form.retentionDays) ?? null,
          asset_overrides: {
            recordings: integerValue(form.assetOverrides.recordings) ?? null,
            event_clips: integerValue(form.assetOverrides.eventClips) ?? null,
            event_metadata:
              integerValue(form.assetOverrides.eventMetadata) ?? null,
            thumbnails: integerValue(form.assetOverrides.thumbnails) ?? null,
            semantic_vectors:
              integerValue(form.assetOverrides.semanticVectors) ?? null,
          },
        }
      : null,
    capacity_budget: serializeBudget(form.budgetEnabled, form.budget),
    capacity_alert_thresholds: form.alertsEnabled
      ? ({
          event_rate: numberValue(form.alerts.eventRate) ?? null,
          capacity_ratio: numberValue(form.alerts.capacityRatio) ?? null,
          embedding_latency_ms:
            numberValue(form.alerts.embeddingLatencyMs) ?? null,
          retention_warning_days:
            integerValue(form.alerts.retentionWarningDays) ?? null,
        } satisfies CapacityAlertThresholds)
      : null,
  };
}

export type EdgeNodeDeploymentFormState = {
  host: string;
  sshPort: string;
  username: string;
  identityFile: string;
  password: string;
  remoteDir: string;
  image: string;
  controlPlaneUrl: string;
  mediaPort: string;
  publicBaseUrl: string;
};

export const LEGACY_EDGE_DEPLOYMENT_IMAGE =
  "ghcr.io/blakeblackshear/frigate:stable";
export const DEFAULT_EDGE_DEPLOYMENT_IMAGE =
  "ghcr.io/daniel7703/myvision:stable";

export function normalizeEdgeDeploymentImage(
  value: string | null | undefined,
): string {
  const image = (value ?? "").trim();
  if (!image || image === LEGACY_EDGE_DEPLOYMENT_IMAGE) {
    return DEFAULT_EDGE_DEPLOYMENT_IMAGE;
  }
  return image;
}

export function emptyEdgeNodeDeploymentForm(): EdgeNodeDeploymentFormState {
  return {
    host: "",
    sshPort: "22",
    username: "root",
    identityFile: "",
    password: "",
    remoteDir: "",
    image: DEFAULT_EDGE_DEPLOYMENT_IMAGE,
    controlPlaneUrl: "",
    mediaPort: "5002",
    publicBaseUrl: "",
  };
}

export function edgeNodeDeploymentFormFromConfig(
  deployment: EdgeNodeDeploymentConfig | null | undefined,
): EdgeNodeDeploymentFormState {
  if (!deployment) {
    return emptyEdgeNodeDeploymentForm();
  }
  return {
    host: deployment.host ?? "",
    sshPort:
      deployment.ssh_port === null || deployment.ssh_port === undefined
        ? "22"
        : String(deployment.ssh_port),
    username: deployment.username ?? "root",
    identityFile: deployment.identity_file ?? "",
    password: deployment.password ?? "",
    remoteDir: deployment.remote_dir ?? "",
    image: normalizeEdgeDeploymentImage(deployment.image),
    controlPlaneUrl: deployment.control_plane_url ?? "",
    mediaPort:
      deployment.media_port === null || deployment.media_port === undefined
        ? "5002"
        : String(deployment.media_port),
    publicBaseUrl: deployment.public_base_url ?? "",
  };
}

export type EdgeNodeFormState = {
  nodeId: string;
  site: string;
  capabilities: string[];
  budgetEnabled: boolean;
  budget: CapacityBudgetFormState;
  deploymentEnabled: boolean;
  deployment: EdgeNodeDeploymentFormState;
};

export function emptyEdgeNodeForm(nodeId = ""): EdgeNodeFormState {
  return {
    nodeId,
    site: "",
    capabilities: [],
    budgetEnabled: false,
    budget: emptyBudgetForm(),
    deploymentEnabled: false,
    deployment: emptyEdgeNodeDeploymentForm(),
  };
}

export function edgeNodeFormFromConfig(
  config: EdgeNodeConfig,
): EdgeNodeFormState {
  return {
    nodeId: config.node_id,
    site: config.site ?? "",
    capabilities: normalizeTags(config.capabilities ?? []),
    budgetEnabled:
      config.capacity_budget !== null && config.capacity_budget !== undefined,
    budget: budgetFormFromBudget(config.capacity_budget),
    deploymentEnabled:
      config.deployment !== null && config.deployment !== undefined,
    deployment: edgeNodeDeploymentFormFromConfig(config.deployment),
  };
}

export function normalizeTags(values: string[]): string[] {
  const seen = new Set<string>();
  const tags: string[] = [];
  for (const value of values) {
    const trimmed = value.trim();
    if (!trimmed || seen.has(trimmed)) {
      continue;
    }
    seen.add(trimmed);
    tags.push(trimmed);
  }
  return tags;
}

export function addTags(values: string[], raw: string): string[] {
  const additions = raw
    .split(/[,\n]+/)
    .map((item) => item.trim())
    .filter(Boolean);
  return normalizeTags([...values, ...additions]);
}

export function removeTag(values: string[], tag: string): string[] {
  return values.filter((value) => value !== tag);
}

function validateTags(tags: string[], errors: FormErrors, path: string) {
  for (const tag of tags) {
    const trimmed = tag.trim();
    if (!trimmed || trimmed.length > 128) {
      errors[path] = "invalid_capabilities";
      return;
    }
  }
}

function validatePort(raw: string, errors: FormErrors, path: string) {
  const trimmed = raw.trim();
  if (!trimmed) {
    return;
  }
  const value = integerValue(trimmed);
  if (value === undefined || value < 1 || value > 65535) {
    errors[path] = "port";
  }
}

function isValidDeploymentHost(value: string): boolean {
  return (
    value.length > 0 &&
    !/\s/.test(value) &&
    !value.startsWith("-") &&
    /^[A-Za-z0-9._:-]+$/.test(value)
  );
}

function isValidDeploymentUsername(value: string): boolean {
  return (
    value.length > 0 &&
    !value.startsWith("-") &&
    /^[A-Za-z0-9._-]+$/.test(value)
  );
}

function isValidDeploymentRemoteDir(value: string): boolean {
  return (
    value.startsWith("/") &&
    !value.split("/").includes("..") &&
    /^[A-Za-z0-9._/-]+$/.test(value)
  );
}

function isValidDeploymentImage(value: string): boolean {
  return value.length > 0 && /^[A-Za-z0-9._/:@-]+$/.test(value);
}

function isValidDeploymentControlPlaneUrl(value: string): boolean {
  if (!/^(ws|wss|http|https):\/\//.test(value)) {
    return false;
  }
  return value.split("://")[1].length > 0;
}

function isValidDeploymentPublicBaseUrl(value: string): boolean {
  if (!/^https?:\/\//.test(value)) {
    return false;
  }
  if (value.includes("?") || value.includes("#")) {
    return false;
  }
  return value.split("://")[1].length > 0;
}

function validateDeployment(
  deployment: EdgeNodeDeploymentFormState,
  errors: FormErrors,
) {
  const host = deployment.host.trim();
  if (!host) {
    errors["deployment.host"] = "required";
  } else if (!isValidDeploymentHost(host)) {
    errors["deployment.host"] = "deployment_host";
  }

  validatePort(deployment.sshPort, errors, "deployment.ssh_port");

  const username = deployment.username.trim() || "root";
  if (!isValidDeploymentUsername(username)) {
    errors["deployment.username"] = "deployment_username";
  }

  const identityFile = deployment.identityFile.trim();
  if (/[\r\n\0]/.test(identityFile)) {
    errors["deployment.identity_file"] = "deployment_identity_file";
  }

  if (/[\r\n\0]/.test(deployment.password)) {
    errors["deployment.password"] = "deployment_password";
  }

  const remoteDir = deployment.remoteDir.trim();
  if (remoteDir && !isValidDeploymentRemoteDir(remoteDir)) {
    errors["deployment.remote_dir"] = "deployment_remote_dir";
  }

  const image = deployment.image.trim() || DEFAULT_EDGE_DEPLOYMENT_IMAGE;
  if (!isValidDeploymentImage(image)) {
    errors["deployment.image"] = "deployment_image";
  }

  const controlPlaneUrl = deployment.controlPlaneUrl.trim();
  if (controlPlaneUrl && !isValidDeploymentControlPlaneUrl(controlPlaneUrl)) {
    errors["deployment.control_plane_url"] = "deployment_control_plane_url";
  }

  validatePort(deployment.mediaPort, errors, "deployment.media_port");

  const publicBaseUrl = deployment.publicBaseUrl.trim();
  if (publicBaseUrl && !isValidDeploymentPublicBaseUrl(publicBaseUrl)) {
    errors["deployment.public_base_url"] = "deployment_public_base_url";
  }
}

export function validateEdgeNodeForm(
  form: EdgeNodeFormState,
  options: { siteIds?: string[]; requireNodeId?: boolean } = {},
): FormErrors {
  const errors: FormErrors = {};
  if (options.requireNodeId !== false && !isValidIdentifier(form.nodeId)) {
    errors.node_id = "identifier";
  }
  const site = form.site.trim();
  if (site && options.siteIds && !options.siteIds.includes(site)) {
    errors.site = "unknown_site";
  }
  validateTags(form.capabilities, errors, "capabilities");
  if (form.budgetEnabled) {
    validateBudget(form.budget, errors);
  }
  if (form.deploymentEnabled) {
    validateDeployment(form.deployment, errors);
  }
  return errors;
}

export function buildEdgeNodeDeploymentPayload(
  form: EdgeNodeDeploymentFormState,
): EdgeNodeDeploymentConfig {
  return {
    host: form.host.trim(),
    ssh_port: integerValue(form.sshPort) ?? 22,
    username: form.username.trim() || "root",
    identity_file: form.identityFile.trim() || null,
    password: form.password || null,
    remote_dir: form.remoteDir.trim() || null,
    image: normalizeEdgeDeploymentImage(form.image),
    control_plane_url: form.controlPlaneUrl.trim() || null,
    media_port: integerValue(form.mediaPort) ?? 5002,
    public_base_url: form.publicBaseUrl.trim() || null,
  };
}

export function buildEdgeNodePayload(
  form: EdgeNodeFormState,
): EdgeNodeConfigInput {
  return {
    site: form.site.trim() || null,
    capabilities: normalizeTags(form.capabilities),
    capacity_budget: serializeBudget(form.budgetEnabled, form.budget),
    deployment: form.deploymentEnabled
      ? buildEdgeNodeDeploymentPayload(form.deployment)
      : null,
  };
}

export type NodeRegistrationFormState = {
  nodeId: string;
  siteId: string;
  version: string;
  gpu: boolean;
  npu: boolean;
  embeddingModels: string[];
  streamCapacity: string;
  cpuCores: string;
  memoryBytes: string;
  diskBytes: string;
  networkMbps: string;
  features: string[];
};

export function emptyNodeRegistrationForm(): NodeRegistrationFormState {
  return {
    nodeId: "",
    siteId: "",
    version: "0.0.0",
    gpu: false,
    npu: false,
    embeddingModels: [],
    streamCapacity: "",
    cpuCores: "",
    memoryBytes: "",
    diskBytes: "",
    networkMbps: "",
    features: [],
  };
}

export function validateNodeRegistrationForm(
  form: NodeRegistrationFormState,
): FormErrors {
  const errors: FormErrors = {};
  if (!isValidIdentifier(form.nodeId)) {
    errors.node_id = "identifier";
  }
  if (form.siteId.trim() && !isValidIdentifier(form.siteId)) {
    errors.site_id = "identifier";
  }
  const version = form.version.trim();
  if (version && version.length > 64) {
    errors.version = "version_too_long";
  }
  validateTags(form.embeddingModels, errors, "capabilities.embedding_models");
  validateTags(form.features, errors, "capabilities.features");
  validateInteger(
    form.streamCapacity,
    0,
    errors,
    "capabilities.stream_capacity",
  );
  validateNumber(
    form.cpuCores,
    { minimum: 0, minError: "non_negative_number" },
    errors,
    "capabilities.cpu_cores",
  );
  validateInteger(form.memoryBytes, 0, errors, "capabilities.memory_bytes");
  validateInteger(form.diskBytes, 0, errors, "capabilities.disk_bytes");
  validateNumber(
    form.networkMbps,
    { minimum: 0, minError: "non_negative_number" },
    errors,
    "capabilities.network_mbps",
  );
  return errors;
}

export function buildNodeRegistrationPayload(
  form: NodeRegistrationFormState,
): NodeRegisterInput {
  return {
    node_id: form.nodeId.trim(),
    site_id: form.siteId.trim() || null,
    version: form.version.trim() || "0.0.0",
    capabilities: {
      gpu: form.gpu,
      npu: form.npu,
      embedding_models: normalizeTags(form.embeddingModels),
      stream_capacity: integerValue(form.streamCapacity) ?? 0,
      cpu_cores: numberValue(form.cpuCores) ?? 0,
      memory_bytes: integerValue(form.memoryBytes) ?? 0,
      disk_bytes: integerValue(form.diskBytes) ?? 0,
      network_mbps: numberValue(form.networkMbps) ?? 0,
      features: normalizeTags(form.features),
    },
  };
}

export type NodeCapabilitiesFormState = {
  gpu: boolean;
  npu: boolean;
  embeddingModels: string[];
  streamCapacity: string;
  cpuCores: string;
  memoryBytes: string;
  diskBytes: string;
  networkMbps: string;
  features: string[];
};

export function emptyNodeCapabilitiesForm(): NodeCapabilitiesFormState {
  return {
    gpu: false,
    npu: false,
    embeddingModels: [],
    streamCapacity: "",
    cpuCores: "",
    memoryBytes: "",
    diskBytes: "",
    networkMbps: "",
    features: [],
  };
}

export function nodeCapabilitiesFormFromCapabilities(
  capabilities: NodeCapabilities | undefined,
): NodeCapabilitiesFormState {
  const value = capabilities ?? {};
  return {
    gpu: Boolean(value.gpu),
    npu: Boolean(value.npu),
    embeddingModels: normalizeTags(value.embedding_models ?? []),
    streamCapacity:
      value.stream_capacity !== undefined && value.stream_capacity !== null
        ? String(value.stream_capacity)
        : "",
    cpuCores:
      value.cpu_cores !== undefined && value.cpu_cores !== null
        ? String(value.cpu_cores)
        : "",
    memoryBytes:
      value.memory_bytes !== undefined && value.memory_bytes !== null
        ? String(value.memory_bytes)
        : "",
    diskBytes:
      value.disk_bytes !== undefined && value.disk_bytes !== null
        ? String(value.disk_bytes)
        : "",
    networkMbps:
      value.network_mbps !== undefined && value.network_mbps !== null
        ? String(value.network_mbps)
        : "",
    features: normalizeTags(value.features ?? []),
  };
}

export function validateNodeCapabilitiesForm(
  form: NodeCapabilitiesFormState,
): FormErrors {
  const errors: FormErrors = {};
  validateTags(form.embeddingModels, errors, "capabilities.embedding_models");
  validateTags(form.features, errors, "capabilities.features");
  validateInteger(
    form.streamCapacity,
    0,
    errors,
    "capabilities.stream_capacity",
  );
  validateNumber(
    form.cpuCores,
    { minimum: 0, minError: "non_negative_number" },
    errors,
    "capabilities.cpu_cores",
  );
  validateInteger(form.memoryBytes, 0, errors, "capabilities.memory_bytes");
  validateInteger(form.diskBytes, 0, errors, "capabilities.disk_bytes");
  validateNumber(
    form.networkMbps,
    { minimum: 0, minError: "non_negative_number" },
    errors,
    "capabilities.network_mbps",
  );
  return errors;
}

export function buildNodeCapabilitiesPayload(
  form: NodeCapabilitiesFormState,
): NodeCapabilitiesInput {
  return {
    gpu: form.gpu,
    npu: form.npu,
    embedding_models: normalizeTags(form.embeddingModels),
    stream_capacity: integerValue(form.streamCapacity) ?? 0,
    cpu_cores: numberValue(form.cpuCores) ?? 0,
    memory_bytes: integerValue(form.memoryBytes) ?? 0,
    disk_bytes: integerValue(form.diskBytes) ?? 0,
    network_mbps: numberValue(form.networkMbps) ?? 0,
    features: normalizeTags(form.features),
  };
}
