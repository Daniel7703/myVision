import ReviewCard from "@/components/card/ReviewCard";
import axios from "axios";
import ReviewFilterGroup from "@/components/filter/ReviewFilterGroup";
import DebugReplayDialog from "@/components/overlay/DebugReplayDialog";
import ExportDialog from "@/components/overlay/ExportDialog";
import ActionsDropdown from "@/components/overlay/ActionsDropdown";
import PreviewPlayer from "@/components/player/PreviewPlayer";
import { PreviewController } from "@/components/player/PreviewController";
import { DynamicVideoController } from "@/components/player/dynamic/DynamicVideoController";
import DynamicVideoPlayer from "@/components/player/dynamic/DynamicVideoPlayer";
import TargetSelectionLayer, {
  type SelectionResult,
} from "@/components/overlay/TargetSelectionLayer";
import TargetCaptureDialog from "@/components/trackedTargets/TargetCaptureDialog";
import QualitySelector from "@/components/player/QualitySelector";
import MotionReviewTimeline from "@/components/timeline/MotionReviewTimeline";
import DetailStream from "@/components/timeline/DetailStream";
import { Button } from "@/components/ui/button";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { usePersistence } from "@/hooks/use-persistence";
import { useUserPersistence } from "@/hooks/use-user-persistence";
import { useResizeObserver } from "@/hooks/resize-observer";
import { DEFAULT_DRAWER_FEATURES, ExportMode } from "@/types/filter";
import { FrigateConfig } from "@/types/frigateConfig";
import { Preview } from "@/types/preview";
import {
  TrackedTargetCandidateFrame,
  TrackedTargetCandidatesResponse,
  TrackedTargetHost,
  TrackedTargetKind,
} from "@/types/trackedTarget";
import {
  MotionData,
  RecordingsSummary,
  REVIEW_PADDING,
  ReviewFilter,
  ReviewSegment,
  ReviewSummary,
  ZoomLevel,
} from "@/types/review";
import {
  MANUAL_SELECTION_PADDING,
  boxesMatch,
  evaluateCaptureQuality,
  expandSelectionBox,
  measureCropQuality,
  selectionPadding,
  type TargetCaptureQuality,
} from "@/utils/targetQuality";
import { findChunkIndex, getChunkedTimeDay } from "@/utils/timelineUtil";
import { getReviewCameras } from "@/utils/cameraUtil";
import {
  MutableRefObject,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  isDesktop,
  isMobile,
  isMobileOnly,
  isTablet,
} from "react-device-detect";
import { IoMdArrowRoundBack } from "react-icons/io";
import { useLocation, useNavigate } from "react-router-dom";
import { Toaster } from "@/components/ui/sonner";
import { useIsAdmin } from "@/hooks/use-is-admin";
import useSWR from "swr";
import { TimeRange, TimelineType } from "@/types/timeline";
import MobileCameraDrawer from "@/components/overlay/MobileCameraDrawer";
import MobileTimelineDrawer from "@/components/overlay/MobileTimelineDrawer";
import MobileReviewSettingsDrawer from "@/components/overlay/MobileReviewSettingsDrawer";
import Logo from "@/components/Logo";
import { Skeleton } from "@/components/ui/skeleton";
import { FaVideo } from "react-icons/fa";
import { VideoResolutionType } from "@/types/live";
import {
  ASPECT_VERTICAL_LAYOUT,
  ASPECT_WIDE_LAYOUT,
  AutoQualityReason,
  PlaybackQuality,
  RecordingCoverage,
  RecordingSegment,
  RecordingStartingPoint,
} from "@/types/record";
import { isCodecFamilySupported } from "@/utils/codecSupport";
import { cn } from "@/lib/utils";
import { useFullscreen } from "@/hooks/use-fullscreen";
import { useTimezone } from "@/hooks/use-date-utils";
import { useTimelineZoom } from "@/hooks/use-timeline-zoom";
import SummaryTimeline from "@/components/timeline/SummaryTimeline";
import { useTranslation } from "react-i18next";
import { useTimelineUtils } from "@/hooks/use-timeline-utils";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { CameraNameLabel } from "@/components/camera/FriendlyNameLabel";
import { useAllowedCameras } from "@/hooks/use-allowed-cameras";
import { DetailStreamProvider } from "@/context/detail-stream-context";
import {
  GenAISummaryDialog,
  GenAISummaryChip,
} from "@/components/overlay/chip/GenAISummaryChip";
import {
  FastTriageDialog,
  FastTriageSummaryChip,
} from "@/components/overlay/chip/FastTriageChip";
import ShareTimestampDialog from "@/components/overlay/ShareTimestampDialog";
import { shareOrCopy } from "@/utils/browserUtil";
import { createRecordingReviewUrl } from "@/utils/recordingReviewUrl";
import type { ReviewSessionUpdate } from "@/utils/reviewSessionState";

const DATA_REFRESH_TIME = 600000; // 10 minutes

function waitForPausedFrame(video: HTMLVideoElement): Promise<void> {
  if (!video.seeking && video.readyState >= 2) {
    return Promise.resolve();
  }

  return new Promise((resolve) => {
    const finish = () => {
      window.clearTimeout(timeout);
      video.removeEventListener("seeked", onReady);
      video.removeEventListener("loadeddata", onReady);
      resolve();
    };

    const onReady = () => {
      if (!video.seeking && video.readyState >= 2) {
        finish();
      }
    };

    const timeout = window.setTimeout(finish, 3000);

    video.addEventListener("seeked", onReady);
    video.addEventListener("loadeddata", onReady);
  });
}

function loadImage(url: string): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const image = new Image();
    image.onload = () => resolve(image);
    image.onerror = reject;
    image.src = url;
  });
}

async function cropImageToFile(
  image: HTMLImageElement,
  frameWidth: number,
  frameHeight: number,
  box: [number, number, number, number],
): Promise<File | null> {
  const naturalWidth = image.naturalWidth || frameWidth;
  const naturalHeight = image.naturalHeight || frameHeight;
  const scaleX = naturalWidth / frameWidth;
  const scaleY = naturalHeight / frameHeight;
  const x1 = Math.min(Math.max(Math.round(box[0] * scaleX), 0), naturalWidth);
  const y1 = Math.min(Math.max(Math.round(box[1] * scaleY), 0), naturalHeight);
  const x2 = Math.min(Math.max(Math.round(box[2] * scaleX), x1), naturalWidth);
  const y2 = Math.min(Math.max(Math.round(box[3] * scaleY), y1), naturalHeight);
  const width = Math.max(x2 - x1, 1);
  const height = Math.max(y2 - y1, 1);
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const context = canvas.getContext("2d");

  if (!context) {
    return null;
  }

  context.drawImage(image, x1, y1, width, height, 0, 0, width, height);

  const blob = await new Promise<Blob | null>((resolve) =>
    canvas.toBlob(resolve, "image/jpeg", 0.95),
  );

  if (!blob) {
    return null;
  }

  return new File([blob], `target-${Date.now()}.jpg`, {
    type: "image/jpeg",
  });
}

type SelectionFrame = {
  url: string;
  width: number;
  height: number;
  streamType: string;
  frameTime: number;
};

type RecordingViewProps = {
  startCamera: string;
  startTime: number;
  reviewItems?: ReviewSegment[];
  reviewSummary?: ReviewSummary;
  timeRange: TimeRange;
  allCameras: string[];
  allPreviews?: Preview[];
  filter?: ReviewFilter;
  updateFilter: (newFilter: ReviewFilter) => void;
  refreshData?: () => void;
  onMotionSearch?: (camera: string) => void;
  initialSelectTarget?: boolean;
  initialTimelineType?: TimelineType;
  initialPlaying?: boolean;
  initialReviewId?: string;
  navigationSource?: RecordingStartingPoint["navigationSource"];
  onSessionUpdate?: (update: ReviewSessionUpdate, syncUrl?: boolean) => void;
};
export function RecordingView({
  startCamera,
  startTime,
  reviewItems,
  reviewSummary,
  timeRange,
  allCameras,
  allPreviews,
  filter,
  updateFilter,
  refreshData,
  onMotionSearch,
  initialSelectTarget,
  initialTimelineType,
  initialPlaying,
  initialReviewId,
  navigationSource,
  onSessionUpdate,
}: RecordingViewProps) {
  const { t } = useTranslation(["views/events", "components/dialog"]);
  const { data: config } = useSWR<FrigateConfig>("config");
  const isAdmin = useIsAdmin();
  const navigate = useNavigate();
  const location = useLocation();
  const contentRef = useRef<HTMLDivElement | null>(null);

  // recordings summary

  const timezone = useTimezone(config);

  const allowedCameras = useAllowedCameras();
  const reviewCameraSet = useMemo(
    () => new Set(getReviewCameras(config, allowedCameras)),
    [allowedCameras, config],
  );
  const effectiveCameras = useMemo(
    () => allCameras.filter((camera) => reviewCameraSet.has(camera)),
    [allCameras, reviewCameraSet],
  );
  const [mainCamera, setMainCamera] = useState(startCamera);

  useEffect(() => {
    if (!config?.cameras) {
      return;
    }

    if (effectiveCameras.length === 0) {
      if (mainCamera !== "") {
        setMainCamera("");
      }
      return;
    }

    if (!effectiveCameras.includes(mainCamera)) {
      setMainCamera(effectiveCameras[0]);
    }
  }, [config?.cameras, effectiveCameras, mainCamera]);

  const { data: recordingsSummary } = useSWR<RecordingsSummary>([
    "recordings/summary",
    {
      timezone: timezone,
      cameras: mainCamera ?? null,
    },
  ]);

  // feeds the quality selector's per-stream subtitles
  const { data: coverage } = useSWR<RecordingCoverage>([
    `${mainCamera}/recordings/coverage`,
    {
      before: timeRange.before,
      after: timeRange.after,
    },
  ]);

  // controller state

  const mainControllerRef = useRef<DynamicVideoController | null>(null);
  const mainLayoutRef = useRef<HTMLDivElement | null>(null);

  const [selectingTarget, setSelectingTarget] = useState(false);
  const [selectionFrame, setSelectionFrame] = useState<SelectionFrame | null>(
    null,
  );
  const [selectionLoading, setSelectionLoading] = useState(false);
  const [selectionError, setSelectionError] = useState<string | null>(null);
  const selectionImageRef = useRef<HTMLImageElement | null>(null);
  const selectionFrameUrlRef = useRef<string | null>(null);
  const selectionRequestRef = useRef(0);
  const [captureOpen, setCaptureOpen] = useState(false);
  const [captureFile, setCaptureFile] = useState<File | null>(null);
  const [capturePreview, setCapturePreview] = useState<string | null>(null);
  const [captureKind, setCaptureKind] = useState<TrackedTargetKind | null>(
    null,
  );
  const [captureHost, setCaptureHost] = useState<TrackedTargetHost | null>(
    null,
  );
  const [captureQuality, setCaptureQuality] =
    useState<TargetCaptureQuality | null>(null);
  const [captureFramesInsufficient, setCaptureFramesInsufficient] =
    useState(false);
  const [selectionFrames, setSelectionFrames] = useState<
    TrackedTargetCandidateFrame[]
  >([]);
  const [activeFrameIndex, setActiveFrameIndex] = useState(0);
  const [selectionPauseTime, setSelectionPauseTime] = useState<number | null>(
    null,
  );
  const [framesInsufficient, setFramesInsufficient] = useState(false);
  const [selectionUnavailableTypes, setSelectionUnavailableTypes] = useState<
    TrackedTargetKind[]
  >([]);
  const activeSelectionFrame = selectionFrames[activeFrameIndex] ?? null;
  const selectionCandidates = activeSelectionFrame?.candidates ?? [];

  const faceMinArea =
    config?.cameras[mainCamera ?? ""]?.face_recognition?.min_area ??
    config?.face_recognition?.min_area ??
    750;
  const plateMinArea =
    config?.cameras[mainCamera ?? ""]?.lpr?.min_area ??
    config?.lpr?.min_area ??
    1000;

  const resetSelection = useCallback(() => {
    selectionRequestRef.current += 1;

    if (selectionFrameUrlRef.current) {
      URL.revokeObjectURL(selectionFrameUrlRef.current);
      selectionFrameUrlRef.current = null;
    }

    selectionImageRef.current = null;
    setSelectionFrame(null);
    setSelectionFrames([]);
    setSelectionUnavailableTypes([]);
    setCaptureHost(null);
    setActiveFrameIndex(0);
    setSelectionPauseTime(null);
    setFramesInsufficient(false);
    setSelectionError(null);
    setSelectionLoading(false);
  }, []);

  const openCapture = useCallback(
    (
      file: File,
      kind: TrackedTargetKind | null,
      quality: TargetCaptureQuality,
      framesInsufficient: boolean = false,
    ) => {
      setCaptureFile(file);
      setCapturePreview((current) => {
        if (current) {
          URL.revokeObjectURL(current);
        }
        return URL.createObjectURL(file);
      });
      setCaptureKind(kind);
      setCaptureQuality(quality);
      setCaptureFramesInsufficient(framesInsufficient);
      setCaptureOpen(true);
    },
    [],
  );

  const handleSelectTarget = useCallback(async () => {
    const video = mainLayoutRef.current?.querySelector(
      "video",
    ) as HTMLVideoElement | null;
    const controller = mainControllerRef.current;

    if (controller) {
      controller.pause();
    } else {
      video?.pause();
    }

    const requestId = selectionRequestRef.current + 1;
    selectionRequestRef.current = requestId;
    setSelectionFrames([]);
    setSelectionUnavailableTypes([]);
    setActiveFrameIndex(0);
    setCaptureHost(null);
    setFramesInsufficient(false);
    setSelectionError(null);
    setSelectionLoading(true);
    setSelectingTarget(true);

    if (!video) {
      setSelectionLoading(false);
      setSelectionError(
        t("capture.candidate_frame_failed", { ns: "views/trackedTargets" }),
      );
      return;
    }

    await waitForPausedFrame(video);

    if (selectionRequestRef.current !== requestId) {
      return;
    }

    if (!video.videoWidth || !video.videoHeight) {
      setSelectionLoading(false);
      setSelectionError(
        t("capture.candidate_frame_failed", { ns: "views/trackedTargets" }),
      );
      return;
    }

    const frameTime = controller?.getProgress(video.currentTime) ?? startTime;

    if (!Number.isFinite(frameTime) || frameTime <= 0) {
      setSelectionLoading(false);
      setSelectionError(
        t("capture.candidate_frame_failed", { ns: "views/trackedTargets" }),
      );
      return;
    }

    setSelectionPauseTime(frameTime);

    // Freeze the visible player frame immediately. The recording snapshot
    // replaces it once the main-stream still is available.
    try {
      const canvas = document.createElement("canvas");
      canvas.width = video.videoWidth;
      canvas.height = video.videoHeight;
      const context = canvas.getContext("2d");

      if (!context) {
        throw new Error("Canvas unavailable");
      }

      context.drawImage(video, 0, 0, canvas.width, canvas.height);
      const fallback = await loadImage(canvas.toDataURL("image/jpeg", 0.92));

      if (selectionRequestRef.current !== requestId) {
        return;
      }

      selectionImageRef.current = fallback;
      setSelectionFrame({
        url: fallback.src,
        width: video.videoWidth,
        height: video.videoHeight,
        streamType: "unknown",
        frameTime,
      });
    } catch {
      // Continue with the recording snapshot path below.
    }

    try {
      const response = await axios.get<TrackedTargetCandidatesResponse>(
        `${encodeURIComponent(mainCamera ?? "")}/recordings/${frameTime}/target_candidates`,
        { params: { window: 0.5, max_frames: 5 } },
      );

      if (selectionRequestRef.current !== requestId) {
        return;
      }

      const data = response.data;
      const frames = data.frames ?? [];
      const unavailable = data.unavailable_types ?? [];

      setSelectionFrames(frames);
      setSelectionUnavailableTypes(unavailable);
      setActiveFrameIndex(0);

      const allFramesBelowGate =
        frames.length > 0 &&
        frames.some((entry) => entry.candidates.length > 0) &&
        frames.every(
          (entry) =>
            entry.candidates.length === 0 ||
            entry.candidates.every(
              (candidate) =>
                evaluateCaptureQuality({
                  kind: candidate.kind,
                  width: candidate.crop_width,
                  height: candidate.crop_height,
                  sharpness: candidate.sharpness,
                  minArea:
                    candidate.kind === "face" ? faceMinArea : plateMinArea,
                }).status !== "ok",
            ),
        );

      setFramesInsufficient(allFramesBelowGate);

      if (allFramesBelowGate) {
        setSelectionError(
          t("capture.frames_insufficient", { ns: "views/trackedTargets" }),
        );
      }

      try {
        const snapshot = await axios.get(
          `${encodeURIComponent(mainCamera ?? "")}/recordings/${frameTime}/snapshot.jpg`,
          { responseType: "blob" },
        );

        if (selectionRequestRef.current !== requestId) {
          return;
        }

        const url = URL.createObjectURL(snapshot.data);
        const image = await loadImage(url);

        if (selectionRequestRef.current !== requestId) {
          URL.revokeObjectURL(url);
          return;
        }

        if (selectionFrameUrlRef.current) {
          URL.revokeObjectURL(selectionFrameUrlRef.current);
        }

        selectionFrameUrlRef.current = url;
        selectionImageRef.current = image;
        setSelectionFrame({
          url,
          width: data.width || image.naturalWidth,
          height: data.height || image.naturalHeight,
          streamType: data.stream_type ?? "main",
          frameTime,
        });
      } catch {
        if (selectionRequestRef.current !== requestId) {
          return;
        }

        // Keep the player frame as the background but map candidate boxes
        // with the source dimensions returned by the detection endpoint.
        setSelectionError(
          t("capture.candidate_frame_failed", { ns: "views/trackedTargets" }),
        );
        setSelectionFrame((current) =>
          current
            ? {
                ...current,
                width: data.width || current.width,
                height: data.height || current.height,
                streamType: data.stream_type ?? current.streamType,
              }
            : current,
        );
      }
    } catch (error) {
      if (selectionRequestRef.current !== requestId) {
        return;
      }

      const timedOut =
        axios.isAxiosError(error) && error.response?.status === 503;
      setSelectionError(
        t(
          timedOut ? "capture.candidates_timeout" : "capture.candidates_failed",
          {
            ns: "views/trackedTargets",
          },
        ),
      );
    } finally {
      if (selectionRequestRef.current === requestId) {
        setSelectionLoading(false);
      }
    }
  }, [faceMinArea, mainCamera, plateMinArea, startTime, t]);

  const handleTargetSelected = useCallback(
    async (selection: SelectionResult) => {
      const frame = selectionFrame;
      const image = selectionImageRef.current;

      setSelectingTarget(false);

      if (!frame || !image) {
        return;
      }

      const candidate = selection.candidate;
      const kind = candidate?.kind ?? null;
      setCaptureHost(candidate?.host ?? null);
      const box = expandSelectionBox(
        selection.box,
        kind ? selectionPadding(kind) : MANUAL_SELECTION_PADDING,
        frame.width,
        frame.height,
      );
      const file = await cropImageToFile(image, frame.width, frame.height, box);

      if (!file) {
        setSelectionError(
          t("capture.candidates_failed", { ns: "views/trackedTargets" }),
        );
        return;
      }

      let quality: TargetCaptureQuality;

      if (candidate && boxesMatch(selection.box, candidate.box)) {
        quality = {
          cropWidth: candidate.crop_width,
          cropHeight: candidate.crop_height,
          sharpness: candidate.sharpness,
          confidence: candidate.confidence,
          source: "candidate",
        };
      } else {
        const measured = await measureCropQuality(image, box);
        quality = {
          cropWidth: measured.width,
          cropHeight: measured.height,
          sharpness: measured.sharpness,
          confidence: candidate?.confidence ?? null,
          source: candidate ? "candidate" : "manual",
        };
      }

      openCapture(file, kind, quality, framesInsufficient);
    },
    [framesInsufficient, openCapture, selectionFrame, t],
  );

  const handleSelectFrame = useCallback(
    async (index: number) => {
      const frame = selectionFrames[index];

      if (!frame || index === activeFrameIndex) {
        return;
      }

      const requestId = selectionRequestRef.current;
      setActiveFrameIndex(index);
      setSelectionError(null);
      setSelectionLoading(true);

      try {
        const snapshot = await axios.get(
          `${encodeURIComponent(mainCamera ?? "")}/recordings/${frame.frame_time}/snapshot.jpg`,
          { responseType: "blob" },
        );

        if (selectionRequestRef.current !== requestId) {
          return;
        }

        const url = URL.createObjectURL(snapshot.data);
        const image = await loadImage(url);

        if (selectionRequestRef.current !== requestId) {
          URL.revokeObjectURL(url);
          return;
        }

        if (selectionFrameUrlRef.current) {
          URL.revokeObjectURL(selectionFrameUrlRef.current);
        }

        selectionFrameUrlRef.current = url;
        selectionImageRef.current = image;
        setSelectionFrame({
          url,
          width: frame.width || image.naturalWidth,
          height: frame.height || image.naturalHeight,
          streamType: frame.stream_type ?? "main",
          frameTime: frame.frame_time,
        });
      } catch {
        if (selectionRequestRef.current !== requestId) {
          return;
        }

        setSelectionError(
          t("capture.candidate_frame_failed", { ns: "views/trackedTargets" }),
        );
      } finally {
        if (selectionRequestRef.current === requestId) {
          setSelectionLoading(false);
        }
      }
    },
    [activeFrameIndex, mainCamera, selectionFrames, t],
  );

  const handleCancelTargetSelection = useCallback(() => {
    setSelectingTarget(false);
    resetSelection();
  }, [resetSelection]);

  // Grid entry point: the recording opens paused with the crop overlay armed as
  // soon as a decoded frame is available.
  useEffect(() => {
    if (!initialSelectTarget) {
      return;
    }

    const interval = window.setInterval(() => {
      const video = mainLayoutRef.current?.querySelector(
        "video",
      ) as HTMLVideoElement | null;

      if (!video || video.videoWidth === 0 || video.readyState < 2) {
        return;
      }

      window.clearInterval(interval);
      void handleSelectTarget();
    }, 300);

    const timeout = window.setTimeout(() => {
      window.clearInterval(interval);
    }, 15000);

    return () => {
      window.clearInterval(interval);
      window.clearTimeout(timeout);
    };
  }, [handleSelectTarget, initialSelectTarget]);

  const handleCaptureOpenChange = useCallback(
    (open: boolean) => {
      setCaptureOpen(open);

      if (!open) {
        setCaptureFile(null);
        setCaptureKind(null);
        setCaptureHost(null);
        setCaptureQuality(null);
        setCaptureFramesInsufficient(false);
        setCapturePreview((current) => {
          if (current) {
            URL.revokeObjectURL(current);
          }
          return null;
        });
        resetSelection();
      }
    },
    [resetSelection],
  );
  const cameraLayoutRef = useRef<HTMLDivElement | null>(null);
  const previewRowRef = useRef<HTMLDivElement | null>(null);
  const previewRefs = useRef<{ [camera: string]: PreviewController }>({});

  const [playbackStart, setPlaybackStart] = useState(
    startTime >= timeRange.after && startTime <= timeRange.before
      ? startTime
      : timeRange.before - 60,
  );

  const mainCameraReviewItems = useMemo(
    () => reviewItems?.filter((cam) => cam.camera == mainCamera) ?? [],
    [reviewItems, mainCamera],
  );

  // timeline

  const [savedTimelineType, setSavedTimelineType] =
    useUserPersistence<TimelineType>("recordingTimelineType");
  const [timelineType, setTimelineTypeState] = useState<TimelineType>(
    initialTimelineType ?? savedTimelineType ?? "timeline",
  );
  const selectedReviewIdRef = useRef<string | undefined>(initialReviewId);
  const [selectedReviewId, setSelectedReviewId] = useState<string | undefined>(
    initialReviewId,
  );
  const currentTimeRef = useRef<number>(startTime);
  const manualSeekGuardRef = useRef<{
    target: number;
    play: boolean;
  } | null>(null);

  const setTimelineType = useCallback(
    (value: TimelineType, _replace?: boolean) => {
      setTimelineTypeState(value);
      setSavedTimelineType(value);
      onSessionUpdate?.({ timelineType: value }, true);
    },
    [setSavedTimelineType, onSessionUpdate],
  );

  const chunkedTimeRange = useMemo(
    () => getChunkedTimeDay(timeRange),
    [timeRange],
  );
  const [selectedRangeIdx, setSelectedRangeIdx] = useState(
    findChunkIndex(chunkedTimeRange, startTime),
  );
  const currentTimeRange = useMemo<TimeRange>(
    () =>
      chunkedTimeRange[selectedRangeIdx] ??
      chunkedTimeRange[chunkedTimeRange.length - 1],
    [selectedRangeIdx, chunkedTimeRange],
  );

  const reviewFilterList = useMemo(() => {
    const uniqueLabels = new Set<string>();

    reviewItems?.forEach((rev) => {
      rev.data.objects.forEach((obj) =>
        uniqueLabels.add(obj.replace("-verified", "")),
      );
      rev.data.audio.forEach((aud) => uniqueLabels.add(aud));
    });

    const uniqueZones = new Set<string>();

    reviewItems?.forEach((rev) => {
      rev.data.zones.forEach((zone) => uniqueZones.add(zone));
    });

    return { labels: [...uniqueLabels], zones: [...uniqueZones] };
  }, [reviewItems]);

  // export

  const [exportMode, setExportMode] = useState<ExportMode>("none");
  const [exportRange, setExportRange] = useState<TimeRange>();
  const [showExportPreview, setShowExportPreview] = useState(false);

  // debug replay

  const [debugReplayMode, setDebugReplayMode] = useState<ExportMode>("none");
  const [debugReplayRange, setDebugReplayRange] = useState<TimeRange>();

  // while the range handles are up the player has to stay put: the
  // timeline auto-scrolls to follow the playhead once the interaction
  // timeout lapses, yanking the view out from under the drag
  const selectingRange =
    exportMode == "timeline" ||
    exportMode == "timeline_multi" ||
    debugReplayMode == "timeline";
  const [shareTimestampOpen, setShareTimestampOpen] = useState(false);
  const [shareTimestampAtOpen, setShareTimestampAtOpen] = useState(
    Math.floor(startTime),
  );
  const [shareTimestampOption, setShareTimestampOption] = useState<
    "current" | "custom"
  >("current");
  const [customShareTimestamp, setCustomShareTimestamp] = useState(
    Math.floor(startTime),
  );

  // move to next clip

  const onClipEnded = useCallback(() => {
    if (!mainControllerRef.current) {
      return;
    }

    if (selectedRangeIdx < chunkedTimeRange.length - 1) {
      setSelectedRangeIdx(selectedRangeIdx + 1);
    }
  }, [selectedRangeIdx, chunkedTimeRange]);

  // visibility tracking for refreshing stale data

  const lastVisibilityTime = useRef<number>(Date.now());

  useEffect(() => {
    const handleVisibilityChange = () => {
      if (document.visibilityState === "visible") {
        const now = Date.now();
        const timeSinceLastVisible = now - lastVisibilityTime.current;

        // Only refresh if user was away for a while
        // and the video is not currently playing
        if (
          timeSinceLastVisible >= DATA_REFRESH_TIME &&
          refreshData &&
          mainControllerRef.current &&
          !mainControllerRef.current.isPlaying()
        ) {
          refreshData();
        }

        lastVisibilityTime.current = now;
      } else {
        lastVisibilityTime.current = Date.now();
      }
    };

    document.addEventListener("visibilitychange", handleVisibilityChange);

    return () => {
      document.removeEventListener("visibilitychange", handleVisibilityChange);
    };
  }, [refreshData]);

  // scrubbing and timeline state

  const [scrubbing, setScrubbing] = useState(false);
  const [currentTime, setCurrentTime] = useState<number>(startTime);
  const [playerTime, setPlayerTime] = useState(startTime);

  useEffect(() => {
    currentTimeRef.current = currentTime;
  }, [currentTime]);

  const updateSelectedSegment = useCallback(
    (currentTime: number) => {
      const index = findChunkIndex(chunkedTimeRange, currentTime);

      if (index != -1) {
        setPlaybackStart(currentTime);
        // the outgoing chunk's player runs until the new source replaces
        // it, reporting old positions while the new chunk loads
        mainControllerRef.current?.pause();
        setSelectedRangeIdx(index);
      }
    },
    [chunkedTimeRange],
  );

  useEffect(() => {
    if (scrubbing || exportRange || debugReplayRange) {
      if (
        currentTime > currentTimeRange.before + 60 ||
        currentTime < currentTimeRange.after - 60
      ) {
        // the player rebuilds its source against playbackStart, and a
        // stale anchor resolves to no startPosition, dropping playback
        // at the start of the hour instead of the drag target
        updateSelectedSegment(currentTime);
        return;
      }

      mainControllerRef.current?.scrubToTimestamp(currentTime);

      Object.values(previewRefs.current).forEach((controller) => {
        controller.scrubToTimestamp(currentTime);
      });
    }
    // we only want to seek when current time updates
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    currentTime,
    scrubbing,
    timeRange,
    currentTimeRange,
    updateSelectedSegment,
  ]);

  const wasPlayingBeforeSelectRef = useRef(false);

  useEffect(() => {
    if (selectingRange) {
      wasPlayingBeforeSelectRef.current =
        mainControllerRef.current?.isPlaying() ?? false;
      mainControllerRef.current?.pause();
    } else if (wasPlayingBeforeSelectRef.current) {
      wasPlayingBeforeSelectRef.current = false;
      mainControllerRef.current?.play();
    }
  }, [selectingRange]);

  const manuallySetCurrentTime = useCallback(
    (time: number, play: boolean = false, reviewId?: string | null) => {
      if (!currentTimeRange) {
        return;
      }
      setCurrentTime(time);
      currentTimeRef.current = time;
      manualSeekGuardRef.current = { target: time, play };

      if (reviewId !== undefined) {
        selectedReviewIdRef.current = reviewId ?? undefined;
        setSelectedReviewId(reviewId ?? undefined);
      }

      onSessionUpdate?.(
        {
          camera: mainCamera,
          reviewId:
            reviewId !== undefined
              ? reviewId
              : (selectedReviewIdRef.current ?? null),
          timestamp: time,
          playing: play,
          timelineType,
        },
        true,
      );

      if (currentTimeRange.after <= time && currentTimeRange.before >= time) {
        // a source reload mid-seek resumes from playbackStart, so the
        // anchor has to follow explicit seeks
        setPlaybackStart(time);
        mainControllerRef.current?.seekToTimestamp(time, play);
      } else {
        updateSelectedSegment(time);
      }
    },
    [
      currentTimeRange,
      mainCamera,
      onSessionUpdate,
      timelineType,
      updateSelectedSegment,
    ],
  );

  useEffect(() => {
    if (!onSessionUpdate) {
      return;
    }

    const persist = () => {
      const guard = manualSeekGuardRef.current;
      onSessionUpdate(
        {
          camera: mainCamera,
          reviewId: selectedReviewIdRef.current ?? null,
          timestamp: guard ? guard.target : currentTimeRef.current,
          playing: guard
            ? guard.play
            : (mainControllerRef.current?.isPlaying() ?? false),
          timelineType,
        },
        false,
      );
    };
    const handlePageHide = () => persist();
    const handleVisibilityChange = () => {
      if (document.visibilityState === "hidden") {
        persist();
      }
    };

    const interval = window.setInterval(persist, 1000);
    window.addEventListener("pagehide", handlePageHide);
    document.addEventListener("visibilitychange", handleVisibilityChange);
    return () => {
      window.clearInterval(interval);
      window.removeEventListener("pagehide", handlePageHide);
      document.removeEventListener("visibilitychange", handleVisibilityChange);
    };
  }, [mainCamera, onSessionUpdate, timelineType]);

  const onPlayerTimestamp = useCallback((timestamp: number) => {
    const guard = manualSeekGuardRef.current;
    if (guard) {
      if (Math.abs(timestamp - guard.target) <= 5) {
        manualSeekGuardRef.current = null;
      } else {
        return;
      }
    }

    setPlayerTime(timestamp);
    setCurrentTime(timestamp);
    currentTimeRef.current = timestamp;
    Object.values(previewRefs.current ?? {}).forEach((prev) =>
      prev.scrubToTimestamp(Math.floor(timestamp)),
    );
  }, []);

  const onClipPrevious = useCallback(
    (diff: number) => {
      manuallySetCurrentTime(
        currentTime + diff,
        mainControllerRef.current?.isPlaying() ?? false,
      );
    },
    [currentTime, manuallySetCurrentTime],
  );

  const onShareReviewLink = useCallback(
    (timestamp: number) => {
      const reviewUrl = createRecordingReviewUrl(location.pathname, {
        camera: mainCamera,
        timestamp: Math.floor(timestamp),
      });

      shareOrCopy(
        reviewUrl,
        t("recording.shareTimestamp.shareTitle", {
          ns: "components/dialog",
          camera: mainCamera,
        }),
      );
    },
    [location.pathname, mainCamera, t],
  );

  const handleBack = useCallback(() => {
    // if we came from a direct share link, there is no history to go back to, so navigate to the homepage instead
    if (navigationSource === "shared-link") {
      navigate("/");
      return;
    }

    navigate(-1);
  }, [navigate, navigationSource]);

  useEffect(() => {
    if (!scrubbing && !selectingRange) {
      if (Math.abs(currentTime - playerTime) > 10) {
        if (
          currentTimeRange.after <= currentTime &&
          currentTimeRange.before >= currentTime
        ) {
          if (mainControllerRef.current != undefined) {
            let shouldPlayback = true;

            if (timelineType == "detail") {
              shouldPlayback = mainControllerRef.current.isPlaying();
            }

            // see manuallySetCurrentTime
            setPlaybackStart(currentTime);
            mainControllerRef.current.seekToTimestamp(
              currentTime,
              shouldPlayback,
            );
          }
        } else {
          updateSelectedSegment(currentTime);
        }
      } else if (playerTime != currentTime && timelineType != "detail") {
        mainControllerRef.current?.play();
      }
    }
    // we only want to seek when current time doesn't match the player update
    // time, and once more on the way out of a range selection
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [currentTime, scrubbing, selectingRange]);

  const [fullResolution, setFullResolution] = useState<VideoResolutionType>({
    width: 0,
    height: 0,
  });

  // playback quality

  const [quality, setQuality] = usePersistence<PlaybackQuality>(
    "recordingQuality",
    "auto",
  );

  // lets the selector surface a downswitch instead of a mysterious drop
  const [autoQualityLow, setAutoQualityLow] = useState<{
    low: boolean;
    reason?: AutoQualityReason;
  }>({ low: false });

  // the player re-notifies on every mount and quality reset, so keep the
  // same state object when nothing changed
  const onAutoQualityChange = useCallback(
    (low: boolean, reason: AutoQualityReason | undefined) =>
      setAutoQualityLow((prev) =>
        prev.low === low && prev.reason === reason ? prev : { low, reason },
      ),
    [],
  );

  // shown on the Original pin so a doomed selection is labeled
  const mainCodecUnsupported = useMemo(
    () =>
      coverage?.streams?.main
        ? !isCodecFamilySupported(coverage.streams.main.video_codec)
        : false,
    [coverage],
  );

  // the pin is persisted globally, but the selector is hidden on cameras
  // without a sub stream, leaving an inherited "sub" pin unable to unpin
  const playerQuality = useMemo<PlaybackQuality | undefined>(
    () =>
      config && !config.cameras[mainCamera]?.record.sub.enabled
        ? "auto"
        : quality,
    [config, mainCamera, quality],
  );

  // a quality change swaps the playlist source, so anchor playback start
  // the same way camera switching does to resume in place
  const onSetQuality = useCallback(
    (newQuality: PlaybackQuality) => {
      setPlaybackStart(currentTime);
      setQuality(newQuality);
    },
    [currentTime, setQuality],
  );

  const onSelectCamera = useCallback(
    (newCam: string) => {
      if (effectiveCameras.includes(newCam)) {
        setMainCamera(newCam);
        setFullResolution({
          width: 0,
          height: 0,
        });
        setPlaybackStart(currentTime);
        manualSeekGuardRef.current = null;
        selectedReviewIdRef.current = undefined;
        setSelectedReviewId(undefined);
        onSessionUpdate?.(
          {
            camera: newCam,
            reviewId: null,
            timestamp: currentTime,
            playing: mainControllerRef.current?.isPlaying() ?? false,
            timelineType,
          },
          true,
        );
      }
    },
    [currentTime, effectiveCameras, onSessionUpdate, timelineType],
  );

  // fullscreen

  const { fullscreen, toggleFullscreen, supportsFullScreen } =
    useFullscreen(mainLayoutRef);

  // layout

  const getCameraAspect = useCallback(
    (cam: string) => {
      if (!config) {
        return undefined;
      }

      if (cam == mainCamera && fullResolution.width && fullResolution.height) {
        return fullResolution.width / fullResolution.height;
      }

      const camera = config.cameras[cam];

      if (!camera) {
        return undefined;
      }

      return camera.detect.width / camera.detect.height;
    },
    [config, fullResolution, mainCamera],
  );

  const mainCameraAspect = useMemo(() => {
    const aspectRatio = getCameraAspect(mainCamera);

    if (!aspectRatio) {
      return "normal";
    } else if (aspectRatio > ASPECT_WIDE_LAYOUT) {
      return "wide";
    } else if (aspectRatio < ASPECT_VERTICAL_LAYOUT) {
      return "tall";
    } else {
      return "normal";
    }
  }, [getCameraAspect, mainCamera]);

  const grow = useMemo(() => {
    if (mainCameraAspect == "wide") {
      return "w-full aspect-wide";
    } else if (mainCameraAspect == "tall") {
      if (isDesktop) {
        return "size-full aspect-tall flex flex-col justify-center";
      } else {
        return "size-full";
      }
    } else {
      return "w-full aspect-video";
    }
  }, [mainCameraAspect]);

  // use a resize observer to determine whether to use w-full or h-full based on container aspect ratio
  const [{ width: containerWidth, height: containerHeight }] =
    useResizeObserver(cameraLayoutRef);
  const [{ width: previewRowWidth, height: previewRowHeight }] =
    useResizeObserver(previewRowRef);

  const useHeightBased = useMemo(() => {
    if (!containerWidth || !containerHeight) {
      return false;
    }

    const cameraAspectRatio = getCameraAspect(mainCamera);
    if (!cameraAspectRatio) {
      return false;
    }

    // Calculate available space for camera after accounting for preview row
    // For tall cameras: preview row is side-by-side (takes width)
    // For wide/normal cameras: preview row is stacked (takes height)
    const availableWidth =
      mainCameraAspect == "tall" && previewRowWidth
        ? containerWidth - previewRowWidth
        : containerWidth;
    const availableHeight =
      mainCameraAspect != "tall" && previewRowHeight
        ? containerHeight - previewRowHeight
        : containerHeight;

    const availableAspectRatio = availableWidth / availableHeight;

    // If available space is wider than camera aspect, constrain by height (h-full)
    // If available space is taller than camera aspect, constrain by width (w-full)
    return availableAspectRatio >= cameraAspectRatio;
  }, [
    containerWidth,
    containerHeight,
    previewRowWidth,
    previewRowHeight,
    getCameraAspect,
    mainCamera,
    mainCameraAspect,
  ]);

  const previewRowOverflows = useMemo(() => {
    if (!previewRowRef.current) {
      return false;
    }

    return (
      previewRowRef.current.scrollWidth > previewRowRef.current.clientWidth ||
      previewRowRef.current.scrollHeight > previewRowRef.current.clientHeight
    );
    // we only want to update when the scroll size changes
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [previewRowRef.current?.scrollWidth, previewRowRef.current?.scrollHeight]);

  // visibility listener for lazy loading

  const [visiblePreviews, setVisiblePreviews] = useState<string[]>([]);
  const visiblePreviewObserver = useRef<IntersectionObserver | null>(null);
  useEffect(() => {
    const visibleCameras = new Set<string>();
    visiblePreviewObserver.current = new IntersectionObserver(
      (entries) => {
        entries.forEach((entry) => {
          const camera = (entry.target as HTMLElement).dataset.camera;

          if (!camera) {
            return;
          }

          if (entry.isIntersecting) {
            visibleCameras.add(camera);
          } else {
            visibleCameras.delete(camera);
          }

          setVisiblePreviews([...visibleCameras]);
        });
      },
      { threshold: 0.1 },
    );

    return () => {
      visiblePreviewObserver.current?.disconnect();
    };
  }, []);

  const previewRef = useCallback(
    (node: HTMLElement | null) => {
      if (!visiblePreviewObserver.current) {
        return;
      }

      try {
        if (node) visiblePreviewObserver.current.observe(node);
      } catch {
        // no op
      }
    },
    // we need to listen on the value of the ref
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [visiblePreviewObserver.current],
  );

  const selectedReviewItem = useMemo(
    () =>
      selectedReviewId
        ? mainCameraReviewItems.find((rev) => rev.id === selectedReviewId)
        : undefined,
    [mainCameraReviewItems, selectedReviewId],
  );
  const activeReviewItem = useMemo(() => {
    if (!config?.cameras?.[mainCamera]?.review.genai?.enabled_in_config) {
      return undefined;
    }

    if (selectedReviewItem) {
      return selectedReviewItem;
    }

    return mainCameraReviewItems.find(
      (rev) =>
        rev.start_time - REVIEW_PADDING <= currentTime &&
        rev.end_time &&
        currentTime <= rev.end_time + REVIEW_PADDING,
    );
  }, [
    config,
    currentTime,
    mainCameraReviewItems,
    mainCamera,
    selectedReviewItem,
  ]);
  const focusedReviewItem = selectedReviewItem ?? activeReviewItem;
  const onAnalysisOpen = useCallback(
    (open: boolean) => {
      if (open) {
        mainControllerRef.current?.pause();
      } else {
        mainControllerRef.current?.play();
      }
    },
    [mainControllerRef],
  );

  return (
    <DetailStreamProvider
      isDetailMode={timelineType === "detail"}
      currentTime={currentTime}
      camera={mainCamera}
    >
      <div ref={contentRef} className="flex size-full flex-col pt-2">
        <Toaster closeButton={true} />
        <div className="relative mb-2 flex h-11 w-full items-center justify-between px-2">
          {isMobile && (
            <Logo className="absolute inset-x-1/2 h-8 -translate-x-1/2" />
          )}
          <div className={cn("flex items-center gap-2")}>
            <Button
              className="flex items-center gap-2.5 rounded-lg"
              aria-label={t("label.back", { ns: "common" })}
              size="sm"
              onClick={handleBack}
            >
              <IoMdArrowRoundBack className="size-5 text-secondary-foreground" />
              {isDesktop && (
                <div className="text-primary">
                  {t("button.back", { ns: "common" })}
                </div>
              )}
            </Button>
            <Button
              className="flex items-center gap-2.5 rounded-lg"
              aria-label="Go to the main camera live view"
              size="sm"
              onClick={() => {
                navigate(`/#${mainCamera}`);
              }}
            >
              <FaVideo className="size-5 text-secondary-foreground" />
              {isDesktop && (
                <div className="text-primary">
                  {t("menu.live.title", { ns: "common" })}
                </div>
              )}
            </Button>
          </div>
          <div className="flex items-center justify-end gap-2">
            <MobileCameraDrawer
              allCameras={effectiveCameras}
              selected={mainCamera}
              onSelectCamera={onSelectCamera}
            />
            {isDesktop && (
              <DebugReplayDialog
                camera={mainCamera}
                currentTime={currentTime}
                latestTime={timeRange.before}
                mode={debugReplayMode}
                range={debugReplayRange}
                setRange={setDebugReplayRange}
                setMode={setDebugReplayMode}
              />
            )}
            {isDesktop && (
              <ExportDialog
                camera={mainCamera}
                currentTime={currentTime}
                latestTime={timeRange.before}
                earliestTime={timeRange.after}
                mode={exportMode}
                range={exportRange}
                showPreview={showExportPreview}
                setRange={setExportRange}
                setMode={setExportMode}
                setShowPreview={setShowExportPreview}
              />
            )}
            {isDesktop && (
              <ReviewFilterGroup
                filters={["cameras", "date", "general"]}
                reviewSummary={reviewSummary}
                recordingsSummary={recordingsSummary}
                filter={filter}
                motionOnly={false}
                filterList={reviewFilterList}
                showReviewed
                setShowReviewed={() => {}}
                mainCamera={mainCamera}
                onUpdateFilter={(newFilter: ReviewFilter) => {
                  const selectedMainCamera = effectiveCameras.includes(
                    mainCamera,
                  )
                    ? [mainCamera]
                    : [];
                  const updatedCameras =
                    newFilter.cameras === undefined
                      ? undefined // Respect undefined as "all cameras"
                      : newFilter.cameras
                        ? Array.from(
                            new Set([
                              ...selectedMainCamera,
                              ...(newFilter.cameras || []),
                            ]),
                          ) // Include mainCamera if specific cameras are selected
                        : selectedMainCamera;
                  const adjustedFilter: ReviewFilter = {
                    ...newFilter,
                    cameras: updatedCameras,
                  };
                  updateFilter(adjustedFilter);
                }}
                setMotionOnly={() => {}}
              />
            )}
            {isDesktop && (
              <ShareTimestampDialog
                currentTime={shareTimestampAtOpen}
                open={shareTimestampOpen}
                onOpenChange={setShareTimestampOpen}
                selectedOption={shareTimestampOption}
                setSelectedOption={setShareTimestampOption}
                customTimestamp={customShareTimestamp}
                setCustomTimestamp={setCustomShareTimestamp}
                onShareTimestamp={onShareReviewLink}
              />
            )}
            {isDesktop && (
              <ActionsDropdown
                onShareTimestampClick={() => {
                  const initialTimestamp = Math.floor(currentTime);

                  setShareTimestampAtOpen(initialTimestamp);
                  setShareTimestampOption("current");
                  setCustomShareTimestamp(initialTimestamp);
                  setShareTimestampOpen(true);
                }}
                onMotionSearchClick={
                  onMotionSearch ? () => onMotionSearch(mainCamera) : undefined
                }
                onDebugReplayClick={
                  isAdmin
                    ? () => {
                        setDebugReplayRange({
                          after: timeRange.before - 60,
                          before: timeRange.before,
                        });
                        setDebugReplayMode("select");
                      }
                    : undefined
                }
                onExportClick={() => {
                  const now = new Date(timeRange.before * 1000);
                  now.setHours(now.getHours() - 1);
                  setExportRange({
                    before: timeRange.before,
                    after: now.getTime() / 1000,
                  });
                  setExportMode("select");
                }}
              />
            )}
            {!isMobileOnly &&
              config?.cameras[mainCamera]?.record.enabled &&
              config?.cameras[mainCamera]?.record.sub.enabled && (
                <QualitySelector
                  quality={quality ?? "auto"}
                  onSetQuality={onSetQuality}
                  streams={coverage?.streams}
                  autoLow={(quality ?? "auto") === "auto" && autoQualityLow.low}
                  autoLowReason={autoQualityLow.reason}
                  mainUnsupported={mainCodecUnsupported}
                />
              )}
            {isDesktop ? (
              <ToggleGroup
                className="*:rounded-md *:px-3 *:py-4"
                type="single"
                size="sm"
                value={timelineType}
                onValueChange={(value: TimelineType) =>
                  value ? setTimelineType(value, true) : null
                } // don't allow the severity to be unselected
              >
                <ToggleGroupItem
                  className={`${timelineType == "timeline" ? "" : "text-muted-foreground"}`}
                  value="timeline"
                  aria-label={t("timeline.aria")}
                >
                  <div className="">{t("timeline.label")}</div>
                </ToggleGroupItem>
                <ToggleGroupItem
                  className={`${timelineType == "events" ? "" : "text-muted-foreground"}`}
                  value="events"
                  aria-label={t("events.aria")}
                >
                  <div className="">{t("events.label")}</div>
                </ToggleGroupItem>
                <ToggleGroupItem
                  className={`${timelineType == "detail" ? "" : "text-muted-foreground"}`}
                  value="detail"
                  aria-label="Detail Stream"
                >
                  <div className="">{t("detail.label")}</div>
                </ToggleGroupItem>
              </ToggleGroup>
            ) : (
              <MobileTimelineDrawer
                selected={timelineType ?? "timeline"}
                onSelect={setTimelineType}
              />
            )}
            <MobileReviewSettingsDrawer
              // tablets keep the header selector, so only phones get
              // quality in the drawer
              features={
                isMobileOnly &&
                config?.cameras[mainCamera]?.record.enabled &&
                config?.cameras[mainCamera]?.record.sub.enabled
                  ? [...DEFAULT_DRAWER_FEATURES, "quality"]
                  : DEFAULT_DRAWER_FEATURES
              }
              quality={quality ?? "auto"}
              onSetQuality={onSetQuality}
              qualityStreams={coverage?.streams}
              qualityAutoLow={
                (quality ?? "auto") === "auto" && autoQualityLow.low
              }
              qualityAutoLowReason={autoQualityLow.reason}
              qualityMainUnsupported={mainCodecUnsupported}
              camera={mainCamera}
              filter={filter}
              currentTime={currentTime}
              latestTime={timeRange.before}
              earliestTime={timeRange.after}
              recordingsSummary={recordingsSummary}
              mode={exportMode}
              range={exportRange}
              showExportPreview={showExportPreview}
              allLabels={reviewFilterList.labels}
              allZones={reviewFilterList.zones}
              debugReplayMode={debugReplayMode}
              debugReplayRange={debugReplayRange}
              setDebugReplayMode={setDebugReplayMode}
              setDebugReplayRange={setDebugReplayRange}
              onShareTimestamp={onShareReviewLink}
              onMotionSearch={
                onMotionSearch ? () => onMotionSearch(mainCamera) : undefined
              }
              onUpdateFilter={updateFilter}
              setRange={setExportRange}
              setMode={setExportMode}
              setShowExportPreview={setShowExportPreview}
            />
          </div>
        </div>

        <div
          ref={mainLayoutRef}
          className={cn(
            "flex flex-1 overflow-hidden",
            isDesktop ? "flex-row" : "flex-col gap-2 landscape:flex-row",
          )}
        >
          <div
            ref={cameraLayoutRef}
            className={cn(
              "flex flex-1 flex-wrap overflow-hidden",
              isDesktop
                ? "min-w-0 px-4"
                : "portrait:max-h-[50dvh] portrait:flex-shrink-0 portrait:flex-grow-0 portrait:basis-auto",
            )}
          >
            <div
              className={cn(
                "flex size-full items-center",
                mainCameraAspect == "tall"
                  ? "flex-row justify-evenly"
                  : "flex-col justify-center gap-2",
              )}
            >
              <div
                key={mainCamera}
                className={cn(
                  "relative flex max-h-full min-h-0 min-w-0 max-w-full items-center justify-center",
                  isDesktop
                    ? // Desktop: dynamically switch between w-full and h-full based on
                      // container vs camera aspect ratio to ensure proper fitting
                      useHeightBased
                      ? "h-full"
                      : "w-full"
                    : cn(
                        "flex-shrink-0 portrait:w-full landscape:h-full",
                        mainCameraAspect == "wide"
                          ? "aspect-wide"
                          : mainCameraAspect == "tall"
                            ? "aspect-tall portrait:h-full"
                            : "aspect-video",
                      ),
                )}
                style={{
                  aspectRatio: getCameraAspect(mainCamera),
                }}
              >
                {(isDesktop || isTablet) && (
                  <GenAISummaryDialog
                    review={activeReviewItem}
                    onOpen={onAnalysisOpen}
                  >
                    <GenAISummaryChip review={activeReviewItem} />
                  </GenAISummaryDialog>
                )}

                {(isDesktop || isTablet) && activeReviewItem && (
                  <FastTriageDialog
                    review={activeReviewItem}
                    onOpen={onAnalysisOpen}
                  >
                    <FastTriageSummaryChip review={activeReviewItem} />
                  </FastTriageDialog>
                )}

                <DynamicVideoPlayer
                  className={grow}
                  camera={mainCamera ?? ""}
                  timeRange={currentTimeRange}
                  cameraPreviews={allPreviews ?? []}
                  startTimestamp={playbackStart}
                  initialPlaying={initialPlaying}
                  hotKeys={
                    exportMode != "select" && debugReplayMode != "select"
                  }
                  fullscreen={fullscreen}
                  onTimestampUpdate={onPlayerTimestamp}
                  onClipEnded={onClipEnded}
                  onClipPrevious={onClipPrevious}
                  onSeekToTime={manuallySetCurrentTime}
                  onControllerReady={(controller) => {
                    mainControllerRef.current = controller;
                  }}
                  isScrubbing={
                    scrubbing ||
                    exportMode == "timeline" ||
                    exportMode == "timeline_multi" ||
                    debugReplayMode == "timeline"
                  }
                  supportsFullscreen={supportsFullScreen}
                  setFullResolution={setFullResolution}
                  toggleFullscreen={toggleFullscreen}
                  containerRef={mainLayoutRef}
                  quality={playerQuality}
                  onAutoQualityChange={onAutoQualityChange}
                  onSelectTarget={handleSelectTarget}
                />
                {selectingTarget && (
                  <TargetSelectionLayer
                    containerRef={mainLayoutRef}
                    frameImageUrl={selectionFrame?.url}
                    frameWidth={selectionFrame?.width ?? 0}
                    frameHeight={selectionFrame?.height ?? 0}
                    candidates={selectionCandidates}
                    frames={selectionFrames}
                    activeFrame={activeSelectionFrame}
                    activeFrameIndex={activeFrameIndex}
                    unavailableTypes={selectionUnavailableTypes}
                    anchorTime={selectionPauseTime ?? undefined}
                    loading={selectionLoading}
                    error={selectionError}
                    limitedResolution={
                      !!selectionFrame && selectionFrame.streamType !== "main"
                    }
                    onSelect={handleTargetSelected}
                    onSelectFrame={(index) => void handleSelectFrame(index)}
                    onCancel={handleCancelTargetSelection}
                  />
                )}
                <TargetCaptureDialog
                  open={captureOpen}
                  onOpenChange={handleCaptureOpenChange}
                  camera={mainCamera ?? ""}
                  imageFile={captureFile}
                  previewUrl={capturePreview ?? undefined}
                  initialKind={captureKind ?? undefined}
                  quality={captureQuality}
                  framesInsufficient={captureFramesInsufficient}
                  faceMinArea={faceMinArea}
                  plateMinArea={plateMinArea}
                  sourceWidth={selectionFrame?.width}
                  sourceHeight={selectionFrame?.height}
                  candidateHost={captureHost}
                  onCreated={() => setCaptureOpen(false)}
                />
              </div>
              {isDesktop && effectiveCameras.length > 1 && (
                <div
                  ref={previewRowRef}
                  className={cn(
                    "scrollbar-container flex flex-shrink-0 gap-2 overflow-auto",
                    mainCameraAspect == "tall"
                      ? "ml-2 h-full w-72 min-w-72 flex-col"
                      : "h-28 min-h-28 w-full",
                    previewRowOverflows ? "" : "items-center justify-center",
                    timelineType == "detail" && isDesktop && "mt-4",
                  )}
                >
                  <div className="w-2" />
                  {effectiveCameras.map((cam) => {
                    if (cam == mainCamera || cam == "birdseye") {
                      return;
                    }

                    return (
                      <Tooltip key={cam}>
                        <TooltipTrigger asChild>
                          <div
                            className={
                              mainCameraAspect == "tall" ? "w-full" : "h-full"
                            }
                            style={{
                              aspectRatio: getCameraAspect(cam),
                            }}
                          >
                            <PreviewPlayer
                              previewRef={previewRef}
                              className="size-full"
                              camera={cam}
                              timeRange={currentTimeRange}
                              cameraPreviews={allPreviews ?? []}
                              startTime={startTime}
                              isScrubbing={scrubbing}
                              isVisible={visiblePreviews.includes(cam)}
                              onControllerReady={(controller) => {
                                previewRefs.current[cam] = controller;
                                controller.scrubToTimestamp(startTime);
                              }}
                              onClick={() => onSelectCamera(cam)}
                            />
                          </div>
                        </TooltipTrigger>
                        <TooltipContent className="smart-capitalize">
                          <CameraNameLabel camera={cam} />
                        </TooltipContent>
                      </Tooltip>
                    );
                  })}
                  <div className="w-2" />
                </div>
              )}
            </div>
          </div>
          <Timeline
            contentRef={contentRef}
            mainCamera={mainCamera}
            timelineType={
              (exportRange == undefined && debugReplayRange == undefined
                ? timelineType
                : "timeline") ?? "timeline"
            }
            timeRange={timeRange}
            mainCameraReviewItems={mainCameraReviewItems}
            activeReviewItem={focusedReviewItem}
            selectedReviewId={selectedReviewId}
            currentTime={currentTime}
            exportRange={
              exportMode == "timeline" || exportMode == "timeline_multi"
                ? exportRange
                : debugReplayMode == "timeline"
                  ? debugReplayRange
                  : undefined
            }
            setCurrentTime={setCurrentTime}
            manuallySetCurrentTime={manuallySetCurrentTime}
            setScrubbing={setScrubbing}
            setExportRange={
              debugReplayMode == "timeline"
                ? setDebugReplayRange
                : setExportRange
            }
            onAnalysisOpen={onAnalysisOpen}
            isPlaying={mainControllerRef?.current?.isPlaying() ?? false}
          />
        </div>
      </div>
    </DetailStreamProvider>
  );
}

type TimelineProps = {
  contentRef: MutableRefObject<HTMLDivElement | null>;
  timelineRef?: MutableRefObject<HTMLDivElement | null>;
  mainCamera: string;
  timelineType: TimelineType;
  timeRange: TimeRange;
  mainCameraReviewItems: ReviewSegment[];
  activeReviewItem?: ReviewSegment;
  selectedReviewId?: string;
  currentTime: number;
  exportRange?: TimeRange;
  isPlaying?: boolean;
  setCurrentTime: React.Dispatch<React.SetStateAction<number>>;
  manuallySetCurrentTime: (
    time: number,
    force?: boolean,
    reviewId?: string | null,
  ) => void;
  setScrubbing: React.Dispatch<React.SetStateAction<boolean>>;
  setExportRange: React.Dispatch<React.SetStateAction<TimeRange | undefined>>;
  onAnalysisOpen: (open: boolean) => void;
};
function Timeline({
  contentRef,
  timelineRef,
  mainCamera,
  timelineType,
  timeRange,
  mainCameraReviewItems,
  activeReviewItem,
  selectedReviewId,
  currentTime,
  exportRange,
  isPlaying,
  setCurrentTime,
  manuallySetCurrentTime,
  setScrubbing,
  setExportRange,
  onAnalysisOpen,
}: TimelineProps) {
  const { t } = useTranslation(["views/events"]);
  const internalTimelineRef = useRef<HTMLDivElement>(null);
  const selectedTimelineRef = timelineRef || internalTimelineRef;

  // timeline interaction

  const [zoomSettings, setZoomSettings] = useState({
    segmentDuration: 30,
    timestampSpread: 15,
  });

  const possibleZoomLevels: ZoomLevel[] = useMemo(
    () => [
      { segmentDuration: 30, timestampSpread: 15 },
      { segmentDuration: 15, timestampSpread: 5 },
      { segmentDuration: 5, timestampSpread: 1 },
    ],
    [],
  );

  const handleZoomChange = useCallback(
    (newZoomLevel: number) => {
      setZoomSettings(possibleZoomLevels[newZoomLevel]);
    },
    [possibleZoomLevels],
  );

  const currentZoomLevel = useMemo(
    () =>
      possibleZoomLevels.findIndex(
        (level) => level.segmentDuration === zoomSettings.segmentDuration,
      ),
    [possibleZoomLevels, zoomSettings.segmentDuration],
  );

  const { isZooming, zoomDirection } = useTimelineZoom({
    zoomSettings,
    zoomLevels: possibleZoomLevels,
    onZoomChange: handleZoomChange,
    timelineRef: selectedTimelineRef,
    timelineDuration: timeRange.after - timeRange.before,
  });

  // motion data
  const { alignStartDateToTimeline, alignEndDateToTimeline } = useTimelineUtils(
    {
      segmentDuration: zoomSettings.segmentDuration,
    },
  );

  const alignedAfter = alignStartDateToTimeline(timeRange.after);
  const alignedBefore = alignEndDateToTimeline(timeRange.before);

  const { data: motionData, isLoading } = useSWR<MotionData[]>([
    "review/activity/motion",
    {
      before: alignedBefore,
      after: alignedAfter,
      scale: Math.round(zoomSettings.segmentDuration / 2),
      cameras: mainCamera,
    },
  ]);

  const { data: noRecordings } = useSWR<RecordingSegment[]>([
    "recordings/unavailable",
    {
      before: alignedBefore,
      after: alignedAfter,
      scale: Math.round(zoomSettings.segmentDuration),
      cameras: mainCamera,
    },
  ]);

  const { data: coverage } = useSWR<RecordingCoverage>([
    `${mainCamera}/recordings/coverage`,
    {
      before: alignedBefore,
      after: alignedAfter,
    },
  ]);

  const subOnlyRanges = useMemo(
    () =>
      coverage?.spans?.filter((span) => !span.streams.includes("main")) ?? [],
    [coverage],
  );

  // a local mirror of the range fights a reseed: the position effect
  // echoes it back and the two rewrite each other forever
  const setExportStartTime = useCallback(
    (value: React.SetStateAction<number>) => {
      if (!exportRange) {
        return;
      }

      const next =
        typeof value === "function" ? value(exportRange.after) : value;

      // the position effect re-reports the current time on every reposition
      if (next == exportRange.after) {
        return;
      }

      setCurrentTime(next);
      setExportRange((prev) =>
        prev ? { after: next, before: prev.before } : prev,
      );
    },
    [exportRange, setExportRange, setCurrentTime],
  );

  const setExportEndTime = useCallback(
    (value: React.SetStateAction<number>) => {
      if (!exportRange) {
        return;
      }

      const next =
        typeof value === "function" ? value(exportRange.before) : value;

      if (next == exportRange.before) {
        return;
      }

      setCurrentTime(next);
      setExportRange((prev) =>
        prev ? { after: prev.after, before: next } : prev,
      );
    },
    [exportRange, setExportRange, setCurrentTime],
  );

  return (
    <div
      className={cn(
        "relative overflow-hidden",
        isDesktop
          ? cn(
              timelineType == "timeline"
                ? "w-[110px] flex-shrink-0"
                : timelineType == "detail"
                  ? "min-w-[20rem] max-w-[30%] flex-shrink-0 flex-grow-0 basis-[30rem] md:min-w-[20rem] md:max-w-[25%] lg:min-w-[30rem] lg:max-w-[33%]"
                  : "w-80 flex-shrink-0",
            )
          : cn(
              timelineType == "timeline"
                ? "portrait:flex-grow landscape:w-[128px] landscape:flex-shrink-0"
                : timelineType == "detail"
                  ? "portrait:flex-grow landscape:w-[19rem] landscape:flex-shrink-0"
                  : "portrait:flex-grow landscape:w-[19rem] landscape:flex-shrink-0",
            ),
      )}
    >
      {isMobileOnly && timelineType == "timeline" && (
        <GenAISummaryDialog review={activeReviewItem} onOpen={onAnalysisOpen}>
          <GenAISummaryChip review={activeReviewItem} />
        </GenAISummaryDialog>
      )}

      {isMobileOnly && timelineType == "timeline" && activeReviewItem && (
        <FastTriageDialog review={activeReviewItem} onOpen={onAnalysisOpen}>
          <FastTriageSummaryChip review={activeReviewItem} />
        </FastTriageDialog>
      )}

      {timelineType != "detail" && (
        <>
          <div className="pointer-events-none absolute inset-x-0 top-0 z-20 h-[30px] w-full bg-gradient-to-b from-secondary to-transparent"></div>
          <div className="pointer-events-none absolute inset-x-0 bottom-0 z-20 h-[30px] w-full bg-gradient-to-t from-secondary to-transparent"></div>
        </>
      )}
      {timelineType == "timeline" ? (
        !isLoading ? (
          <div className="flex size-full flex-row">
            <div className="relative h-full min-w-0 flex-1">
              <MotionReviewTimeline
                timelineRef={selectedTimelineRef}
                onEventClick={(timestamp, reviewId) =>
                  manuallySetCurrentTime(timestamp, true, reviewId)
                }
                segmentDuration={zoomSettings.segmentDuration}
                timestampSpread={zoomSettings.timestampSpread}
                timelineStart={timeRange.before}
                timelineEnd={timeRange.after}
                showHandlebar={exportRange == undefined}
                showExportHandles={exportRange != undefined}
                exportStartTime={exportRange?.after}
                exportEndTime={exportRange?.before}
                setExportStartTime={setExportStartTime}
                setExportEndTime={setExportEndTime}
                handlebarTime={currentTime}
                setHandlebarTime={setCurrentTime}
                events={mainCameraReviewItems}
                motion_events={motionData ?? []}
                noRecordingRanges={noRecordings ?? []}
                subOnlyRanges={subOnlyRanges}
                contentRef={contentRef}
                onHandlebarDraggingChange={setScrubbing}
                isZooming={isZooming}
                zoomDirection={zoomDirection}
                onZoomChange={handleZoomChange}
                possibleZoomLevels={possibleZoomLevels}
                currentZoomLevel={currentZoomLevel}
              />
            </div>
            <div
              className={cn(
                "flex-shrink-0",
                isDesktop ? "w-[10px]" : "w-[28px]",
              )}
            >
              <SummaryTimeline
                reviewTimelineRef={selectedTimelineRef}
                timelineStart={timeRange.before}
                timelineEnd={timeRange.after}
                segmentDuration={zoomSettings.segmentDuration}
                motionData={motionData}
                motionScale={Math.round(zoomSettings.segmentDuration / 2)}
              />
            </div>
          </div>
        ) : (
          <Skeleton className="size-full" />
        )
      ) : timelineType == "detail" ? (
        <DetailStream
          currentTime={currentTime}
          onSeek={(timestamp, play, reviewId) => {
            const matchedReview = reviewId
              ? undefined
              : mainCameraReviewItems.find(
                  (review) =>
                    review.start_time - REVIEW_PADDING <= timestamp &&
                    timestamp <=
                      (review.end_time ?? review.start_time) + REVIEW_PADDING,
                );
            manuallySetCurrentTime(
              timestamp,
              play ?? true,
              reviewId ?? matchedReview?.id,
            );
          }}
          reviewItems={mainCameraReviewItems}
          isPlaying={isPlaying}
          selectedReviewId={selectedReviewId}
        />
      ) : (
        <div className="scrollbar-container h-full overflow-auto bg-secondary">
          <div
            className={cn(
              "scrollbar-container grid h-auto grid-cols-1 gap-4 overflow-auto p-4",
              isMobile && "sm:portrait:grid-cols-2",
            )}
          >
            {mainCameraReviewItems.length === 0 ? (
              <div className="mt-5 text-center text-primary">
                {t("events.noFoundForTimePeriod")}
              </div>
            ) : (
              mainCameraReviewItems.map((review) => {
                if (review.severity === "significant_motion") {
                  return;
                }

                return (
                  <ReviewCard
                    key={review.id}
                    event={review}
                    activeReviewItem={activeReviewItem}
                    onClick={() => {
                      manuallySetCurrentTime(
                        review.start_time - REVIEW_PADDING,
                        true,
                        review.id,
                      );
                    }}
                  />
                );
              })
            )}
          </div>
        </div>
      )}
    </div>
  );
}
