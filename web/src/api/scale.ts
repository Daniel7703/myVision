import axios, { type AxiosResponse } from "axios";

export type RetentionTemplate = "30d" | "90d" | "180d" | "custom";

export type SiteSemanticSearchConfig = {
  enabled: boolean | null;
};

export type SiteAssetOverrides = {
  recordings?: number | null;
  event_clips?: number | null;
  event_metadata?: number | null;
  thumbnails?: number | null;
  semantic_vectors?: number | null;
};

export type SiteRetentionPolicy = {
  template: RetentionTemplate | string;
  retention_days?: number | null;
  asset_overrides?: SiteAssetOverrides | null;
};

export type CapacityBudget = {
  max_cameras?: number | null;
  max_event_rate?: number | null;
  max_embedding_rate?: number | null;
  max_storage_bytes?: number | null;
  max_accelerator_slots?: number | null;
  reserved_ratio?: number | null;
};

export type CapacityAlertThresholds = {
  event_rate?: number | null;
  capacity_ratio?: number | null;
  embedding_latency_ms?: number | null;
  retention_warning_days?: number | null;
};

export type SiteNodeSummary = {
  node_id: string;
  site_id?: string | null;
  capabilities?: string[];
  capacity_budget?: CapacityBudget | null;
  registered?: boolean;
  healthy?: boolean;
  cordoned?: boolean;
  draining?: boolean;
  status?: string;
};

export type SiteCameraSummary = {
  camera_id: string;
  name?: string | null;
};

export type SiteRow = {
  site_id: string;
  name?: string | null;
  configured?: boolean;
  semantic_search?: SiteSemanticSearchConfig | null;
  retention_policy?: SiteRetentionPolicy | null;
  capacity_budget?: CapacityBudget | null;
  capacity_alert_thresholds?: CapacityAlertThresholds | null;
  nodes?: SiteNodeSummary[];
  node_ids: string[];
  cameras?: SiteCameraSummary[];
  camera_ids: string[];
  camera_count: number;
  node_count: number;
};

export type SitesResponse = {
  sites: SiteRow[];
  count: number;
  total: number;
  config_version?: number;
  etag?: string;
};

export type SiteDetailResponse = SiteRow & {
  config_version?: number;
  etag?: string;
};

export type SiteConfigInput = {
  name: string | null;
  semantic_search: SiteSemanticSearchConfig;
  retention_policy: SiteRetentionPolicy | null;
  capacity_budget: CapacityBudget | null;
  capacity_alert_thresholds: CapacityAlertThresholds | null;
};

export type EdgeNodeDeploymentConfig = {
  host: string;
  ssh_port?: number;
  username?: string;
  identity_file?: string | null;
  password?: string | null;
  remote_dir?: string | null;
  image?: string;
  control_plane_url?: string | null;
  media_port?: number;
  public_base_url?: string | null;
};

export type EdgeNodeConfig = {
  node_id: string;
  site: string | null;
  capabilities: string[];
  capacity_budget: CapacityBudget | null;
  deployment?: EdgeNodeDeploymentConfig | null;
  configured?: boolean;
};

export type EdgeNodesResponse = {
  edge_nodes: EdgeNodeConfig[];
  count: number;
  total: number;
  config_version?: number;
  etag?: string;
};

export type EdgeNodeConfigDetailResponse = EdgeNodeConfig & {
  config_version?: number;
  etag?: string;
};

export type EdgeNodeConfigInput = {
  site: string | null;
  capabilities: string[];
  capacity_budget: CapacityBudget | null;
  deployment: EdgeNodeDeploymentConfig | null;
};

export type DeploymentMode = "all-in-one" | "control-plane";

export type DeploymentRuntimeMode = DeploymentMode | "edge-agent";

export type DeploymentModeResponse = {
  success?: boolean;
  configured_mode: DeploymentRuntimeMode;
  running_mode: DeploymentRuntimeMode | string;
  effective_mode: DeploymentRuntimeMode | string;
  override_source: "cli" | "environment" | null;
  override_mode: DeploymentRuntimeMode | string | null;
  available_modes: DeploymentMode[];
  edge_channel_enabled: boolean;
  restart_required: boolean;
  config_version?: number;
  etag?: string;
};

export type DeploymentModeMutationResponse = DeploymentModeResponse & {
  success: boolean;
  message?: string;
  mode: DeploymentMode;
  config_version?: number;
  etag?: string;
  restart_required: boolean;
};

export type EdgeDeploymentState =
  "not_deployed" | "deploying" | "deployed" | "failed";

export type EdgeDeploymentStatus = {
  node_id: string;
  state: EdgeDeploymentState;
  host: string | null;
  remote_dir: string | null;
  media_port: number | null;
  public_base_url: string | null;
  control_plane_url: string | null;
  image: string | null;
  message: string | null;
  error: string | null;
  started_at: string | null;
  updated_at: string | null;
  deployed_at: string | null;
};

export type EdgeDeploymentsResponse = {
  edge_deployments: EdgeDeploymentStatus[];
  count: number;
  total: number;
  running_mode?: DeploymentRuntimeMode | string | null;
  edge_channel_enabled?: boolean;
  config_version?: number;
};

export type EdgeDeploymentResponse = {
  success: boolean;
  deployment: EdgeDeploymentStatus;
};

export type ScaleConfigMutationResponse = {
  success: boolean;
  message?: string;
  config_version?: number;
  etag?: string;
  restart_required?: boolean;
  site_id?: string;
  node_id?: string;
  configured?: boolean;
  deleted?: boolean;
};

export type NodeCapabilities = {
  gpu?: boolean;
  npu?: boolean;
  embedding_models?: string[];
  stream_capacity?: number;
  cpu_cores?: number;
  memory_bytes?: number;
  disk_bytes?: number;
  network_mbps?: number;
  features?: string[];
};

export type NodeCapabilitiesInput = {
  gpu: boolean;
  npu: boolean;
  embedding_models: string[];
  stream_capacity: number;
  cpu_cores: number;
  memory_bytes: number;
  disk_bytes: number;
  network_mbps: number;
  features: string[];
};

export type NodeStatus = {
  node_id: string;
  site_id?: string | null;
  version?: string;
  capabilities?: NodeCapabilities;
  healthy?: boolean;
  reported_healthy?: boolean;
  heartbeat_timed_out?: boolean;
  heartbeat_age_seconds?: number;
  registered_at?: number;
  last_heartbeat_at?: number;
  updated_at?: number;
  cordoned?: boolean;
  draining?: boolean;
  state?: string;
  degraded?: boolean;
  degraded_reasons?: string[];
  disk_free_bytes?: number;
  storage_headroom_bytes?: number;
};

export type NodesResponse = {
  nodes: NodeStatus[];
  count: number;
  total: number;
  next_cursor?: string | null;
};

export type NodeRegisterInput = {
  node_id: string;
  site_id: string | null;
  version: string;
  capabilities: NodeCapabilitiesInput;
};

export type DrainStatus = {
  node_id: string;
  draining: boolean;
  completed: boolean;
  unmigrated_cameras: string[];
  remaining_cameras: string[];
  migrated_cameras: string[];
  in_progress_segments: string[];
  failure_reasons: Record<string, string>;
  last_attempt_at?: number | null;
  completed_at?: number | null;
};

export type DesiredStateCondition = {
  type?: string;
  status?: string;
  reason?: string;
};

export type DesiredStateStatus = {
  node_id: string;
  desired_version?: number | null;
  applied_version?: number | null;
  config_version?: number | null;
  etag?: string | null;
  convergence_state?: string;
  state?: string;
  converged?: boolean;
  pending_changes?: string[];
  error?: string | null;
  conditions?: DesiredStateCondition[];
  generated_at?: number | null;
  updated_at?: number | null;
  last_reported_at?: number | null;
};

export type DesiredStatePayload = Record<string, unknown>;

export type DesiredStateFetchResult = {
  notModified: boolean;
  payload: DesiredStatePayload | null;
  etag: string | null;
  configVersion: string | null;
  desiredVersion: string | null;
};

export type ScaleFieldError = {
  path: string;
  message: string;
};

export type ScaleReferenceConflict = {
  cameras?: string[];
  edge_nodes?: string[];
};

type ScaleApiErrorInit = {
  status?: number;
  code: string;
  message: string;
  fieldPath?: string;
  fieldErrors?: ScaleFieldError[];
  references?: ScaleReferenceConflict;
  currentVersion?: number;
  currentEtag?: string;
  draining?: boolean;
  activeCameras?: string[];
  reason?: string;
  blockedDimensions?: string[];
  currentEpoch?: number;
  requiredNodeId?: string;
  preferredNodeId?: string;
  preferredNodeHonored?: boolean;
  cameraId?: string;
  nodeId?: string;
};

export class ScaleApiError extends Error {
  status?: number;
  code: string;
  fieldPath?: string;
  fieldErrors: ScaleFieldError[];
  references?: ScaleReferenceConflict;
  currentVersion?: number;
  currentEtag?: string;
  draining?: boolean;
  activeCameras: string[];
  reason?: string;
  blockedDimensions: string[];
  currentEpoch?: number;
  requiredNodeId?: string;
  preferredNodeId?: string;
  preferredNodeHonored?: boolean;
  cameraId?: string;
  nodeId?: string;

  constructor(init: ScaleApiErrorInit) {
    super(init.message);
    this.name = "ScaleApiError";
    this.status = init.status;
    this.code = init.code;
    this.fieldPath = init.fieldPath;
    this.fieldErrors = init.fieldErrors ?? [];
    this.references = init.references;
    this.currentVersion = init.currentVersion;
    this.currentEtag = init.currentEtag;
    this.draining = init.draining;
    this.activeCameras = init.activeCameras ?? [];
    this.reason = init.reason;
    this.blockedDimensions = init.blockedDimensions ?? [];
    this.currentEpoch = init.currentEpoch;
    this.requiredNodeId = init.requiredNodeId;
    this.preferredNodeId = init.preferredNodeId;
    this.preferredNodeHonored = init.preferredNodeHonored;
    this.cameraId = init.cameraId;
    this.nodeId = init.nodeId;
  }

  static from(error: unknown): ScaleApiError {
    if (error instanceof ScaleApiError) {
      return error;
    }
    if (!axios.isAxiosError(error)) {
      return new ScaleApiError({
        code: "network_error",
        message: error instanceof Error ? error.message : "Request failed",
      });
    }
    const status = error.response?.status;
    if (!error.response) {
      return new ScaleApiError({
        code: "network_error",
        message: error.message || "Network request failed",
      });
    }
    return parseErrorResponse(status, error.response.data);
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function stringValue(value: unknown): string | undefined {
  return typeof value === "string" ? value : undefined;
}

function numberValue(value: unknown): number | undefined {
  return typeof value === "number" && Number.isFinite(value)
    ? value
    : undefined;
}

function parseFieldErrors(value: unknown): ScaleFieldError[] {
  if (!Array.isArray(value)) {
    return [];
  }
  const result: ScaleFieldError[] = [];
  for (const item of value) {
    if (!isRecord(item)) {
      continue;
    }
    const path = stringValue(item.path) ?? stringValue(item.loc);
    const message = stringValue(item.message) ?? stringValue(item.msg);
    if (path && message) {
      result.push({ path, message });
    }
  }
  return result;
}

function parseReferences(value: unknown): ScaleReferenceConflict | undefined {
  if (!isRecord(value)) {
    return undefined;
  }
  const cameras = Array.isArray(value.cameras)
    ? value.cameras.filter((item): item is string => typeof item === "string")
    : undefined;
  const edgeNodes = Array.isArray(value.edge_nodes)
    ? value.edge_nodes.filter(
        (item): item is string => typeof item === "string",
      )
    : undefined;
  if (!cameras && !edgeNodes) {
    return undefined;
  }
  return { cameras, edge_nodes: edgeNodes };
}

function parseStringList(value: unknown): string[] {
  if (!Array.isArray(value)) {
    return [];
  }
  return value.filter((item): item is string => typeof item === "string");
}

function parseErrorResponse(
  status: number | undefined,
  data: unknown,
): ScaleApiError {
  if (isRecord(data)) {
    const structured = data.error;
    if (isRecord(structured)) {
      const code = stringValue(structured.code) ?? "request_failed";
      const message =
        stringValue(structured.message) ??
        stringValue(data.message) ??
        "Request failed";
      return new ScaleApiError({
        status,
        code,
        message,
        fieldPath: stringValue(structured.field_path),
        fieldErrors: parseFieldErrors(structured.field_errors),
        references: parseReferences(structured.references),
        currentVersion: numberValue(structured.current_version),
        currentEtag: stringValue(structured.current_etag),
        draining:
          typeof structured.draining === "boolean"
            ? structured.draining
            : undefined,
        activeCameras: parseStringList(structured.active_cameras),
        reason: stringValue(structured.reason),
        blockedDimensions: parseStringList(structured.blocked_dimensions),
        currentEpoch: numberValue(structured.current_epoch),
        requiredNodeId: stringValue(structured.required_node_id),
        preferredNodeId: stringValue(structured.preferred_node_id),
        preferredNodeHonored:
          typeof structured.preferred_node_honored === "boolean"
            ? structured.preferred_node_honored
            : undefined,
        cameraId: stringValue(structured.camera_id),
        nodeId: stringValue(structured.node_id),
      });
    }
    const detail = data.detail;
    if (typeof detail === "string") {
      return new ScaleApiError({
        status,
        code: status === 403 ? "permission_denied" : "request_failed",
        message: detail,
      });
    }
    if (Array.isArray(detail)) {
      const fieldErrors: ScaleFieldError[] = [];
      for (const item of detail) {
        if (!isRecord(item)) {
          continue;
        }
        const loc = Array.isArray(item.loc)
          ? item.loc
              .filter(
                (part): part is string | number =>
                  typeof part === "string" || typeof part === "number",
              )
              .filter((part) => part !== "body")
              .map(String)
              .join(".")
          : "";
        const msg = stringValue(item.msg);
        if (msg) {
          fieldErrors.push({ path: loc || "request", message: msg });
        }
      }
      const first = fieldErrors[0];
      return new ScaleApiError({
        status,
        code: "validation_error",
        message: first
          ? `Invalid configuration at ${first.path}: ${first.message}`
          : "Invalid request",
        fieldPath: first?.path,
        fieldErrors,
      });
    }
  }
  return new ScaleApiError({
    status,
    code: status === 403 ? "permission_denied" : "request_failed",
    message: typeof data === "string" && data ? data : "Request failed",
  });
}

export function isScaleAuthError(error: unknown): boolean {
  const scaleError = ScaleApiError.from(error);
  return scaleError.status === 401 || scaleError.status === 403;
}

export function isScaleRetryableError(error: unknown): boolean {
  const scaleError = ScaleApiError.from(error);
  return (
    scaleError.status === 503 ||
    scaleError.status === 502 ||
    scaleError.status === 504 ||
    scaleError.status === 429 ||
    scaleError.code === "network_error"
  );
}

export function isScaleVersionConflict(error: unknown): boolean {
  const scaleError = ScaleApiError.from(error);
  return scaleError.status === 409 && scaleError.code === "version_conflict";
}

export function isScaleReferenceConflict(error: unknown): boolean {
  const scaleError = ScaleApiError.from(error);
  return scaleError.status === 409 && scaleError.code === "reference_conflict";
}

export function isScaleNodeInUse(error: unknown): boolean {
  const scaleError = ScaleApiError.from(error);
  return scaleError.status === 409 && scaleError.code === "node_in_use";
}

export function isScaleNotFound(error: unknown): boolean {
  const scaleError = ScaleApiError.from(error);
  return scaleError.status === 404 || scaleError.code === "not_found";
}

export function isScalePlacementConflict(error: unknown): boolean {
  const scaleError = ScaleApiError.from(error);
  return scaleError.status === 409 && scaleError.code === "placement_conflict";
}

export function isScalePlacementUnavailable(error: unknown): boolean {
  const scaleError = ScaleApiError.from(error);
  return (
    (scaleError.status === 409 || scaleError.status === 503) &&
    scaleError.code === "placement_unavailable"
  );
}

export function isScaleLeaseConflict(error: unknown): boolean {
  const scaleError = ScaleApiError.from(error);
  return scaleError.status === 409 && scaleError.code === "lease_conflict";
}

export function isScalePlacementServiceUnavailable(error: unknown): boolean {
  const scaleError = ScaleApiError.from(error);
  return (
    scaleError.status === 503 &&
    scaleError.code === "placement_unavailable_service"
  );
}

async function request<T>(fn: () => Promise<AxiosResponse<T>>): Promise<T> {
  try {
    const response = await fn();
    return response.data;
  } catch (error) {
    throw ScaleApiError.from(error);
  }
}

function responseHeader(headers: unknown, name: string): string | null {
  if (!isRecord(headers)) {
    return null;
  }
  const lower = name.toLowerCase();
  const value = headers[lower] ?? headers[name];
  if (value === undefined || value === null) {
    return null;
  }
  return typeof value === "string" ? value : String(value);
}

export async function fetchSites(): Promise<SitesResponse> {
  return request(() => axios.get<SitesResponse>("sites"));
}

export async function fetchSite(siteId: string): Promise<SiteDetailResponse> {
  return request(() =>
    axios.get<SiteDetailResponse>(`sites/${encodeURIComponent(siteId)}`),
  );
}

export async function saveSiteConfig(
  siteId: string,
  payload: SiteConfigInput,
  etag?: string | null,
): Promise<ScaleConfigMutationResponse> {
  return request(() =>
    axios.put<ScaleConfigMutationResponse>(
      `sites/${encodeURIComponent(siteId)}`,
      payload,
      etag ? { headers: { "If-Match": etag } } : undefined,
    ),
  );
}

export async function deleteSiteConfig(
  siteId: string,
  etag?: string | null,
): Promise<ScaleConfigMutationResponse> {
  return request(() =>
    axios.delete<ScaleConfigMutationResponse>(
      `sites/${encodeURIComponent(siteId)}`,
      etag ? { headers: { "If-Match": etag } } : undefined,
    ),
  );
}

export async function fetchEdgeNodes(): Promise<EdgeNodesResponse> {
  return request(() => axios.get<EdgeNodesResponse>("edge-nodes"));
}

export async function fetchEdgeNodeConfig(
  nodeId: string,
): Promise<EdgeNodeConfigDetailResponse> {
  return request(() =>
    axios.get<EdgeNodeConfigDetailResponse>(
      `edge-nodes/${encodeURIComponent(nodeId)}`,
    ),
  );
}

export async function saveEdgeNodeConfig(
  nodeId: string,
  payload: EdgeNodeConfigInput,
  etag?: string | null,
): Promise<ScaleConfigMutationResponse> {
  return request(() =>
    axios.put<ScaleConfigMutationResponse>(
      `edge-nodes/${encodeURIComponent(nodeId)}`,
      payload,
      etag ? { headers: { "If-Match": etag } } : undefined,
    ),
  );
}

export async function deleteEdgeNodeConfig(
  nodeId: string,
  etag?: string | null,
): Promise<ScaleConfigMutationResponse> {
  return request(() =>
    axios.delete<ScaleConfigMutationResponse>(
      `edge-nodes/${encodeURIComponent(nodeId)}`,
      etag ? { headers: { "If-Match": etag } } : undefined,
    ),
  );
}

export async function fetchDeploymentMode(): Promise<DeploymentModeResponse> {
  return request(() => axios.get<DeploymentModeResponse>("deployment/mode"));
}

export async function saveDeploymentMode(
  mode: DeploymentMode,
  etag?: string | null,
): Promise<DeploymentModeMutationResponse> {
  return request(() =>
    axios.put<DeploymentModeMutationResponse>(
      "deployment/mode",
      { mode },
      etag ? { headers: { "If-Match": etag } } : undefined,
    ),
  );
}

export async function fetchEdgeDeployments(): Promise<EdgeDeploymentsResponse> {
  return request(() => axios.get<EdgeDeploymentsResponse>("edge-deployments"));
}

export async function deployEdgeNode(
  nodeId: string,
): Promise<EdgeDeploymentResponse> {
  return request(() =>
    axios.post<EdgeDeploymentResponse>(
      `edge-nodes/${encodeURIComponent(nodeId)}/deploy`,
    ),
  );
}

export const NODE_LIST_FIELDS =
  "node_id,site_id,healthy,state,degraded,cordoned,draining,last_heartbeat_at,version,capabilities";

export async function fetchNodes(site?: string): Promise<NodesResponse> {
  return request(() =>
    axios.get<NodesResponse>("nodes", {
      params: {
        fields: NODE_LIST_FIELDS,
        ...(site ? { site } : {}),
      },
    }),
  );
}

export async function registerNode(
  payload: NodeRegisterInput,
): Promise<NodeStatus> {
  return request(() => axios.post<NodeStatus>("nodes/register", payload));
}

export async function cordonNode(nodeId: string): Promise<NodeStatus> {
  return request(() =>
    axios.post<NodeStatus>(`nodes/${encodeURIComponent(nodeId)}/cordon`, {
      cordoned: true,
    }),
  );
}

export async function uncordonNode(nodeId: string): Promise<NodeStatus> {
  return request(() =>
    axios.post<NodeStatus>(`nodes/${encodeURIComponent(nodeId)}/uncordon`),
  );
}

export async function startNodeDrain(
  nodeId: string,
  targetNodeId?: string,
): Promise<DrainStatus> {
  const body = targetNodeId ? { target_node_id: targetNodeId } : {};
  return request(() =>
    axios.post<DrainStatus>(`nodes/${encodeURIComponent(nodeId)}/drain`, body),
  );
}

export async function fetchNodeDrain(nodeId: string): Promise<DrainStatus> {
  return request(() =>
    axios.get<DrainStatus>(`nodes/${encodeURIComponent(nodeId)}/drain`),
  );
}

export async function cancelNodeDrain(nodeId: string): Promise<NodeStatus> {
  return request(() =>
    axios.post<NodeStatus>(`nodes/${encodeURIComponent(nodeId)}/drain/cancel`),
  );
}

export async function deleteNode(
  nodeId: string,
): Promise<ScaleConfigMutationResponse> {
  return request(() =>
    axios.delete<ScaleConfigMutationResponse>(
      `nodes/${encodeURIComponent(nodeId)}`,
    ),
  );
}

export async function fetchDesiredState(
  nodeId: string,
  ifNoneMatch?: string | null,
): Promise<DesiredStateFetchResult> {
  try {
    const response = await axios.get<DesiredStatePayload>(
      `nodes/${encodeURIComponent(nodeId)}/desired-state`,
      {
        headers: ifNoneMatch ? { "If-None-Match": ifNoneMatch } : undefined,
        validateStatus: (status) =>
          (status >= 200 && status < 300) || status === 304,
      },
    );
    const notModified = response.status === 304;
    return {
      notModified,
      payload: notModified || !isRecord(response.data) ? null : response.data,
      etag: responseHeader(response.headers, "etag"),
      configVersion: responseHeader(response.headers, "x-config-version"),
      desiredVersion: responseHeader(response.headers, "x-desired-version"),
    };
  } catch (error) {
    throw ScaleApiError.from(error);
  }
}

export async function fetchDesiredStateStatus(
  nodeId: string,
): Promise<DesiredStateStatus> {
  return request(() =>
    axios.get<DesiredStateStatus>(
      `nodes/${encodeURIComponent(nodeId)}/desired-state/status`,
    ),
  );
}

export async function updateNodeCapabilities(
  nodeId: string,
  capabilities: NodeCapabilitiesInput,
): Promise<NodeStatus> {
  return request(() =>
    axios.patch<NodeStatus>(
      `nodes/${encodeURIComponent(nodeId)}/capabilities`,
      { capabilities },
    ),
  );
}

export type Placement = {
  camera_id: string;
  site_id: string | null;
  node_id: string | null;
  state: string;
  epoch: number | null;
  fencing_token: number | null;
  granted_at: number | null;
  expires_at: number | null;
  grace_until: number | null;
  required_node_id: string | null;
  preferred_node_id: string | null;
  required_capabilities: string[];
};

export type PlacementsQuery = {
  camera_id?: string;
  site_id?: string;
  node_id?: string;
  state?: string;
  limit?: number;
  cursor?: string;
};

export type PlacementsResponse = {
  placements: Placement[];
  count: number;
  total: number;
  next_cursor?: string | null;
};

export type PlacementAssignInput = {
  camera_id: string;
  node_id?: string;
  allow_degraded?: boolean;
};

export type PlacementMutationResponse = {
  success: boolean;
  created?: boolean;
  placement: Placement;
};

export type PlacementReleaseResponse = {
  success: boolean;
  released: boolean;
  camera_id: string;
  node_id: string | null;
  epoch: number | null;
  placement: Placement;
};

export async function fetchPlacements(
  params: PlacementsQuery = {},
): Promise<PlacementsResponse> {
  return request(() => axios.get<PlacementsResponse>("placements", { params }));
}

export async function assignPlacement(
  payload: PlacementAssignInput,
): Promise<PlacementMutationResponse> {
  return request(() =>
    axios.post<PlacementMutationResponse>("placements", payload),
  );
}

export type CameraSiteUpdateResponse = {
  success: boolean;
  camera_id: string;
  site: string | null;
  message?: string;
  config_version?: number;
  etag?: string;
  restart_required?: boolean;
};

export async function updateCameraSite(
  cameraId: string,
  site: string | null,
): Promise<CameraSiteUpdateResponse> {
  return request(() =>
    axios.put<CameraSiteUpdateResponse>(
      `cameras/${encodeURIComponent(cameraId)}/site`,
      { site },
    ),
  );
}

export async function releasePlacement(
  cameraId: string,
  expectedEpoch?: number,
): Promise<PlacementReleaseResponse> {
  return request(() =>
    axios.delete<PlacementReleaseResponse>(
      `placements/${encodeURIComponent(cameraId)}`,
      expectedEpoch === undefined
        ? undefined
        : { params: { expected_epoch: expectedEpoch } },
    ),
  );
}

export type SchedulerAdmissionInput = {
  camera_id: string;
  site_id?: string;
  required_capabilities?: string[];
  node_id?: string;
  allow_degraded?: boolean;
  event_rate?: number;
  embedding_rate?: number;
  storage_bytes?: number;
  accelerator_slots?: number;
  camera_slots?: number;
};

export type SchedulerAdmissionResponse = {
  accepted: boolean;
  node_id: string | null;
  reason: string;
  degraded: boolean;
  degraded_reasons: string[];
  blocked_dimensions: string[];
  camera_id: string;
  site_id?: string | null;
  allow_degraded?: boolean;
  required_node_id?: string | null;
  preferred_node_id?: string | null;
  preferred_node_honored?: boolean;
};

export async function checkSchedulerAdmission(
  payload: SchedulerAdmissionInput,
): Promise<SchedulerAdmissionResponse> {
  return request(() =>
    axios.post<SchedulerAdmissionResponse>("scheduler/admission", payload),
  );
}

export type SchedulerCapacity = {
  max_cameras?: number;
  max_event_rate?: number;
  max_embedding_rate?: number;
  max_storage_bytes?: number;
  max_accelerator_slots?: number;
  reserved_ratio?: number;
};

export type SchedulerUsage = {
  cameras?: number;
  event_rate?: number;
  embedding_rate?: number;
  storage_bytes?: number;
  accelerator_slots?: number;
};

export type SchedulerNodeStatus = {
  node_id: string;
  site_id?: string | null;
  capabilities: string[];
  capacity?: SchedulerCapacity;
  usage?: SchedulerUsage;
  healthy: boolean;
  cordoned: boolean;
  draining: boolean;
  eligible: boolean;
  capacity_violations?: string[];
  headroom_violations?: string[];
  degraded_reasons?: string[];
};

export type SchedulerStatusResponse = {
  scheduler?: {
    strategy?: string;
    allow_degraded?: boolean;
    reserved_headroom?: boolean;
  };
  nodes: SchedulerNodeStatus[];
  summary?: {
    total_nodes?: number;
    healthy_nodes?: number;
    eligible_nodes?: number;
    cordoned_nodes?: number;
    draining_nodes?: number;
    unhealthy_nodes?: number;
  };
};

export async function fetchSchedulerStatus(
  site?: string,
): Promise<SchedulerStatusResponse> {
  return request(() =>
    axios.get<SchedulerStatusResponse>("scheduler/status", {
      params: site ? { site } : undefined,
    }),
  );
}

export type CapacitySummaryQuery = {
  site_id?: string;
  node_id?: string;
  camera_id?: string;
  window_seconds?: number;
};

export async function fetchCapacitySummary(
  params: CapacitySummaryQuery = {},
): Promise<Record<string, unknown>> {
  return request(() =>
    axios.get<Record<string, unknown>>("capacity/summary", { params }),
  );
}

export type MigrationsQuery = {
  camera_id?: string;
  from_node_id?: string;
  to_node_id?: string;
  outcome?: string;
  limit?: number;
};

export type MigrationRow = {
  camera_id: string;
  from_node_id?: string | null;
  to_node_id?: string | null;
  outcome: string;
  reason?: string | null;
  attempted_at?: number;
};

export type MigrationsResponse = {
  migrations: MigrationRow[];
  count: number;
  total: number;
};

export async function fetchMigrations(
  params: MigrationsQuery = {},
): Promise<MigrationsResponse> {
  return request(() => axios.get<MigrationsResponse>("migrations", { params }));
}

export type MigrationResult = {
  camera_id: string;
  from_node_id?: string | null;
  from_epoch?: number | null;
  to_node_id?: string | null;
  to_epoch?: number | null;
  migrated: boolean;
  reason?: string | null;
  outcome?: string;
  blocked_dimensions?: string[];
  degraded?: boolean;
  degraded_reasons?: string[];
  attempted_at?: number;
};

export async function migrateCamera(
  cameraId: string,
  targetNodeId?: string,
): Promise<MigrationResult> {
  return request(() =>
    axios.post<MigrationResult>("migrations", {
      camera_id: cameraId,
      ...(targetNodeId ? { target_node_id: targetNodeId } : {}),
    }),
  );
}

export type ReassignExpiredResponse = {
  results: Record<string, unknown>[];
  count?: number;
  reassigned?: number;
  unresolved_interruptions?: Record<string, unknown>[];
};

export async function reassignExpiredCameras(
  targetNodeId?: string,
): Promise<ReassignExpiredResponse> {
  return request(() =>
    axios.post<ReassignExpiredResponse>(
      "migrations/reassign",
      targetNodeId ? { target_node_id: targetNodeId } : {},
    ),
  );
}

export type RetentionAssetPolicy = {
  days: number;
  source: string;
};

export type RetentionCameraPolicy = {
  camera_id: string;
  site_id?: string | null;
  retention_days: number;
  retention_source: string;
  assets: Record<string, RetentionAssetPolicy>;
  media_metadata_difference?: boolean;
  media_metadata_retention_hint?: string | null;
};

export type RetentionPoliciesResponse = {
  template?: string;
  default_retention_days?: number;
  categories?: string[];
  cameras: RetentionCameraPolicy[];
  count: number;
};

export async function fetchRetentionPolicies(
  params: {
    site_id?: string;
    camera_id?: string;
  } = {},
): Promise<RetentionPoliciesResponse> {
  return request(() =>
    axios.get<RetentionPoliciesResponse>("retention/policies", { params }),
  );
}

export type MediaIndexQuery = {
  event_id?: string;
  node_id?: string;
  camera_id?: string;
  kind?: string;
  available?: boolean;
};

export type MediaIndexLocation = {
  media_id: string;
  event_id?: string;
  camera_id?: string;
  node_id?: string;
  kind?: string;
  uri?: string;
  available?: boolean;
  expired?: boolean;
  unavailable_reason?: string | null;
  query_status?: string;
  expires_at?: number | null;
};

export type MediaIndexResponse = {
  locations: MediaIndexLocation[];
  count: number;
  expired_count: number;
  retention_hint?: string | null;
};

export async function fetchMediaIndex(
  params: MediaIndexQuery = {},
): Promise<MediaIndexResponse> {
  return request(() =>
    axios.get<MediaIndexResponse>("media/index", {
      params: {
        ...params,
        available:
          params.available === undefined
            ? undefined
            : params.available
              ? "true"
              : "false",
      },
    }),
  );
}
