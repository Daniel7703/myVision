// Types for the frame privacy status API (GET /api/frame_privacy)

/** One parameter declared by a transform kind. */
export type FramePrivacyParam = {
  name: string;
  minimum: number;
  maximum: number;
  default: number;
  integer: boolean;
  description: string;
};

/** One transform kind from the runtime registry. */
export type FramePrivacyKind = {
  name: string;
  description: string;
  available: boolean;
  requires_extra_runtime: boolean;
  params: FramePrivacyParam[];
};

/** One transform component reported for an output surface. */
export type FramePrivacyComponent = {
  component: string;
  state: string;
  transformed: boolean;
  reason: string | null;
  scope: string | null;
  on_demand: boolean;
  transformed_frames: number;
  reused_frames: number;
  skipped_frames: number;
  transform_fps: number;
  updated_at?: number | null;
};

/** One output surface or extension of a camera. */
export type FramePrivacySurface = {
  selected: boolean;
  active: boolean;
  state: string;
  transformed: boolean;
  components: FramePrivacyComponent[];
};

/** The running or saved settings of one camera. */
export type FramePrivacySettings = {
  enabled: boolean;
  kind: string;
  params: Record<string, number>;
  surfaces: Record<string, boolean>;
  extend_to_recording: boolean;
  extend_to_detection: boolean;
  max_fps: number;
  regions: {
    mode: string;
    categories: string[];
    padding: number;
    no_region_fallback: string;
  };
  sources: Record<string, string>;
};

/** The transform status of one camera. */
export type FramePrivacyCamera = {
  settings: FramePrivacySettings;
  saved?: FramePrivacySettings | null;
  restart_required?: boolean;
  available_categories?: string[];
  unavailable_categories?: string[];
  surfaces: Record<string, FramePrivacySurface>;
  extensions: Record<string, FramePrivacySurface>;
};

/** One path that never passes the transform stage. */
export type FramePrivacyUntransformablePath = {
  path: string;
  reason: string;
};

/** The payload of GET /api/frame_privacy. */
export type FramePrivacyStatus = {
  cameras: Record<string, FramePrivacyCamera>;
  kinds: FramePrivacyKind[];
  untransformable_paths: FramePrivacyUntransformablePath[];
  generated_at: number;
};
