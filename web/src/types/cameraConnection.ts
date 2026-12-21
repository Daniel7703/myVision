export type CameraConnectionSourceType =
  | "network"
  | "local_video_file"
  | "local_video_directory"
  | "device"
  | "browser"
  | "phone"
  | "brand"
  | "custom";

export type CameraConnectionInput = {
  path: string;
  roles: string[];
  restream: boolean;
  restream_name: string | null;
  editable: boolean;
};

export type CameraGo2rtcStream = {
  name: string;
  source_type: string;
  source: string[];
  shared: boolean;
  cameras: string[];
  editable: boolean;
};

export type CameraConnectionStatus = {
  configured: boolean;
  online: boolean | null;
  last_publish_at: number | null;
  never_published: boolean;
  error: string | null;
  paired?: boolean;
  pairing_active?: boolean;
  pairing_expires_at?: number | null;
};

export type CameraConnectionCapabilities = {
  edit_source: boolean;
  edit_binding?: boolean;
  read_only: boolean;
  credentials: boolean;
  clear_credential: boolean;
  manage_pairing: boolean;
  manage_publish: boolean;
  requires_restart: boolean;
};

export type CameraConnectionBrand = {
  provider: string;
  provider_name: string;
  account: string;
  device_id: string;
  device_name: string;
  stream_name: string;
  /** Masked by default, real values only from the raw endpoint. */
  credentials: Record<string, string>;
  last_error: string | null;
  last_error_code: string | null;
};

export type CameraConnectionDetail = {
  camera: string;
  source_type: CameraConnectionSourceType;
  upstream: string | null;
  inputs: CameraConnectionInput[];
  go2rtc_stream: CameraGo2rtcStream | null;
  webui_url: string | null;
  onvif_host: string | null;
  status: CameraConnectionStatus;
  capabilities: CameraConnectionCapabilities;
  brand?: CameraConnectionBrand | null;
};

export type CameraConnectionUpdateRequest = {
  /** Required for every source type except brand. */
  source?: string;
  input_index?: number;
  confirm_probe_failure?: boolean;
  clear_credential?: boolean;
  /** Brand binding change, the only editable upstream for a brand camera. */
  account?: string;
  device_id?: string;
};

export type CameraConnectionUpdateResponse = {
  success: boolean;
  applied: boolean;
  restart_required: boolean;
  warnings: string[];
  camera: CameraConnectionDetail;
  go2rtc_restarted?: boolean;
};

export type LocalVideoSourceUpdateResponse = {
  success: boolean;
  applied: boolean;
  source_type: "file" | "directory";
  source_path: string;
  playlist: string;
  restart_required: boolean;
  message?: string;
};
