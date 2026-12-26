/**
 * Frame privacy status as reported by GET /api/frame_privacy.
 *
 * The kinds mirror the transform registry, which is what the settings page
 * renders the kind select and the parameter inputs from. The camera entry
 * covers a running transform that needs a restart, a degraded surface and the
 * paths that never pass the transform stage.
 */

export const FRAME_PRIVACY_KINDS = [
  {
    name: "blur",
    description: "Gaussian blur over the selected pixels",
    available: true,
    requires_extra_runtime: false,
    params: [
      {
        name: "strength",
        minimum: 1,
        maximum: 100,
        default: 15,
        integer: false,
        description: "Blur sigma in pixels",
      },
    ],
  },
  {
    name: "pixelize",
    description: "Block pixelation over the selected pixels",
    available: true,
    requires_extra_runtime: false,
    params: [
      {
        name: "block_size",
        minimum: 2,
        maximum: 64,
        default: 16,
        integer: true,
        description: "Edge length of one pixel block in pixels",
      },
    ],
  },
  {
    name: "silhouette",
    description: "Solid fill over the selected pixels",
    available: true,
    requires_extra_runtime: false,
    params: [
      {
        name: "opacity",
        minimum: 0.1,
        maximum: 1,
        default: 1,
        integer: false,
        description: "Opacity of the solid fill, 1 is fully solid",
      },
    ],
  },
  {
    name: "depth_map",
    description: "Depth map based anonymization",
    available: false,
    requires_extra_runtime: true,
    params: [
      {
        name: "threshold",
        minimum: 0,
        maximum: 1,
        default: 0.5,
        integer: false,
        description: "Depth threshold used to select pixels",
      },
    ],
  },
];

export const FRAME_PRIVACY_UNTRANSFORMABLE_PATHS = [
  {
    path: "birdseye_latest_frame",
    reason:
      "the birdseye frame is composed in the output process from the raw camera frames and never passes the transform stage",
  },
  {
    path: "preview_recorder",
    reason:
      "the low frame rate preview recorder writes its own still frames and encodes the preview clips from them, so they never pass the transform stage",
  },
  {
    path: "event_thumbnail",
    reason:
      "the event thumbnail is made from the frame cached for the tracked object and stored with the event, so it never passes the transform stage",
  },
  {
    path: "review_thumbnail",
    reason:
      "the review thumbnail is written to disk by the review maintainer and served from stored media, so it never passes the transform stage",
  },
  {
    path: "recordings_snapshot",
    reason:
      "the snapshot is extracted from a stored recording file, so the endpoint never passes the transform stage",
  },
];

const FRONT_DOOR_SETTINGS = {
  enabled: true,
  kind: "blur",
  params: { strength: 15 },
  surfaces: {
    preview: true,
    export: true,
    share: true,
    vision_model_input: true,
  },
  extend_to_recording: false,
  extend_to_detection: false,
  max_fps: 10,
  regions: {
    mode: "full_frame",
    categories: [],
    padding: 0,
    no_region_fallback: "full_frame",
  },
  sources: {
    enabled: "camera",
    kind: "global",
    max_fps: "camera",
    "params.strength": "global",
    "surfaces.preview": "global",
    "surfaces.export": "global",
    "surfaces.share": "global",
    "surfaces.vision_model_input": "global",
    extend_to_recording: "global",
    extend_to_detection: "global",
    "regions.mode": "global",
    "regions.categories": "default",
    "regions.padding": "default",
    "regions.no_region_fallback": "default",
  },
};

// The saved settings differ from the running ones, so the camera reports a
// pending restart.
const FRONT_DOOR_SAVED = { ...FRONT_DOOR_SETTINGS, max_fps: 20 };

const GO2RTC_RESTREAM = {
  component: "go2rtc_restream",
  state: "untransformable",
  transformed: false,
  reason:
    "the restream is served by go2rtc and does not pass through in-process frame processing",
  scope: "none",
  on_demand: false,
  transformed_frames: 0,
  reused_frames: 0,
  skipped_frames: 0,
  transform_fps: 0,
  updated_at: null,
};

const SHARED_LINK = {
  component: "shared_link",
  state: "untransformable",
  transformed: false,
  reason:
    "a share delivers a link to the recording player, which is served from recordings and does not pass through in-process frame processing",
  scope: "none",
  on_demand: false,
  transformed_frames: 0,
  reused_frames: 0,
  skipped_frames: 0,
  transform_fps: 0,
  updated_at: null,
};

export const FRONT_DOOR_CAMERA = {
  settings: FRONT_DOOR_SETTINGS,
  saved: FRONT_DOOR_SAVED,
  restart_required: true,
  available_categories: ["face", "license_plate", "person"],
  unavailable_categories: [],
  surfaces: {
    preview: {
      selected: true,
      active: true,
      state: "degraded",
      transformed: false,
      components: [
        {
          component: "jsmpeg",
          state: "applied",
          transformed: true,
          reason: null,
          scope: "full_frame",
          on_demand: false,
          transformed_frames: 120,
          reused_frames: 30,
          skipped_frames: 4,
          transform_fps: 9.5,
          updated_at: 1760000000,
        },
        GO2RTC_RESTREAM,
      ],
    },
    export: {
      selected: true,
      active: true,
      state: "applied",
      transformed: true,
      components: [
        {
          component: "clip",
          state: "applied",
          transformed: true,
          reason: null,
          scope: "full_frame",
          on_demand: true,
          transformed_frames: 12,
          reused_frames: 0,
          skipped_frames: 0,
          transform_fps: 2,
          updated_at: 1760000000,
        },
      ],
    },
    share: {
      selected: true,
      active: true,
      state: "untransformable",
      transformed: false,
      components: [SHARED_LINK],
    },
    vision_model_input: {
      selected: true,
      active: true,
      state: "pending",
      transformed: false,
      components: [],
    },
  },
  extensions: {
    recording: {
      selected: false,
      active: false,
      state: "off",
      transformed: false,
      components: [],
    },
    detection_input: {
      selected: false,
      active: false,
      state: "off",
      transformed: false,
      components: [],
    },
  },
};

/** Build the payload of GET /api/frame_privacy for the given cameras. */
export function framePrivacyStatus(
  cameras: Record<string, unknown> = { front_door: FRONT_DOOR_CAMERA },
) {
  return {
    cameras,
    kinds: FRAME_PRIVACY_KINDS,
    untransformable_paths: FRAME_PRIVACY_UNTRANSFORMABLE_PATHS,
    generated_at: 1760000000,
  };
}
