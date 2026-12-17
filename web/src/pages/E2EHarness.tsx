import { TrackingDetails } from "@/components/overlay/detail/TrackingDetails";
import { DetailStreamProvider } from "@/context/detail-stream-context";
import type { Event } from "@/types/event";

const HARNESS_EVENT = {
  id: "e2e-tracking-config",
  label: "car",
  sub_label: null,
  camera: "front_door",
  start_time: 1780673409.365581,
  end_time: 1780673454.365581,
  false_positive: false,
  zones: [],
  thumbnail: null,
  has_clip: true,
  has_snapshot: true,
  retain_indefinitely: false,
  plus_id: null,
  model_hash: "def456",
  detector_type: "cpu",
  model_type: "ssd",
  data: {
    top_score: 0.87,
    score: 0.87,
    region: [0.3, 0.2, 0.9, 0.7],
    box: [0.35, 0.25, 0.85, 0.65],
    area: 0.2,
    ratio: 1.25,
    type: "object",
    path_data: [],
  },
} as unknown as Event;

export default function E2EHarness() {
  return (
    <div className="size-full">
      <DetailStreamProvider
        isDetailMode={true}
        currentTime={HARNESS_EVENT.start_time ?? 0}
        camera={HARNESS_EVENT.camera}
        initialSelectedObjectIds={[HARNESS_EVENT.id]}
      >
        <TrackingDetails className="size-full" event={HARNESS_EVENT} />
      </DetailStreamProvider>
    </div>
  );
}
