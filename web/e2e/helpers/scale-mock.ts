import type { Page, Route } from "@playwright/test";

type JsonRecord = Record<string, unknown>;

export type ScaleCall = {
  method: string;
  path: string;
  url: URL;
  headers: Record<string, string>;
  body: unknown;
};

type OverrideMatch = string | RegExp | ((path: string) => boolean);

type OverrideHandler = (context: {
  route: Route;
  call: ScaleCall;
  mock: ScaleMock;
}) => Promise<boolean | void> | boolean | void;

type Override = {
  method: string;
  match: OverrideMatch;
  handler: OverrideHandler;
};

export type ScaleMockState = {
  sites: JsonRecord[];
  edgeNodes: JsonRecord[];
  nodes: JsonRecord[];
  desiredStatuses: Record<string, JsonRecord>;
  desiredPayloads: Record<string, JsonRecord>;
  drainStatuses: Record<string, JsonRecord>;
  placements: JsonRecord[];
  migrations: JsonRecord[];
  interruptions: JsonRecord[];
  unresolvedInterruptions: JsonRecord[];
  reassignResponse: JsonRecord | null;
  sitesVersion: number;
  edgeVersion: number;
  sitesEtag: string;
  edgeEtag: string;
  deploymentMode: string;
  runningDeploymentMode: string;
  deploymentOverrideSource: string | null;
  deploymentOverrideMode: string | null;
  edgeChannelEnabled: boolean;
  deploymentVersion: number;
  deploymentEtag: string;
  edgeDeploymentStates: Record<string, string>;
};

export function structuredError(
  code: string,
  message: string,
  extra: JsonRecord = {},
) {
  return {
    success: false,
    message,
    error: { code, message, ...extra },
  };
}

export function fulfillJson(
  route: Route,
  body: unknown,
  status = 200,
  headers: Record<string, string> = {},
) {
  return route.fulfill({
    status,
    contentType: "application/json",
    headers,
    body: JSON.stringify(body),
  });
}

function isJsonRecord(value: unknown): value is JsonRecord {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function initialSite(id: string, name: string) {
  return {
    site_id: id,
    name,
    configured: true,
    semantic_search: { enabled: true },
    retention_policy: {
      template: "30d",
      retention_days: 30,
      asset_overrides: {},
    },
    capacity_budget: {
      max_cameras: 4,
      max_event_rate: 2.5,
      max_embedding_rate: null,
      max_storage_bytes: 1000,
      max_accelerator_slots: 2,
      reserved_ratio: 0.25,
    },
    capacity_alert_thresholds: {
      event_rate: 1.5,
      capacity_ratio: 0.8,
      embedding_latency_ms: 200,
      retention_warning_days: 7,
    },
    nodes: [],
    node_ids: ["edge-1"],
    cameras: [],
    camera_ids: ["cam-1", "cam-2"],
    camera_count: 2,
    node_count: 1,
  };
}

function initialInheritedSite(id: string, name: string) {
  return {
    site_id: id,
    name,
    configured: false,
    semantic_search: null,
    retention_policy: null,
    capacity_budget: null,
    capacity_alert_thresholds: null,
    nodes: [],
    node_ids: [],
    cameras: [],
    camera_ids: [],
    camera_count: 0,
    node_count: 0,
  };
}

export class ScaleMock {
  readonly page: Page;
  readonly state: ScaleMockState;
  readonly calls: ScaleCall[] = [];
  private overrides: Override[] = [];
  private installed = false;

  constructor(page: Page) {
    this.page = page;
    this.state = {
      sites: [
        initialSite("front", "Front Yard"),
        initialInheritedSite("warehouse", "Warehouse"),
      ],
      edgeNodes: [
        {
          node_id: "edge-1",
          site: "front",
          capabilities: ["gpu", "object_detection"],
          capacity_budget: {
            max_cameras: 4,
            max_event_rate: null,
            max_embedding_rate: null,
            max_storage_bytes: null,
            max_accelerator_slots: null,
            reserved_ratio: 0.2,
          },
          deployment: null,
          configured: true,
        },
        {
          node_id: "edge-2",
          site: "front",
          capabilities: [],
          capacity_budget: null,
          deployment: null,
          configured: true,
        },
      ],
      nodes: [
        {
          node_id: "edge-1",
          site_id: "front",
          version: "1.0.0",
          capabilities: {
            gpu: true,
            npu: false,
            embedding_models: [],
            stream_capacity: 4,
            cpu_cores: 4,
            memory_bytes: 0,
            disk_bytes: 0,
            network_mbps: 0,
            features: ["gpu"],
          },
          healthy: true,
          state: "healthy",
          degraded: false,
          cordoned: false,
          draining: false,
          last_heartbeat_at: 1700000000,
        },
        {
          node_id: "edge-2",
          site_id: "front",
          version: "1.0.0",
          healthy: false,
          state: "degraded",
          degraded: true,
          cordoned: false,
          draining: false,
          last_heartbeat_at: 1699999000,
        },
      ],
      desiredStatuses: {
        "edge-1": {
          node_id: "edge-1",
          desired_version: 5,
          applied_version: 5,
          config_version: 5,
          etag: '"desired-5"',
          convergence_state: "converged",
          state: "converged",
          converged: true,
          pending_changes: [],
          error: null,
          conditions: [
            { type: "ConfigLoaded", status: "True", reason: "Applied" },
          ],
          generated_at: 1700000000,
          updated_at: 1700000000,
          last_reported_at: 1700000000,
        },
      },
      desiredPayloads: {
        "edge-1": { node_id: "edge-1", version: 5, config: { site: "front" } },
      },
      drainStatuses: {},
      placements: [
        {
          camera_id: "front_door",
          site_id: "front",
          node_id: null,
          state: "unassigned",
          epoch: null,
          fencing_token: null,
          granted_at: null,
          expires_at: null,
          grace_until: null,
          required_node_id: null,
          preferred_node_id: null,
          required_capabilities: [],
        },
        {
          camera_id: "garage",
          site_id: "front",
          node_id: null,
          state: "unassigned",
          epoch: null,
          fencing_token: null,
          granted_at: null,
          expires_at: null,
          grace_until: null,
          required_node_id: "edge-1",
          preferred_node_id: null,
          required_capabilities: ["gpu"],
        },
        {
          camera_id: "lobby",
          site_id: null,
          node_id: null,
          state: "unassigned",
          epoch: null,
          fencing_token: null,
          granted_at: null,
          expires_at: null,
          grace_until: null,
          required_node_id: null,
          preferred_node_id: null,
          required_capabilities: [],
        },
      ],
      migrations: [],
      interruptions: [],
      unresolvedInterruptions: [],
      reassignResponse: null,
      sitesVersion: 3,
      edgeVersion: 4,
      sitesEtag: '"sites-v3"',
      edgeEtag: '"edge-v4"',
      deploymentMode: "all-in-one",
      runningDeploymentMode: "all-in-one",
      deploymentOverrideSource: null,
      deploymentOverrideMode: null,
      edgeChannelEnabled: false,
      deploymentVersion: 1,
      deploymentEtag: '"cfg-1"',
      edgeDeploymentStates: {},
    };
  }

  async install() {
    if (this.installed) {
      return;
    }
    this.installed = true;
    await this.page.route("**/api/**", async (route) => {
      const call = this.toCall(route);
      const knownPrefixes = [
        "/sites",
        "/edge-nodes",
        "/edge-deployments",
        "/deployment",
        "/nodes",
        "/placements",
        "/scheduler",
        "/capacity",
        "/migrations",
        "/retention",
        "/media/index",
        "/cameras",
      ];
      if (!knownPrefixes.some((prefix) => call.path.startsWith(prefix))) {
        await route.fallback();
        return;
      }
      this.calls.push(call);
      for (let index = this.overrides.length - 1; index >= 0; index -= 1) {
        const override = this.overrides[index];
        if (
          override.method === call.method &&
          this.matches(override.match, call.path)
        ) {
          const handled = await override.handler({
            route,
            call,
            mock: this,
          });
          if (handled === true) {
            return;
          }
        }
      }
      await this.handleDefault(route, call);
    });
  }

  on(method: string, match: OverrideMatch, handler: OverrideHandler) {
    this.overrides.push({
      method: method.toUpperCase(),
      match,
      handler,
    });
  }

  site(id: string) {
    return this.state.sites.find((item) => item.site_id === id);
  }

  edgeNode(id: string) {
    return this.state.edgeNodes.find((item) => item.node_id === id);
  }

  node(id: string) {
    return this.state.nodes.find((item) => item.node_id === id);
  }

  callsFor(method: string, pathStart: string) {
    return this.calls.filter(
      (call) =>
        call.method === method.toUpperCase() && call.path.startsWith(pathStart),
    );
  }

  private matches(match: OverrideMatch, path: string) {
    if (typeof match === "string") {
      return path === match;
    }
    if (match instanceof RegExp) {
      return match.test(path);
    }
    return match(path);
  }

  private toCall(route: Route): ScaleCall {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname.replace(/^\/api/, "");
    let body: unknown = undefined;
    const raw = request.postData();
    if (raw) {
      try {
        body = JSON.parse(raw);
      } catch {
        body = raw;
      }
    }
    return {
      method: request.method().toUpperCase(),
      path,
      url,
      headers: request.headers(),
      body,
    };
  }

  private async handleDefault(route: Route, call: ScaleCall) {
    const { path } = call;
    const segments = path.split("/").filter(Boolean);

    if (segments[0] === "sites") {
      await this.handleSites(route, call, segments);
      return;
    }
    if (segments[0] === "edge-nodes") {
      await this.handleEdgeNodes(route, call, segments);
      return;
    }
    if (segments[0] === "deployment" && segments[1] === "mode") {
      await this.handleDeploymentMode(route, call);
      return;
    }
    if (segments[0] === "edge-deployments") {
      await this.handleEdgeDeployments(route, call, segments);
      return;
    }
    if (segments[0] === "nodes") {
      await this.handleNodes(route, call, segments);
      return;
    }
    if (segments[0] === "cameras") {
      await this.handleCameras(route, call, segments);
      return;
    }
    if (segments[0] === "placements") {
      await this.handlePlacements(route, call, segments);
      return;
    }
    if (segments[0] === "scheduler") {
      await this.handleScheduler(route, call, segments);
      return;
    }
    if (segments[0] === "capacity") {
      await this.handleCapacity(route, call, segments);
      return;
    }
    if (segments[0] === "migrations") {
      await this.handleMigrations(route, call, segments);
      return;
    }
    if (segments[0] === "retention") {
      await this.handleRetention(route, call, segments);
      return;
    }
    if (segments[0] === "media" && segments[1] === "index") {
      await fulfillJson(route, this.mediaIndexResponse(call.url));
      return;
    }
    await route.fallback();
  }

  private async handleSites(route: Route, call: ScaleCall, segments: string[]) {
    const { method } = call;
    if (segments.length === 1 && method === "GET") {
      await fulfillJson(route, {
        sites: this.state.sites,
        count: this.state.sites.length,
        total: this.state.sites.length,
        config_version: this.state.sitesVersion,
        etag: this.state.sitesEtag,
      });
      return;
    }
    const siteId = decodeURIComponent(segments[1] ?? "");
    let site = this.site(siteId);
    if (method === "PUT" && segments.length === 2) {
      const body = isJsonRecord(call.body) ? call.body : {};
      if (!site) {
        site = {
          site_id: siteId,
          name: null,
          configured: true,
          semantic_search: null,
          retention_policy: null,
          capacity_budget: null,
          capacity_alert_thresholds: null,
          nodes: [],
          node_ids: [],
          cameras: [],
          camera_ids: [],
          camera_count: 0,
          node_count: 0,
        };
        this.state.sites.push(site);
      }
      site.name = body.name;
      site.semantic_search = body.semantic_search;
      site.retention_policy = body.retention_policy;
      site.capacity_budget = body.capacity_budget;
      site.capacity_alert_thresholds = body.capacity_alert_thresholds;
      site.configured = true;
      this.state.sitesVersion += 1;
      this.state.sitesEtag = `"sites-v${this.state.sitesVersion}"`;
      await fulfillJson(
        route,
        {
          success: true,
          site_id: siteId,
          configured: true,
          config_version: this.state.sitesVersion,
          etag: this.state.sitesEtag,
          restart_required: false,
        },
        200,
        {
          ETag: this.state.sitesEtag,
          "X-Config-Version": String(this.state.sitesVersion),
        },
      );
      return;
    }
    if (!site) {
      await fulfillJson(
        route,
        structuredError("not_found", `Site ${siteId} was not found`),
        404,
      );
      return;
    }
    if (method === "GET" && segments.length === 2) {
      await fulfillJson(route, {
        ...site,
        config_version: this.state.sitesVersion,
        etag: this.state.sitesEtag,
      });
      return;
    }
    if (method === "DELETE" && segments.length === 2) {
      this.state.sites = this.state.sites.filter(
        (item) => item.site_id !== siteId,
      );
      this.state.sitesVersion += 1;
      this.state.sitesEtag = `"sites-v${this.state.sitesVersion}"`;
      await fulfillJson(route, {
        success: true,
        site_id: siteId,
        deleted: true,
        config_version: this.state.sitesVersion,
        etag: this.state.sitesEtag,
        restart_required: false,
      });
      return;
    }
    await route.fallback();
  }

  private async handleEdgeNodes(
    route: Route,
    call: ScaleCall,
    segments: string[],
  ) {
    const { method } = call;
    if (segments.length === 1 && method === "GET") {
      await fulfillJson(route, {
        edge_nodes: this.state.edgeNodes,
        count: this.state.edgeNodes.length,
        total: this.state.edgeNodes.length,
        config_version: this.state.edgeVersion,
        etag: this.state.edgeEtag,
      });
      return;
    }
    const nodeId = decodeURIComponent(segments[1] ?? "");
    const existing = this.edgeNode(nodeId);
    if (method === "GET" && segments.length === 2) {
      if (!existing) {
        await fulfillJson(
          route,
          structuredError("not_found", `Edge node ${nodeId} was not found`),
          404,
        );
        return;
      }
      await fulfillJson(route, {
        ...existing,
        config_version: this.state.edgeVersion,
        etag: this.state.edgeEtag,
      });
      return;
    }
    if (method === "PUT" && segments.length === 2) {
      const body = isJsonRecord(call.body) ? call.body : {};
      const next = {
        node_id: nodeId,
        site: body.site ?? null,
        capabilities: Array.isArray(body.capabilities) ? body.capabilities : [],
        capacity_budget: body.capacity_budget ?? null,
        deployment: body.deployment ?? null,
        configured: true,
      };
      if (existing) {
        Object.assign(existing, next);
      } else {
        this.state.edgeNodes.push(next);
      }
      this.state.edgeVersion += 1;
      this.state.edgeEtag = `"edge-v${this.state.edgeVersion}"`;
      await fulfillJson(
        route,
        {
          success: true,
          node_id: nodeId,
          configured: true,
          config_version: this.state.edgeVersion,
          etag: this.state.edgeEtag,
          restart_required: false,
        },
        200,
        {
          ETag: this.state.edgeEtag,
          "X-Config-Version": String(this.state.edgeVersion),
        },
      );
      return;
    }
    if (
      method === "POST" &&
      segments.length === 3 &&
      segments[2] === "deploy"
    ) {
      if (!existing || !isJsonRecord(existing.deployment)) {
        await fulfillJson(
          route,
          structuredError(
            "deployment_not_configured",
            `Edge node ${nodeId} has no deployment settings`,
          ),
          400,
        );
        return;
      }
      this.state.edgeDeploymentStates[nodeId] = "deployed";
      await fulfillJson(
        route,
        {
          success: true,
          deployment: {
            ...this.edgeDeploymentStatus(nodeId),
            state: "deploying",
            deployed_at: null,
          },
        },
        202,
      );
      return;
    }
    if (method === "DELETE" && segments.length === 2) {
      this.state.edgeNodes = this.state.edgeNodes.filter(
        (item) => item.node_id !== nodeId,
      );
      this.state.edgeVersion += 1;
      this.state.edgeEtag = `"edge-v${this.state.edgeVersion}"`;
      await fulfillJson(route, {
        success: true,
        node_id: nodeId,
        deleted: true,
        config_version: this.state.edgeVersion,
        etag: this.state.edgeEtag,
        restart_required: false,
      });
      return;
    }
    await route.fallback();
  }

  private deploymentModePayload() {
    const effectiveMode =
      this.state.deploymentOverrideMode ?? this.state.deploymentMode;
    return {
      success: true,
      configured_mode: this.state.deploymentMode,
      running_mode: this.state.runningDeploymentMode,
      effective_mode: effectiveMode,
      override_source: this.state.deploymentOverrideSource,
      override_mode: this.state.deploymentOverrideMode,
      available_modes: ["all-in-one", "control-plane"],
      edge_channel_enabled: this.state.edgeChannelEnabled,
      restart_required:
        effectiveMode !== this.state.runningDeploymentMode ||
        this.state.deploymentMode !== this.state.runningDeploymentMode,
      config_version: this.state.deploymentVersion,
      etag: this.state.deploymentEtag,
    };
  }

  private async handleDeploymentMode(route: Route, call: ScaleCall) {
    if (call.method === "GET") {
      await fulfillJson(route, this.deploymentModePayload(), 200, {
        ETag: this.state.deploymentEtag,
        "X-Config-Version": String(this.state.deploymentVersion),
      });
      return;
    }
    if (call.method === "PUT") {
      const body = isJsonRecord(call.body) ? call.body : {};
      const mode = body.mode;
      if (
        (mode !== "all-in-one" && mode !== "control-plane") ||
        Object.keys(body).length !== 1
      ) {
        await fulfillJson(
          route,
          structuredError("validation_error", "Invalid deployment mode"),
          400,
        );
        return;
      }
      const ifMatch = call.headers["if-match"];
      if (
        ifMatch &&
        ifMatch.replace(/^"|"$/g, "") !==
          this.state.deploymentEtag.replace(/^"|"$/g, "")
      ) {
        await fulfillJson(
          route,
          structuredError("version_conflict", "Deployment mode conflict", {
            current_version: this.state.deploymentVersion,
            current_etag: this.state.deploymentEtag,
          }),
          409,
        );
        return;
      }
      this.state.deploymentMode = mode;
      this.state.deploymentVersion += 1;
      this.state.deploymentEtag = `"cfg-${this.state.deploymentVersion}"`;
      await fulfillJson(
        route,
        {
          ...this.deploymentModePayload(),
          mode,
          message: `Deployment mode saved as ${mode}`,
        },
        200,
        {
          ETag: this.state.deploymentEtag,
          "X-Config-Version": String(this.state.deploymentVersion),
        },
      );
      return;
    }
    await route.fallback();
  }

  private edgeDeploymentStatus(nodeId: string) {
    const deployment = this.edgeNode(nodeId)?.deployment;
    const settings = isJsonRecord(deployment) ? deployment : {};
    return {
      node_id: nodeId,
      state: this.state.edgeDeploymentStates[nodeId] ?? "not_deployed",
      host: settings.host ?? null,
      remote_dir:
        settings.remote_dir ??
        (settings.host ? `/opt/frigate-edge/${nodeId}` : null),
      media_port: settings.media_port ?? (settings.host ? 5002 : null),
      public_base_url:
        settings.public_base_url ??
        (settings.host
          ? `http://${String(settings.host)}:${String(settings.media_port ?? 5002)}`
          : null),
      control_plane_url:
        settings.control_plane_url ??
        (settings.host ? "ws://testserver/edge/connect" : null),
      image:
        settings.image === "ghcr.io/blakeblackshear/frigate:stable"
          ? "ghcr.io/daniel7703/myvision:stable"
          : (settings.image ??
            (settings.host ? "ghcr.io/daniel7703/myvision:stable" : null)),
      message: null,
      error: null,
      started_at: null,
      updated_at: null,
      deployed_at:
        this.state.edgeDeploymentStates[nodeId] === "deployed"
          ? "2026-01-01T00:00:00Z"
          : null,
    };
  }

  private async handleEdgeDeployments(
    route: Route,
    call: ScaleCall,
    segments: string[],
  ) {
    if (call.method === "GET" && segments.length === 1) {
      const statuses = this.state.edgeNodes.map((node) =>
        this.edgeDeploymentStatus(String(node.node_id)),
      );
      await fulfillJson(route, {
        edge_deployments: statuses,
        count: statuses.length,
        total: statuses.length,
        running_mode: this.state.runningDeploymentMode,
        edge_channel_enabled: this.state.edgeChannelEnabled,
        config_version: this.state.deploymentVersion,
      });
      return;
    }
    if (call.method === "GET" && segments.length === 2) {
      const nodeId = decodeURIComponent(segments[1]);
      if (!this.edgeNode(nodeId)) {
        await fulfillJson(
          route,
          structuredError("not_found", `Edge node ${nodeId} was not found`),
          404,
        );
        return;
      }
      await fulfillJson(route, {
        success: true,
        deployment: this.edgeDeploymentStatus(nodeId),
      });
      return;
    }
    await route.fallback();
  }

  private async handleNodes(route: Route, call: ScaleCall, segments: string[]) {
    const { method, url, path } = call;
    if (segments.length === 1 && method === "GET") {
      const site = url.searchParams.get("site");
      const nodes = site
        ? this.state.nodes.filter((node) => node.site_id === site)
        : this.state.nodes;
      await fulfillJson(route, {
        nodes,
        count: nodes.length,
        total: nodes.length,
        next_cursor: null,
      });
      return;
    }
    if (path === "/nodes/register" && method === "POST") {
      const body = isJsonRecord(call.body) ? call.body : {};
      const nodeId = String(body.node_id ?? "");
      const node = {
        node_id: nodeId,
        site_id: body.site_id ?? null,
        version: body.version ?? "0.0.0",
        capabilities: body.capabilities,
        healthy: true,
        state: "healthy",
        degraded: false,
        cordoned: false,
        draining: false,
        last_heartbeat_at: 1700000100,
      };
      this.state.nodes = this.state.nodes.filter(
        (item) => item.node_id !== nodeId,
      );
      this.state.nodes.push(node);
      await fulfillJson(route, {
        success: true,
        node_id: nodeId,
        registered_at: 1700000100,
      });
      return;
    }
    const nodeId = decodeURIComponent(segments[1] ?? "");
    const node = this.node(nodeId);
    if (!node) {
      await fulfillJson(
        route,
        structuredError("not_found", `Node ${nodeId} was not found`),
        404,
      );
      return;
    }
    if (
      segments[2] === "capabilities" &&
      (method === "PATCH" || method === "PUT")
    ) {
      const body = isJsonRecord(call.body) ? call.body : {};
      const raw = isJsonRecord(body.capabilities) ? body.capabilities : body;
      const labels = Array.isArray(raw.features)
        ? raw.features.map(String)
        : Array.isArray(body.capabilities)
          ? body.capabilities.map(String)
          : [];
      const gpu = raw.gpu === true || labels.includes("gpu");
      const npu = raw.npu === true || labels.includes("npu");
      const features = Array.from(
        new Set([
          ...labels.filter((label) => label !== "gpu" && label !== "npu"),
          ...(gpu ? ["gpu"] : []),
          ...(npu ? ["npu"] : []),
        ]),
      ).sort();
      node.capabilities = {
        gpu,
        npu,
        embedding_models: Array.isArray(raw.embedding_models)
          ? raw.embedding_models.map(String)
          : [],
        stream_capacity: Number(raw.stream_capacity ?? 0),
        cpu_cores: Number(raw.cpu_cores ?? 0),
        memory_bytes: Number(raw.memory_bytes ?? 0),
        disk_bytes: Number(raw.disk_bytes ?? 0),
        network_mbps: Number(raw.network_mbps ?? 0),
        features,
      };
      await fulfillJson(route, { ...node });
      return;
    }
    if (segments.length === 2 && method === "DELETE") {
      if (node.draining) {
        await fulfillJson(
          route,
          structuredError("node_in_use", "Node is draining", {
            node_id: nodeId,
            draining: true,
            active_cameras: [],
          }),
          409,
        );
        return;
      }
      this.state.nodes = this.state.nodes.filter(
        (item) => item.node_id !== nodeId,
      );
      delete this.state.drainStatuses[nodeId];
      await fulfillJson(route, {
        success: true,
        node_id: nodeId,
        deleted: true,
      });
      return;
    }
    if (segments[2] === "cordon" && method === "POST") {
      node.cordoned = true;
      await fulfillJson(route, { success: true, node });
      return;
    }
    if (segments[2] === "uncordon" && method === "POST") {
      node.cordoned = false;
      await fulfillJson(route, { success: true, node });
      return;
    }
    if (
      segments[2] === "drain" &&
      segments[3] === "cancel" &&
      method === "POST"
    ) {
      node.draining = false;
      const status = this.state.drainStatuses[nodeId];
      if (isJsonRecord(status)) {
        status.draining = false;
      }
      await fulfillJson(route, {
        success: true,
        node_id: nodeId,
        draining: false,
      });
      return;
    }
    if (segments[2] === "drain" && segments.length === 3) {
      if (method === "POST") {
        node.draining = true;
        const body = isJsonRecord(call.body) ? call.body : {};
        const status = {
          node_id: nodeId,
          draining: true,
          completed: false,
          remaining_cameras: ["cam-1", "cam-2"],
          unmigrated_cameras: ["cam-1", "cam-2"],
          migrated_cameras: [],
          in_progress_segments: ["cam-1"],
          failure_reasons: {},
          last_attempt_at: 1700000000,
          completed_at: null,
          target_node_id: body.target_node_id ?? null,
        };
        this.state.drainStatuses[nodeId] = status;
        await fulfillJson(route, status);
        return;
      }
      if (method === "GET") {
        const status = this.state.drainStatuses[nodeId] ?? {
          node_id: nodeId,
          draining: Boolean(node.draining),
          completed: false,
          remaining_cameras: [],
          unmigrated_cameras: [],
          migrated_cameras: [],
          in_progress_segments: [],
          failure_reasons: {},
          last_attempt_at: null,
          completed_at: null,
        };
        await fulfillJson(route, status);
        return;
      }
    }
    if (
      segments[2] === "desired-state" &&
      segments[3] === "status" &&
      method === "GET"
    ) {
      const status = this.state.desiredStatuses[nodeId];
      if (!status) {
        await fulfillJson(
          route,
          structuredError("not_found", "Desired state was not found"),
          404,
        );
        return;
      }
      await fulfillJson(route, status);
      return;
    }
    if (
      segments[2] === "desired-state" &&
      segments.length === 3 &&
      method === "GET"
    ) {
      const status = this.state.desiredStatuses[nodeId];
      const payload = this.state.desiredPayloads[nodeId];
      if (!status || !payload) {
        await fulfillJson(
          route,
          structuredError("not_found", "Desired state was not found"),
          404,
        );
        return;
      }
      const headers = {
        ETag: String(status.etag ?? ""),
        "X-Config-Version": String(status.config_version ?? ""),
        "X-Desired-Version": String(status.desired_version ?? ""),
      };
      if (call.headers["if-none-match"] === status.etag) {
        await route.fulfill({ status: 304, headers });
        return;
      }
      await fulfillJson(route, payload, 200, headers);
      return;
    }
    await route.fallback();
  }
  private nodeLabels(node: JsonRecord): string[] {
    const caps = isJsonRecord(node.capabilities) ? node.capabilities : {};
    const features = Array.isArray(caps.features)
      ? caps.features.map(String)
      : [];
    const labels = new Set<string>(features);
    if (caps.gpu === true) labels.add("gpu");
    if (caps.npu === true) labels.add("npu");
    return Array.from(labels);
  }

  private nodeBudget(nodeId: string): number {
    const edge = this.edgeNode(nodeId);
    const budget = isJsonRecord(edge?.capacity_budget)
      ? edge.capacity_budget
      : null;
    return typeof budget?.max_cameras === "number" ? budget.max_cameras : 100;
  }

  private activeCount(nodeId: string): number {
    return this.state.placements.filter(
      (item) => item.state === "active" && item.node_id === nodeId,
    ).length;
  }

  private async handlePlacements(
    route: Route,
    call: ScaleCall,
    segments: string[],
  ) {
    const { method, url } = call;
    if (segments.length === 1 && method === "GET") {
      const stateFilter = url.searchParams.get("state");
      const siteFilter = url.searchParams.get("site_id");
      const nodeFilter = url.searchParams.get("node_id");
      const cameraFilter = url.searchParams.get("camera_id");
      const filtered = this.state.placements
        .filter((item) => {
          if (stateFilter && item.state !== stateFilter) return false;
          if (siteFilter && item.site_id !== siteFilter) return false;
          if (nodeFilter && item.node_id !== nodeFilter) return false;
          if (cameraFilter && item.camera_id !== cameraFilter) return false;
          return true;
        })
        .sort((a, b) => String(a.camera_id).localeCompare(String(b.camera_id)));
      const limit = Number(url.searchParams.get("limit") ?? "0");
      const page = limit > 0 ? filtered.slice(0, limit) : filtered;
      await fulfillJson(route, {
        placements: page,
        count: page.length,
        total: filtered.length,
        next_cursor: null,
      });
      return;
    }
    if (segments.length === 1 && method === "POST") {
      const body = isJsonRecord(call.body) ? call.body : {};
      const cameraId = typeof body.camera_id === "string" ? body.camera_id : "";
      const placement = this.state.placements.find(
        (item) => item.camera_id === cameraId,
      );
      if (!placement) {
        await fulfillJson(
          route,
          structuredError("not_found", `Camera ${cameraId} was not found`),
          404,
        );
        return;
      }
      if (!placement.site_id) {
        await fulfillJson(
          route,
          structuredError(
            "validation_error",
            "Camera site is required for placement",
            { field_path: "site_id" },
          ),
          400,
        );
        return;
      }
      let target = typeof body.node_id === "string" ? body.node_id : null;
      if (target && !this.node(target)) {
        await fulfillJson(
          route,
          structuredError("not_found", `Node ${target} was not found`),
          404,
        );
        return;
      }
      if (placement.state === "active") {
        if (placement.node_id === target) {
          await fulfillJson(route, {
            success: true,
            created: false,
            placement,
          });
          return;
        }
        await fulfillJson(
          route,
          structuredError(
            "placement_conflict",
            "Camera already has an active placement",
            { camera_id: cameraId, node_id: placement.node_id },
          ),
          409,
        );
        return;
      }
      if (!target) {
        const candidates = this.state.nodes.filter(
          (node) =>
            node.site_id === placement.site_id &&
            node.healthy &&
            !node.cordoned &&
            !node.draining,
        );
        target = candidates[0] ? String(candidates[0].node_id) : null;
      }
      if (!target) {
        await fulfillJson(
          route,
          structuredError(
            "placement_unavailable",
            "No eligible node available",
            { reason: "no_eligible_node", blocked_dimensions: [] },
          ),
          409,
        );
        return;
      }
      const epoch = Number(placement.epoch ?? 0) + 1;
      placement.node_id = target;
      placement.state = "active";
      placement.epoch = epoch;
      placement.fencing_token = epoch;
      placement.granted_at = 1700000000;
      placement.expires_at = 1700000300;
      placement.grace_until = 1700000310;
      await fulfillJson(route, { success: true, created: true, placement });
      return;
    }
    if (segments.length === 2 && method === "DELETE") {
      const cameraId = decodeURIComponent(segments[1] ?? "");
      const placement = this.state.placements.find(
        (item) => item.camera_id === cameraId,
      );
      if (!placement || placement.state !== "active") {
        await fulfillJson(
          route,
          structuredError(
            "not_found",
            `Active placement for ${cameraId} was not found`,
          ),
          404,
        );
        return;
      }
      const expected = url.searchParams.get("expected_epoch");
      if (expected !== null && Number(expected) !== placement.epoch) {
        await fulfillJson(
          route,
          structuredError("lease_conflict", "Lease epoch mismatch", {
            current_epoch: placement.epoch,
            camera_id: cameraId,
          }),
          409,
        );
        return;
      }
      const nodeId = placement.node_id;
      const epoch = placement.epoch;
      placement.state = "released";
      await fulfillJson(route, {
        success: true,
        released: true,
        camera_id: cameraId,
        node_id: nodeId,
        epoch,
        placement,
      });
      return;
    }
    await route.fallback();
  }

  private admission(payload: JsonRecord) {
    const cameraId = String(payload.camera_id ?? "");
    const placement = this.state.placements.find(
      (item) => item.camera_id === cameraId,
    );
    const allowDegraded = payload.allow_degraded === true;
    if (!placement) {
      return {
        accepted: false,
        node_id: null,
        reason: "camera_not_found",
        degraded: false,
        degraded_reasons: [],
        blocked_dimensions: [],
        camera_id: cameraId,
        site_id: null,
        allow_degraded: allowDegraded,
        required_node_id: null,
        preferred_node_id: null,
        preferred_node_honored: false,
      };
    }
    const requiredNode = placement.required_node_id
      ? String(placement.required_node_id)
      : null;
    const preferredNode = placement.preferred_node_id
      ? String(placement.preferred_node_id)
      : null;
    const requestedNode =
      typeof payload.node_id === "string" && payload.node_id
        ? payload.node_id
        : (requiredNode ?? null);
    const requiredCaps = Array.isArray(placement.required_capabilities)
      ? placement.required_capabilities.map(String)
      : [];
    const candidateNodes = this.state.nodes.filter(
      (node) =>
        node.site_id === placement.site_id &&
        (!requestedNode || node.node_id === requestedNode),
    );
    const check = (node: JsonRecord) => {
      const reasons: string[] = [];
      if (!node.healthy || node.state === "degraded") reasons.push("healthy");
      if (node.cordoned) reasons.push("cordoned");
      if (node.draining) reasons.push("draining");
      const labels = this.nodeLabels(node);
      if (requiredCaps.some((cap) => !labels.includes(cap))) {
        reasons.push("capabilities");
      }
      if (
        this.activeCount(String(node.node_id)) >=
        this.nodeBudget(String(node.node_id))
      ) {
        reasons.push("cameras");
      }
      return reasons;
    };
    const eligible = candidateNodes.filter((node) => check(node).length === 0);
    if (requiredNode) {
      const required = candidateNodes.find(
        (node) => node.node_id === requiredNode,
      );
      if (!required) {
        return {
          accepted: false,
          node_id: null,
          reason: "required_node_unavailable",
          degraded: false,
          degraded_reasons: [],
          blocked_dimensions: ["required_node_missing"],
          camera_id: cameraId,
          site_id: placement.site_id,
          allow_degraded: allowDegraded,
          required_node_id: requiredNode,
          preferred_node_id: preferredNode,
          preferred_node_honored: false,
        };
      }
      const reasons = check(required);
      if (reasons.length > 0) {
        return {
          accepted: false,
          node_id: null,
          reason: "required_node_unavailable",
          degraded: false,
          degraded_reasons: [],
          blocked_dimensions: reasons,
          camera_id: cameraId,
          site_id: placement.site_id,
          allow_degraded: allowDegraded,
          required_node_id: requiredNode,
          preferred_node_id: preferredNode,
          preferred_node_honored: false,
        };
      }
    }
    let chosen: JsonRecord | undefined;
    if (requestedNode) {
      chosen = eligible.find((node) => node.node_id === requestedNode);
    } else if (preferredNode) {
      chosen = eligible.find((node) => node.node_id === preferredNode);
      if (!chosen) chosen = eligible[0];
    } else {
      chosen = eligible[0];
    }
    if (!chosen) {
      const blocked = new Set<string>();
      for (const node of candidateNodes) {
        for (const item of check(node)) blocked.add(item);
      }
      return {
        accepted: false,
        node_id: null,
        reason: requestedNode ? "capacity_exceeded" : "no_eligible_node",
        degraded: false,
        degraded_reasons: [],
        blocked_dimensions: Array.from(blocked),
        camera_id: cameraId,
        site_id: placement.site_id,
        allow_degraded: allowDegraded,
        required_node_id: requiredNode,
        preferred_node_id: preferredNode,
        preferred_node_honored: false,
      };
    }
    return {
      accepted: true,
      node_id: chosen.node_id,
      reason: "accepted",
      degraded: false,
      degraded_reasons: [],
      blocked_dimensions: [],
      camera_id: cameraId,
      site_id: placement.site_id,
      allow_degraded: allowDegraded,
      required_node_id: requiredNode,
      preferred_node_id: preferredNode,
      preferred_node_honored:
        !preferredNode || chosen.node_id === preferredNode,
    };
  }

  private async handleScheduler(
    route: Route,
    call: ScaleCall,
    segments: string[],
  ) {
    if (segments[1] === "admission" && call.method === "POST") {
      const body = isJsonRecord(call.body) ? call.body : {};
      await fulfillJson(route, this.admission(body));
      return;
    }
    if (segments[1] === "status" && call.method === "GET") {
      const site = call.url.searchParams.get("site");
      const nodes = this.state.nodes
        .filter((node) => !site || node.site_id === site)
        .map((node) => {
          const labels = this.nodeLabels(node);
          const maxCameras = this.nodeBudget(String(node.node_id));
          const usage = this.activeCount(String(node.node_id));
          const capacityViolations = usage > maxCameras ? ["cameras"] : [];
          const reasons: string[] = [];
          if (!node.healthy) reasons.push("unhealthy");
          if (node.cordoned) reasons.push("cordoned");
          if (node.draining) reasons.push("draining");
          return {
            node_id: node.node_id,
            site_id: node.site_id,
            capabilities: labels,
            capacity: {
              max_cameras: maxCameras,
              max_event_rate: 100,
              max_embedding_rate: 50,
              max_storage_bytes: 1000000,
              max_accelerator_slots: 4,
              reserved_ratio: 0,
            },
            usage: {
              cameras: usage,
              event_rate: 0,
              embedding_rate: 0,
              storage_bytes: 0,
              accelerator_slots: 0,
            },
            healthy: Boolean(node.healthy),
            cordoned: Boolean(node.cordoned),
            draining: Boolean(node.draining),
            eligible: Boolean(node.healthy) && !node.cordoned && !node.draining,
            capacity_violations: capacityViolations,
            headroom_violations: [],
            degraded_reasons: reasons,
          };
        });
      await fulfillJson(route, {
        scheduler: {
          strategy: "capacity_aware",
          allow_degraded: false,
          reserved_headroom: true,
        },
        nodes,
        summary: {
          total_nodes: nodes.length,
          healthy_nodes: nodes.filter((node) => node.healthy).length,
          eligible_nodes: nodes.filter((node) => node.eligible).length,
          cordoned_nodes: nodes.filter((node) => node.cordoned).length,
          draining_nodes: nodes.filter((node) => node.draining).length,
          unhealthy_nodes: nodes.filter((node) => !node.healthy).length,
        },
      });
      return;
    }
    await route.fallback();
  }

  private async handleCapacity(
    route: Route,
    call: ScaleCall,
    segments: string[],
  ) {
    if (segments[1] === "summary" && call.method === "GET") {
      const site = call.url.searchParams.get("site_id");
      const node = call.url.searchParams.get("node_id");
      const camera = call.url.searchParams.get("camera_id");
      const nodes = this.state.nodes.filter(
        (item) =>
          (!site || item.site_id === site) && (!node || item.node_id === node),
      );
      const cameras = this.state.placements.filter(
        (item) =>
          (!site || item.site_id === site) &&
          (!node || item.node_id === node) &&
          (!camera || item.camera_id === camera),
      );
      await fulfillJson(route, {
        view: {
          site_id: site,
          node_id: node,
          camera_id: camera,
          window_seconds: Number(
            call.url.searchParams.get("window_seconds") ?? 3600,
          ),
        },
        sites: this.state.sites.filter(
          (item) => !site || item.site_id === site,
        ),
        nodes,
        cameras,
        alerts: [],
        alert_count: 0,
        alerts_by_severity: {},
        cache_hit: false,
      });
      return;
    }
    await route.fallback();
  }

  private async handleMigrations(
    route: Route,
    call: ScaleCall,
    segments: string[],
  ) {
    if (segments[1] === "interruptions" && call.method === "GET") {
      const camera = call.url.searchParams.get("camera_id");
      const rows = this.state.interruptions.filter(
        (item) => !camera || item.camera_id === camera,
      );
      await fulfillJson(route, {
        interruptions: rows,
        count: rows.length,
        total: rows.length,
      });
      return;
    }
    if (segments[1] === "reassign" && call.method === "POST") {
      if (this.state.reassignResponse) {
        await fulfillJson(route, this.state.reassignResponse);
        return;
      }
      await fulfillJson(route, {
        results: [],
        count: 0,
        reassigned: 0,
        unresolved_interruptions: this.state.unresolvedInterruptions,
      });
      return;
    }
    if (segments.length === 1 && call.method === "GET") {
      const url = call.url;
      const rows = this.state.migrations.filter((item) => {
        if (
          url.searchParams.get("camera_id") &&
          item.camera_id !== url.searchParams.get("camera_id")
        )
          return false;
        if (
          url.searchParams.get("from_node_id") &&
          item.from_node_id !== url.searchParams.get("from_node_id")
        )
          return false;
        if (
          url.searchParams.get("to_node_id") &&
          item.to_node_id !== url.searchParams.get("to_node_id")
        )
          return false;
        if (
          url.searchParams.get("outcome") &&
          item.outcome !== url.searchParams.get("outcome")
        )
          return false;
        return true;
      });
      const limit = Number(url.searchParams.get("limit") ?? "50");
      const page = limit > 0 ? rows.slice(0, limit) : rows;
      await fulfillJson(route, {
        migrations: page,
        count: page.length,
        total: rows.length,
      });
      return;
    }
    if (segments.length === 1 && call.method === "POST") {
      const body = isJsonRecord(call.body) ? call.body : {};
      const cameraId = String(body.camera_id ?? "");
      const placement = this.state.placements.find(
        (item) => item.camera_id === cameraId && item.state === "active",
      );
      if (!placement) {
        await fulfillJson(
          route,
          structuredError(
            "not_found",
            `Active placement for ${cameraId} was not found`,
          ),
          404,
        );
        return;
      }
      const target =
        typeof body.target_node_id === "string" && body.target_node_id
          ? body.target_node_id
          : this.state.nodes.find(
              (node) =>
                node.site_id === placement.site_id &&
                node.node_id !== placement.node_id &&
                node.healthy &&
                !node.cordoned &&
                !node.draining,
            )?.node_id;
      if (!target || !this.node(String(target))) {
        await fulfillJson(
          route,
          structuredError(
            "placement_unavailable",
            "No migration target available",
            {
              reason: "no_eligible_node",
              blocked_dimensions: [],
            },
          ),
          409,
        );
        return;
      }
      const fromNode = placement.node_id;
      const fromEpoch = placement.epoch;
      const toEpoch = Number(fromEpoch ?? 0) + 1;
      placement.node_id = target;
      placement.epoch = toEpoch;
      placement.fencing_token = toEpoch;
      const result = {
        camera_id: cameraId,
        from_node_id: fromNode,
        from_epoch: fromEpoch,
        to_node_id: target,
        to_epoch: toEpoch,
        migrated: true,
        reason: null,
        outcome: "migrated",
        blocked_dimensions: [],
        degraded: false,
        degraded_reasons: [],
      };
      this.state.migrations.unshift(result);
      await fulfillJson(route, result);
      return;
    }
    await route.fallback();
  }

  private retentionResponse(url: URL) {
    const siteId = url.searchParams.get("site_id");
    const cameraId = url.searchParams.get("camera_id");
    if (siteId && !this.site(siteId)) {
      return null;
    }
    const cameras = this.state.placements
      .filter((item) => {
        if (siteId && item.site_id !== siteId) return false;
        if (cameraId && item.camera_id !== cameraId) return false;
        return true;
      })
      .map((item) => ({
        camera_id: item.camera_id,
        site_id: item.site_id,
        retention_days: 30,
        retention_source: "site",
        assets: {
          recordings: { days: 30, source: "site" },
          event_clips: { days: 30, source: "site" },
          event_metadata: { days: 30, source: "site" },
          thumbnails: { days: 30, source: "site" },
          semantic_vectors: { days: 30, source: "site" },
        },
        media_metadata_difference: 0,
        media_metadata_retention_hint:
          "Media metadata follows camera retention",
      }));
    if (cameraId && cameras.length === 0) {
      return null;
    }
    return {
      template: "30d",
      default_retention_days: 30,
      categories: [
        "recordings",
        "event_clips",
        "event_metadata",
        "thumbnails",
        "semantic_vectors",
      ],
      cameras,
      count: cameras.length,
    };
  }

  private async handleRetention(
    route: Route,
    call: ScaleCall,
    segments: string[],
  ) {
    if (segments[1] === "policies" && call.method === "GET") {
      const response = this.retentionResponse(call.url);
      if (!response) {
        await fulfillJson(
          route,
          { success: false, message: "Retention policy target was not found" },
          404,
        );
        return;
      }
      await fulfillJson(route, response);
      return;
    }
    await route.fallback();
  }

  private mediaIndexResponse(url: URL) {
    const camera = url.searchParams.get("camera_id");
    const node = url.searchParams.get("node_id");
    const kind = url.searchParams.get("kind");
    const availableRaw = url.searchParams.get("available");
    const locations = [
      {
        media_id: "media-1",
        event_id: "event-1",
        camera_id: camera || "front_door",
        node_id: node || "edge-1",
        kind: kind || "event_clip",
        uri: "/media/event-1/clip.mp4",
        available: availableRaw === "false" ? false : true,
        unavailable_reason: availableRaw === "false" ? "expired" : null,
        expires_at: 1700000000,
        expired: availableRaw === "false",
        status: availableRaw === "false" ? "expired" : "available",
      },
    ].filter((item) => {
      if (availableRaw === "true" && !item.available) return false;
      if (availableRaw === "false" && item.available) return false;
      return true;
    });
    return {
      locations,
      count: locations.length,
      expired_count: locations.filter((item) => item.expired).length,
      retention_hint: "Media index follows retention policy",
    };
  }
  private async handleCameras(
    route: Route,
    call: ScaleCall,
    segments: string[],
  ) {
    const { method } = call;
    const cameraId = decodeURIComponent(segments[1] ?? "");
    if (segments[2] === "site" && method === "PUT") {
      const placement = this.state.placements.find(
        (item) => item.camera_id === cameraId,
      );
      if (!placement) {
        await fulfillJson(
          route,
          structuredError("not_found", `Camera ${cameraId} was not found`, {
            field_path: "camera_id",
          }),
          404,
        );
        return;
      }
      const body = isJsonRecord(call.body) ? call.body : {};
      if (!("site" in body)) {
        await fulfillJson(
          route,
          structuredError("validation_error", "site is required", {
            field_path: "cameras." + cameraId + ".site",
          }),
          400,
        );
        return;
      }
      const rawSite = body.site;
      if (rawSite !== null && typeof rawSite !== "string") {
        await fulfillJson(
          route,
          structuredError("validation_error", "site must be a string or null", {
            field_path: "cameras." + cameraId + ".site",
          }),
          400,
        );
        return;
      }
      const site = typeof rawSite === "string" ? rawSite.trim() : null;
      if (typeof rawSite === "string" && !site) {
        await fulfillJson(
          route,
          structuredError("validation_error", "site must not be blank", {
            field_path: "cameras." + cameraId + ".site",
          }),
          400,
        );
        return;
      }
      if (
        site &&
        !this.state.sites.some(
          (item) => item.site_id === site && item.configured !== false,
        )
      ) {
        await fulfillJson(
          route,
          structuredError("validation_error", `Unknown site: ${site}`, {
            field_path: "cameras." + cameraId + ".site",
          }),
          400,
        );
        return;
      }
      if (placement.site_id === site) {
        await fulfillJson(route, {
          success: true,
          camera_id: cameraId,
          site,
          message: `Camera '${cameraId}' site updated`,
          config_version: this.state.sitesVersion,
          etag: this.state.sitesEtag,
          restart_required: false,
        });
        return;
      }
      if (placement.state === "active") {
        await fulfillJson(
          route,
          structuredError(
            "placement_conflict",
            "Camera has an active placement lease",
            {
              camera_id: cameraId,
              node_id: placement.node_id,
              epoch: placement.epoch,
            },
          ),
          409,
        );
        return;
      }
      placement.site_id = site;
      this.state.sitesVersion += 1;
      this.state.sitesEtag = `"sites-v${this.state.sitesVersion}"`;
      await fulfillJson(
        route,
        {
          success: true,
          camera_id: cameraId,
          site,
          message: `Camera '${cameraId}' site updated`,
          config_version: this.state.sitesVersion,
          etag: this.state.sitesEtag,
          restart_required: false,
        },
        200,
        {
          ETag: this.state.sitesEtag,
          "X-Config-Version": String(this.state.sitesVersion),
        },
      );
      return;
    }
    await route.fallback();
  }
}
