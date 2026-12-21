// Camera Wizard Types
export const CAMERA_BRANDS = [
  {
    value: "dahua" as const,
    label: "Dahua / Amcrest / EmpireTech",
    template:
      "rtsp://{username}:{password}@{host}:554/cam/realmonitor?channel=1&subtype=0",
    exampleUrl:
      "rtsp://admin:password@192.168.1.100:554/cam/realmonitor?channel=1&subtype=0",
    dynamicTemplates: undefined,
  },
  {
    value: "hikvision" as const,
    label: "Hikvision / Uniview / Annke",
    template: "rtsp://{username}:{password}@{host}:554/Streaming/Channels/101",
    exampleUrl:
      "rtsp://admin:password@192.168.1.100:554/Streaming/Channels/101",
    dynamicTemplates: undefined,
  },
  {
    value: "ubiquiti" as const,
    label: "Ubiquiti",
    template: "rtsp://{username}:{password}@{host}:554/live/ch0",
    exampleUrl: "rtsp://ubnt:password@192.168.1.100:554/live/ch0",
    dynamicTemplates: undefined,
  },
  {
    value: "reolink" as const,
    label: "Reolink",
    template: "dynamic",
    dynamicTemplates: {
      "http-flv":
        "http://{host}/flv?port=1935&app=bcs&stream=channel0_main.bcs&user={username}&password={password}",
      rtsp: "rtsp://{username}:{password}@{host}:554/Preview_01_main",
    },
    exampleUrl:
      "http://192.168.1.100/flv?port=1935&app=bcs&stream=channel0_main.bcs&user=admin&password=password or rtsp://admin:password@192.168.1.100:554/Preview_01_main",
  },
  {
    value: "axis" as const,
    label: "Axis",
    template: "rtsp://{username}:{password}@{host}:554/axis-media/media.amp",
    exampleUrl: "rtsp://root:password@192.168.1.100:554/axis-media/media.amp",
    dynamicTemplates: undefined,
  },
  {
    value: "tplink" as const,
    label: "TP-Link",
    template: "rtsp://{username}:{password}@{host}:554/stream1",
    exampleUrl: "rtsp://admin:password@192.168.1.100:554/stream1",
    dynamicTemplates: undefined,
  },
  {
    value: "foscam" as const,
    label: "Foscam",
    template: "rtsp://{username}:{password}@{host}:88/videoMain",
    exampleUrl: "rtsp://admin:password@192.168.1.100:88/videoMain",
    dynamicTemplates: undefined,
  },
  {
    value: "other" as const,
    label: "Other",
    template: "",
    exampleUrl: "rtsp://username:password@host:port/path",
    dynamicTemplates: undefined,
  },
] as const;

export const CAMERA_BRAND_VALUES = CAMERA_BRANDS.map(
  (brand) => brand.value,
) as unknown as [
  (typeof CAMERA_BRANDS)[number]["value"],
  ...(typeof CAMERA_BRANDS)[number]["value"][],
];

export type CameraBrand = (typeof CAMERA_BRANDS)[number]["value"];

export type StreamRole = "detect" | "record" | "record_sub" | "audio";

export type StreamConfig = {
  id: string;
  url: string;
  roles: StreamRole[];
  resolution?: string;
  quality?: string;
  testResult?: TestResult;
  userTested?: boolean;
  useFfmpeg?: boolean;
  restream?: boolean;
};

export type TestResult = {
  success: boolean;
  snapshot?: string; // base64 image
  resolution?: string;
  videoCodec?: string;
  audioCodec?: string;
  fps?: number;
  error?: string;
};

export type CandidateTestMap = Record<
  string,
  TestResult | { success: false; error: string }
>;

export type CameraSourceType =
  "network" | "local_video" | "phone" | "local_device" | "brand";

export type LocalCameraMode = "device" | "browser";

export type LocalCameraDevice = {
  path: string;
  name: string;
  available: boolean;
  readable: boolean;
  capture: boolean;
  error?: string | null;
  width?: number | null;
  height?: number | null;
  fps?: number | null;
  pixel_format?: string | null;
  codec?: string | null;
  formats: string[];
};

export type LocalCameraDevicesResponse = {
  devices: LocalCameraDevice[];
  sysfs_available: boolean;
};

export type LocalCameraProbeResponse = {
  success: boolean;
  device?: LocalCameraDevice;
  code?: string;
  message?: string;
};

export type LocalCameraCreateRequest = {
  name: string;
  kind: LocalCameraMode;
  device?: string;
};

export type LocalCameraStatus = {
  camera: string;
  kind: LocalCameraMode;
  device?: string | null;
  version: number;
  configured: boolean;
  stream_configured: boolean;
  online: boolean;
  device_available?: boolean | null;
  last_publish_at: number;
  never_published: boolean;
  error?: string | null;
};

export type LocalCameraCreateResponse = {
  success: boolean;
  camera: LocalCameraStatus;
  device_token?: string;
  token_type?: string;
  expires_at?: number;
  publish_path?: string;
};

export type LocalCameraTokenResponse = {
  success: boolean;
  camera: LocalCameraStatus;
  device_token: string;
  token_type: string;
  expires_at: number;
  publish_path: string;
};

export type LocalCameraListResponse = {
  cameras: LocalCameraStatus[];
};

// Brand cloud account cameras (see the /api/brand_cameras endpoints)

/**
 * Sentinel the API returns instead of a saved credential. A field that still
 * holds it was not modified, so sending it back keeps the saved value. It must
 * never be rendered as a value.
 */
export const BRAND_SAVED_CREDENTIAL = "__FRIGATE_SAVED_CREDENTIAL__";

export type BrandCapability = "discovery" | "live_stream" | "event_clips";

export type BrandDiscoveryScope = "account" | "lan";

export type BrandCredentialKind =
  "username" | "password" | "token" | "host" | "region";

export type BrandCredentialField = {
  name: string;
  title: string;
  kind: BrandCredentialKind;
  required: boolean;
  secret?: boolean;
  description?: string;
};

export type BrandProviderInterface = {
  source: string;
  documentation: string;
  endpoints: string[];
  min_version: string | null;
};

export type BrandProviderConstraints = {
  supported_models: string[];
  required_firmware: string;
  network_requirements: string[];
  capability_gaps: string[];
  known_limitations: string[];
  stream_source_ttl_seconds: number | null;
};

export type BrandProvider = {
  id: string;
  display_name: string;
  capabilities: BrandCapability[];
  discovery_scope: BrandDiscoveryScope;
  credential_fields: BrandCredentialField[];
  interface: BrandProviderInterface;
  constraints: BrandProviderConstraints;
  unsupported_capabilities?: Partial<Record<BrandCapability, string>>;
};

export type BrandProvidersResponse = {
  providers: BrandProvider[];
};

export type BrandAccount = {
  id: string;
  provider: string;
  /** Saved fields hold the sentinel, empty fields are omitted. */
  credentials: Record<string, string>;
  cameras: string[];
};

export type BrandAccountsResponse = {
  accounts: BrandAccount[];
};

export type BrandAccountUpdateRequest = {
  provider: string;
  credentials: Record<string, string>;
};

export type BrandAccountUpdateResponse = {
  success: boolean;
  account: BrandAccount;
  refreshed_cameras: string[];
  failed_cameras: { camera: string; code: string; message: string }[];
};

export type BrandDiscoveredDevice = {
  device_id: string;
  name: string;
  online: boolean;
  available: boolean;
  bound_camera: string | null;
  constraint_message: string | null;
};

export type BrandDiscoveryResponse = {
  success: boolean;
  provider: string;
  scope: BrandDiscoveryScope;
  devices: BrandDiscoveredDevice[];
};

export type BrandCameraState = {
  camera: string;
  provider: string;
  account: string;
  device_id: string;
  device_name: string;
  stream_name: string;
  last_error: string | null;
  last_error_code: string | null;
  last_error_at: number | null;
};

export type BrandCameraCreateRequest = {
  name: string;
  account: string;
  device_id: string;
};

export type BrandCameraCreateResponse = {
  success: boolean;
  camera: BrandCameraState;
  restart_required: boolean;
  go2rtc_restarted: boolean;
};

export type BrandAccountMode = "new" | "existing";

export type LocalVideoSourceType = "file" | "directory";

export type LocalVideoFile = {
  name: string;
  path: string;
  size: number;
  modified_at: string;
};

export type LocalVideoDirectory = {
  name: string;
  path: string;
  video_count: number;
};

export type LocalVideoListResponse = {
  success: boolean;
  media_root: string;
  supported_extensions: string[];
  videos: LocalVideoFile[];
  directories: LocalVideoDirectory[];
};

export type LocalVideoVideoInfo = {
  codec?: string;
  width: number;
  height: number;
  fps?: number;
  duration?: number;
  pixel_format?: string;
};

export type LocalVideoAudioInfo = {
  has_audio: boolean;
  codec?: string | null;
  sample_rate?: number | null;
  channel_layout?: string | null;
  channels?: number | null;
};

export type LocalVideoContainerInfo = {
  format?: string;
  duration?: number;
  size?: number;
};

export type LocalVideoProbedFile = LocalVideoFile & {
  video: LocalVideoVideoInfo;
  audio: LocalVideoAudioInfo;
  container: LocalVideoContainerInfo;
};

export type LocalVideoProbeResponse = {
  success: boolean;
  path: string;
  source_type?: LocalVideoSourceType;
  directory?: LocalVideoDirectory;
  files?: LocalVideoProbedFile[];
  total_duration?: number;
  video: LocalVideoVideoInfo;
  audio?: LocalVideoAudioInfo;
  container?: LocalVideoContainerInfo;
};

export type LocalVideoCreateRequest = {
  name: string;
  path: string;
  friendly_name?: string;
};

export type LocalVideoCreateResponse = {
  success: boolean;
  name: string;
  path: string;
  source_type?: LocalVideoSourceType;
  file_count?: number;
  playlist?: string;
  loop_gap_seconds?: number;
  restart_required: boolean;
  message: string;
};

export type WizardFormData = {
  sourceType?: CameraSourceType;
  localVideoPath?: string;
  localVideoName?: string;
  localVideoSourceType?: LocalVideoSourceType;
  localVideoMetadata?: LocalVideoProbeResponse;
  localCameraMode?: LocalCameraMode;
  localCameraDevicePath?: string;
  localCameraDevice?: LocalCameraDevice;
  localCameraProbeError?: string | null;
  browserCameraResolution?: string;
  cameraName?: string;
  host?: string;
  username?: string;
  password?: string;
  brandTemplate?: CameraBrand;
  reolinkProtocol?: "http-flv" | "rtsp" | null; // null when detection failed
  customUrl?: string;
  streams?: StreamConfig[];
  probeMode?: boolean; // true for probe, false for manual
  onvifPort?: number;
  useDigestAuth?: boolean;
  probeResult?: OnvifProbeResponse;
  probeCandidates?: string[]; // candidate URLs from probe
  candidateTests?: CandidateTestMap; // test results for candidates
  hasBackchannel?: boolean; // true if camera supports backchannel audio
  appleCompatibility?: boolean; // camera level, covers both recording outputs
  onvif?: {
    enabled: boolean;
    host: string;
    port: number;
    user?: string;
    password?: string;
  };
  // brand cloud account camera
  brandProviderId?: string;
  brandAccountMode?: BrandAccountMode;
  brandAccountId?: string;
  brandCredentials?: Record<string, string>;
  brandDevices?: BrandDiscoveredDevice[];
  brandDeviceId?: string;
};

// API Response Types
export type FfprobeResponse = {
  return_code: number;
  stderr: string | string[];
  stdout: FfprobeData | string;
};

export type FfprobeData = {
  streams: FfprobeStream[];
};

export type FfprobeStream = {
  index?: number;
  codec_name?: string;
  codec_long_name?: string;
  codec_type?: "video" | "audio";
  profile?: string;
  width?: number;
  height?: number;
  pix_fmt?: string;
  level?: number;
  r_frame_rate?: string;
  avg_frame_rate?: string;
  sample_rate?: string;
  channels?: number;
  channel_layout?: string;
};

// Config API Types
export type CameraConfigData = {
  cameras: {
    [cameraName: string]: {
      enabled: boolean;
      friendly_name?: string;
      ffmpeg: {
        apple_compatibility?: boolean;
        inputs: {
          path: string;
          roles: string[];
          input_args?: string;
        }[];
      };
      detect?: {
        width: number;
        height: number;
      };
      live?: {
        streams: Record<string, string>;
      };
      onvif?: {
        host: string;
        port: number;
        user?: string;
        password?: string;
      };
    };
  };
  go2rtc?: {
    streams: {
      [streamName: string]: string[];
    };
  };
};

export type ConfigSetBody = {
  requires_restart: number;
  config_data: CameraConfigData;
  update_topic?: string;
};

export type OnvifRtspCandidate = {
  source: "GetStreamUri" | "pattern";
  profile_token?: string;
  uri: string;
};

export type OnvifProbeResponse = {
  success: boolean;
  host?: string;
  port?: number;
  manufacturer?: string;
  model?: string;
  firmware_version?: string;
  profiles_count?: number;
  ptz_supported?: boolean;
  pan_tilt_supported?: boolean;
  presets_count?: number;
  autotrack_supported?: boolean;
  move_status_supported?: boolean;
  rtsp_candidates?: OnvifRtspCandidate[];
  message?: string;
  detail?: string;
};

/**
 * Best-effort brand from a camera URL, so the wizard's brand-specific stream
 * warnings can run for cameras that were not created by the wizard.
 */
export function inferCameraBrand(url: string): CameraBrand | undefined {
  const lower = url.toLowerCase();

  if (lower.includes("app=bcs") || lower.includes("/preview_")) {
    return "reolink";
  }

  if (lower.includes("/cam/realmonitor")) {
    return "dahua";
  }

  if (lower.includes("/streaming/channels/")) {
    return "hikvision";
  }

  return undefined;
}
