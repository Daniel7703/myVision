import ActivityIndicator from "@/components/indicators/activity-indicator";
import { useAllowedCameras } from "@/hooks/use-allowed-cameras";
import { useCameraPreviews } from "@/hooks/use-camera-previews";
import { useTimezone } from "@/hooks/use-date-utils";
import { useOverlayState } from "@/hooks/use-overlay-state";
import { useUserPersistence } from "@/hooks/use-user-persistence";
import { FrigateConfig } from "@/types/frigateConfig";
import { RecordingStartingPoint } from "@/types/record";
import {
  RecordingsSummary,
  REVIEW_PADDING,
  ReviewFilter,
  ReviewSegment,
  ReviewSeverity,
  ReviewSummary,
  SegmentedReviewData,
} from "@/types/review";
import { TimelineType } from "@/types/timeline";
import {
  getBeginningOfDayTimestamp,
  getEndOfDayTimestamp,
} from "@/utils/dateUtil";
import { getReviewCameras } from "@/utils/cameraUtil";
import { REVIEW_LIST_FIELDS } from "@/utils/apiFields";
import { parseRecordingReviewLink } from "@/utils/recordingReviewUrl";
import {
  parseReviewSessionParams,
  readReviewSessionSnapshot,
  updateReviewSessionSearch,
  writeReviewSessionSnapshot,
  type ReviewSessionSearchUpdate,
  type ReviewSessionSnapshot,
  type ReviewSessionUpdate,
} from "@/utils/reviewSessionState";
import EventView from "@/views/events/EventView";
import MotionSearchView from "@/views/motion-search/MotionSearchView";
import { RecordingView } from "@/views/recording/RecordingView";
import { useFrigateReviews } from "@/api/ws";
import axios from "axios";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useLocation, useNavigate } from "react-router-dom";
import { toast } from "sonner";
import useSWR from "swr";

type InitialReviewSession = {
  camera?: string;
  reviewId?: string;
  timestamp?: number;
  playing: boolean;
  timelineType?: TimelineType;
  filter?: ReviewFilter;
  group?: string;
  severity?: ReviewSeverity;
  navigationSource?: "shared-link";
  selectTarget?: boolean;
  invalidSharedLink?: boolean;
};

function getReviewDayBoundsForDate(date: Date) {
  const now = Date.now() / 1000;
  return {
    after: getBeginningOfDayTimestamp(date),
    before: Math.min(getEndOfDayTimestamp(date), now),
  };
}

function getInitialReviewSession(
  search: string,
  locationState: unknown,
): InitialReviewSession {
  const params = new URLSearchParams(search);
  const urlSession = parseReviewSessionParams(params);
  const snapshot = readReviewSessionSnapshot();
  const stateRecording = (
    locationState as { recording?: RecordingStartingPoint } | null
  )?.recording;

  const rawTimestamp = params.get("timestamp");
  const parsedTimestamp = rawTimestamp
    ? parseRecordingReviewLink(rawTimestamp)
    : null;
  const invalidSharedLink = Boolean(rawTimestamp && !parsedTimestamp);

  const urlHasSelection = Boolean(urlSession.camera || urlSession.reviewId);
  const snapshotCompatible =
    Boolean(snapshot) &&
    urlHasSelection &&
    (!urlSession.camera || snapshot?.camera === urlSession.camera) &&
    (!urlSession.reviewId || snapshot?.reviewId === urlSession.reviewId) &&
    (Boolean(urlSession.reviewId) || !snapshot?.reviewId);

  const camera =
    urlSession.camera ??
    (snapshotCompatible ? snapshot?.camera : undefined) ??
    stateRecording?.camera;
  const reviewId =
    urlSession.reviewId ??
    (snapshotCompatible ? snapshot?.reviewId : undefined) ??
    stateRecording?.reviewId;
  const snapshotTimestampCompatible =
    urlSession.timestamp === undefined ||
    snapshot?.timestamp === undefined ||
    snapshot.timestamp >= urlSession.timestamp - 2;
  const snapshotUsable = snapshotCompatible && snapshotTimestampCompatible;
  const timestamp =
    (snapshotUsable ? snapshot?.timestamp : undefined) ??
    urlSession.timestamp ??
    stateRecording?.startTime;
  const playing =
    snapshotUsable && snapshot?.playing !== undefined ? snapshot.playing : true;
  const timelineType =
    urlSession.timelineType ??
    (snapshotUsable ? snapshot?.timelineType : undefined) ??
    stateRecording?.timelineType;
  const severity = urlSession.severity ?? stateRecording?.severity ?? undefined;
  const navigationSource: "shared-link" | undefined =
    urlSession.timestamp && !urlSession.reviewId
      ? "shared-link"
      : stateRecording?.navigationSource;

  let filter = urlSession.filter ? { ...urlSession.filter } : undefined;
  if (
    timestamp &&
    (urlSession.camera || urlSession.reviewId) &&
    filter?.after === undefined &&
    filter?.before === undefined
  ) {
    filter = {
      ...(filter ?? {}),
      ...getReviewDayBoundsForDate(new Date(timestamp * 1000)),
    };
  }

  return {
    camera,
    reviewId,
    timestamp,
    playing,
    timelineType,
    filter,
    group: urlSession.group,
    severity,
    navigationSource,
    selectTarget: stateRecording?.selectTarget,
    invalidSharedLink,
  };
}

export default function Events() {
  const { t } = useTranslation(["views/events"]);
  const location = useLocation();
  const navigate = useNavigate();

  const initialSessionRef = useRef<InitialReviewSession | null>(null);
  if (initialSessionRef.current === null) {
    initialSessionRef.current = getInitialReviewSession(
      location.search,
      location.state,
    );
  }
  const initialSession = initialSessionRef.current;

  const { data: config } = useSWR<FrigateConfig>("config", {
    revalidateOnFocus: false,
  });
  const timezone = useTimezone(config);
  const allowedCameras = useAllowedCameras();

  // recordings viewer

  const [severity, setSeverity] = useState<ReviewSeverity>(
    initialSession.severity ?? "alert",
  );

  const [showReviewed, setShowReviewed] = useUserPersistence(
    "showReviewed",
    false,
  );

  const [recording, setRecording] = useState<
    RecordingStartingPoint | undefined
  >(() => {
    if (
      !initialSession.camera ||
      initialSession.timestamp === undefined ||
      initialSession.timestamp <= 0
    ) {
      return undefined;
    }

    return {
      camera: initialSession.camera,
      startTime: initialSession.timestamp,
      severity: initialSession.severity ?? "alert",
      timelineType: initialSession.timelineType,
      navigationSource: initialSession.navigationSource,
      selectTarget: initialSession.selectTarget,
      reviewId: initialSession.reviewId,
    };
  });
  const [initialPlaying] = useState(initialSession.playing);
  const [pendingReviewId, setPendingReviewId] = useState<string | null>(
    !recording && initialSession.reviewId ? initialSession.reviewId : null,
  );
  const lastSessionRef = useRef<ReviewSessionSnapshot>({
    version: 1,
    camera: initialSession.camera,
    reviewId: initialSession.reviewId,
    timestamp: initialSession.timestamp,
    playing: initialSession.playing,
    timelineType: initialSession.timelineType,
  });
  const [motionPreviewsCamera, setMotionPreviewsCamera] = useOverlayState<
    string | undefined
  >("motionPreviewsCamera", undefined);

  const [motionSearchCamera, setMotionSearchCamera] = useState<string | null>(
    null,
  );
  const [motionSearchDay, setMotionSearchDay] = useState<Date | undefined>(
    undefined,
  );

  const reviewCameras = useMemo(() => {
    return getReviewCameras(config, allowedCameras);
  }, [allowedCameras, config]);

  const selectedMotionSearchCamera = useMemo(() => {
    if (!motionSearchCamera) {
      return null;
    }

    if (reviewCameras.includes(motionSearchCamera)) {
      return motionSearchCamera;
    }

    return reviewCameras[0] ?? null;
  }, [motionSearchCamera, reviewCameras]);

  const motionSearchTimeRange = useMemo(() => {
    if (motionSearchDay) {
      return {
        after: getBeginningOfDayTimestamp(new Date(motionSearchDay)),
        before: getEndOfDayTimestamp(new Date(motionSearchDay)),
      };
    }

    const now = Date.now() / 1000;
    return {
      after: now - 86400,
      before: now,
    };
  }, [motionSearchDay]);

  const closeMotionSearch = useCallback(() => {
    setMotionSearchCamera(null);
    setMotionSearchDay(undefined);
    setBeforeTs(Date.now() / 1000);
  }, []);

  const handleMotionSearchCameraSelect = useCallback((camera: string) => {
    setMotionSearchCamera(camera);
  }, []);

  const handleMotionSearchDaySelect = useCallback((day: Date | undefined) => {
    if (day == undefined) {
      setMotionSearchDay(undefined);
      return;
    }

    const normalizedDay = new Date(day);
    normalizedDay.setHours(0, 0, 0, 0);
    setMotionSearchDay(normalizedDay);
  }, []);

  const [startTime, setStartTime] = useState<number | undefined>(
    initialSession.timestamp,
  );
  const [savedTimelineType] = useUserPersistence<TimelineType>(
    "recordingTimelineType",
  );

  const [reviewFilter, setReviewFilter] = useState<ReviewFilter | undefined>(
    initialSession.filter,
  );
  const [reviewGroup, setReviewGroup] = useState<string | undefined>(
    initialSession.group,
  );

  const reviewSearchParams = useMemo(() => {
    const params: Record<string, string> = {};
    if (!reviewFilter) {
      return params;
    }

    if (reviewFilter.cameras?.length) {
      params.cameras = reviewFilter.cameras.join(",");
    }
    if (reviewFilter.labels?.length) {
      params.labels = reviewFilter.labels.join(",");
    }
    if (reviewFilter.zones?.length) {
      params.zones = reviewFilter.zones.join(",");
    }
    if (reviewFilter.after !== undefined) {
      params.after = String(reviewFilter.after);
    }
    if (reviewFilter.before !== undefined) {
      params.before = String(reviewFilter.before);
    }
    if (reviewFilter.showAll !== undefined) {
      params.showAll = String(reviewFilter.showAll);
    }

    return params;
  }, [reviewFilter]);

  const updateUrlSession = useCallback(
    (update: ReviewSessionSearchUpdate) => {
      const currentSearch = window.location.search.replace(/^\?/, "");
      const nextSearch = updateReviewSessionSearch(currentSearch, update);
      if (nextSearch === currentSearch) {
        return;
      }

      navigate(
        {
          pathname: location.pathname,
          search: nextSearch ? `?${nextSearch}` : "",
          hash: location.hash,
        },
        {
          replace: true,
          state: location.state,
        },
      );
    },
    [location.hash, location.pathname, location.state, navigate],
  );

  const reviewCamerasParam = useMemo(() => {
    const selected: string | undefined = reviewSearchParams["cameras"];

    if (!selected) {
      return reviewCameras.join(",");
    }

    const selectedCameras = new Set(selected.split(","));
    return reviewCameras
      .filter((camera) => selectedCameras.has(camera))
      .join(",");
  }, [reviewCameras, reviewSearchParams]);

  // review paging

  const [beforeTs, setBeforeTs] = useState(
    reviewFilter?.before !== undefined
      ? Math.ceil(reviewFilter.before)
      : Math.ceil(Date.now() / 1000),
  );
  const last24Hours = useMemo(() => {
    return { before: beforeTs, after: getHoursAgo(24) };
  }, [beforeTs]);
  const selectedTimeRange = useMemo(() => {
    if (
      reviewFilter?.after === undefined ||
      reviewFilter?.before === undefined
    ) {
      return last24Hours;
    }

    return {
      before: Math.ceil(reviewFilter.before),
      after: Math.floor(reviewFilter.after),
    };
  }, [last24Hours, reviewFilter]);

  const persistSessionSnapshot = useCallback((update: ReviewSessionUpdate) => {
    const previous = lastSessionRef.current;
    const next: ReviewSessionSnapshot = {
      version: 1,
      camera: update.camera ?? previous.camera,
      reviewId:
        update.reviewId === null
          ? undefined
          : (update.reviewId ?? previous.reviewId),
      timestamp: update.timestamp ?? previous.timestamp,
      playing: update.playing ?? previous.playing,
      timelineType: update.timelineType ?? previous.timelineType,
    };
    lastSessionRef.current = next;
    writeReviewSessionSnapshot(next);
    return next;
  }, []);

  const handleRecordingSessionUpdate = useCallback(
    (update: ReviewSessionUpdate, syncUrl: boolean = true) => {
      const next = persistSessionSnapshot(update);

      if (!syncUrl) {
        return;
      }

      const searchUpdate: ReviewSessionSearchUpdate = {};
      if (update.camera !== undefined || update.timestamp !== undefined) {
        searchUpdate.cameraTimestamp =
          next.camera && next.timestamp
            ? { camera: next.camera, timestamp: next.timestamp }
            : null;
      }
      if (update.reviewId !== undefined) {
        searchUpdate.reviewId = update.reviewId ?? null;
      }
      if (update.timelineType !== undefined) {
        searchUpdate.timelineType = update.timelineType;
      }
      if (Object.keys(searchUpdate).length > 0) {
        updateUrlSession(searchUpdate);
      }
      setRecording((previous) => {
        if (!previous) {
          return previous;
        }
        const next = {
          ...previous,
          camera: update.camera ?? previous.camera,
          startTime: update.timestamp ?? previous.startTime,
          reviewId:
            update.reviewId === null
              ? undefined
              : (update.reviewId ?? previous.reviewId),
          timelineType: update.timelineType ?? previous.timelineType,
        };
        if (
          next.camera === previous.camera &&
          next.startTime === previous.startTime &&
          next.reviewId === previous.reviewId &&
          next.timelineType === previous.timelineType
        ) {
          return previous;
        }
        return next;
      });
    },
    [persistSessionSnapshot, updateUrlSession],
  );

  const openRecording = useCallback(
    (start?: RecordingStartingPoint, filterOverride?: ReviewFilter) => {
      if (!start) {
        setRecording(undefined);
        lastSessionRef.current = { version: 1 };
        writeReviewSessionSnapshot({ version: 1 });
        updateUrlSession({
          reviewId: null,
          cameraTimestamp: null,
          timelineType: null,
          group: null,
        });
        return;
      }

      const nextTimelineType =
        start.timelineType ??
        lastSessionRef.current.timelineType ??
        savedTimelineType ??
        "timeline";
      const urlFilter: ReviewFilter = filterOverride
        ? { ...filterOverride }
        : {
            ...(reviewFilter ?? {}),
            after: reviewFilter?.after ?? selectedTimeRange.after,
            before: reviewFilter?.before ?? selectedTimeRange.before,
          };

      setReviewFilter(urlFilter);
      setStartTime(start.startTime);
      setReviewGroup(undefined);
      const nextRecording: RecordingStartingPoint = {
        ...start,
        timelineType: nextTimelineType,
      };
      setRecording(nextRecording);

      const snapshot: ReviewSessionSnapshot = {
        version: 1,
        camera: start.camera,
        reviewId: start.reviewId,
        timestamp: start.startTime,
        playing: true,
        timelineType: nextTimelineType,
      };
      lastSessionRef.current = snapshot;
      writeReviewSessionSnapshot(snapshot);
      updateUrlSession({
        reviewId: start.reviewId ?? null,
        cameraTimestamp: {
          camera: start.camera,
          timestamp: start.startTime,
        },
        timelineType: nextTimelineType,
        filter: urlFilter,
        group: null,
        severity: start.severity,
      });
    },
    [reviewFilter, savedTimelineType, selectedTimeRange, updateUrlSession],
  );

  const updateSeverity = useCallback(
    (newSeverity: ReviewSeverity) => {
      setSeverity(newSeverity);
      updateUrlSession({ severity: newSeverity });
    },
    [updateUrlSession],
  );

  const onUpdateFilter = useCallback(
    (newFilter: ReviewFilter) => {
      setReviewFilter(newFilter);
      setReviewGroup(undefined);
      updateUrlSession({ filter: newFilter, group: null });
    },
    [updateUrlSession],
  );

  // restore and validate session state

  const initialSyncDoneRef = useRef(false);
  const initialReviewValidationRef = useRef(false);

  useEffect(() => {
    if (!config || !timezone || initialSyncDoneRef.current) {
      return;
    }
    initialSyncDoneRef.current = true;

    if (initialSession.invalidSharedLink) {
      toast.error(t("recordings.invalidSharedLink"), {
        position: "top-center",
      });
      updateUrlSession({ cameraTimestamp: null });
    }

    let nextFilter = reviewFilter;
    if (initialSession.group) {
      const group = config.camera_groups[initialSession.group];
      const isBirdseyeOnly =
        group?.cameras.length === 1 && group.cameras[0] === "birdseye";
      if (group && !isBirdseyeOnly) {
        nextFilter = { ...(reviewFilter ?? {}), cameras: group.cameras };
        setReviewFilter(nextFilter);
      } else {
        setReviewGroup(undefined);
        updateUrlSession({ group: null });
      }
    }

    if (!recording) {
      return;
    }

    if (reviewCameras.length === 0) {
      toast.error(t("events.noAvailableCameras"), {
        position: "top-center",
      });
      setRecording(undefined);
      lastSessionRef.current = { version: 1 };
      writeReviewSessionSnapshot({ version: 1 });
      updateUrlSession({
        reviewId: null,
        cameraTimestamp: null,
        timelineType: null,
        group: null,
      });
      return;
    }

    let nextRecording = recording;
    if (!reviewCameras.includes(recording.camera)) {
      const fallbackCamera = reviewCameras[0];
      toast.error(t("recordings.invalidSharedCamera"), {
        position: "top-center",
      });
      nextRecording = { ...recording, camera: fallbackCamera };
      setRecording(nextRecording);
    }

    const nextSnapshot: ReviewSessionSnapshot = {
      ...lastSessionRef.current,
      camera: nextRecording.camera,
      reviewId: nextRecording.reviewId,
      timestamp: nextRecording.startTime,
      timelineType:
        nextRecording.timelineType ?? savedTimelineType ?? "timeline",
    };
    lastSessionRef.current = nextSnapshot;
    writeReviewSessionSnapshot(nextSnapshot);

    updateUrlSession({
      reviewId: nextRecording.reviewId ?? null,
      cameraTimestamp: {
        camera: nextRecording.camera,
        timestamp: nextRecording.startTime,
      },
      timelineType: nextSnapshot.timelineType ?? "timeline",
      filter: nextFilter ?? null,
      group: reviewGroup ?? null,
      severity: severity,
    });
  }, [
    config,
    initialSession.group,
    initialSession.invalidSharedLink,
    recording,
    reviewCameras,
    reviewFilter,
    reviewGroup,
    savedTimelineType,
    severity,
    t,
    timezone,
    updateUrlSession,
  ]);

  useEffect(() => {
    const reviewId = recording?.reviewId;
    if (
      !config ||
      !timezone ||
      !reviewId ||
      initialReviewValidationRef.current
    ) {
      return;
    }
    initialReviewValidationRef.current = true;

    let cancelled = false;
    axios
      .get(`review/${reviewId}`)
      .then((resp) => {
        if (!cancelled && resp.status !== 200) {
          throw new Error("invalid review");
        }
      })
      .catch((error: unknown) => {
        if (cancelled) {
          return;
        }
        const status = axios.isAxiosError(error)
          ? error.response?.status
          : undefined;
        if (status !== 404 && status !== 403 && status !== 401) {
          return;
        }

        toast.error(t("events.invalidReviewSession"), {
          position: "top-center",
        });
        const nextSnapshot = {
          ...lastSessionRef.current,
          reviewId: undefined,
        };
        lastSessionRef.current = nextSnapshot;
        writeReviewSessionSnapshot(nextSnapshot);
        setRecording((previous) =>
          previous ? { ...previous, reviewId: undefined } : previous,
        );
        updateUrlSession({ reviewId: null });
      });

    return () => {
      cancelled = true;
    };
  }, [config, recording?.reviewId, t, timezone, updateUrlSession]);

  useEffect(() => {
    if (!pendingReviewId || !config || !timezone || !allowedCameras) {
      return;
    }

    let cancelled = false;
    axios
      .get(`review/${pendingReviewId}`)
      .then((resp) => {
        if (
          cancelled ||
          resp.status !== 200 ||
          !resp.data ||
          !resp.data.camera
        ) {
          throw new Error("invalid review");
        }
        const startTime = resp.data.start_time - REVIEW_PADDING;
        const bounds = getReviewDayBoundsForDate(new Date(startTime * 1000));
        const nextFilter: ReviewFilter = {
          ...(reviewFilter ?? {}),
          after: reviewFilter?.after ?? bounds.after,
          before: reviewFilter?.before ?? bounds.before,
        };
        openRecording(
          {
            camera: resp.data.camera,
            startTime,
            severity: resp.data.severity ?? "alert",
            timelineType:
              initialSession.timelineType ??
              lastSessionRef.current.timelineType,
            reviewId: pendingReviewId,
            navigationSource: initialSession.navigationSource,
          },
          nextFilter,
        );
        setPendingReviewId(null);
      })
      .catch(() => {
        if (cancelled) {
          return;
        }
        toast.error(t("recordings.invalidSharedLink"), {
          position: "top-center",
        });
        updateUrlSession({ reviewId: null });
        setPendingReviewId(null);
      });

    return () => {
      cancelled = true;
    };
    // only resolve the legacy id-only link once
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [allowedCameras, config, pendingReviewId, timezone]);

  // we want to update the items whenever the severity changes
  useEffect(() => {
    if (recording) {
      return;
    }

    const now = Date.now() / 1000;

    if (now - beforeTs > 60) {
      setBeforeTs(now);
    }

    // only refresh when severity changes
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [severity]);

  const reviewSegmentFetcher = useCallback((key: Array<string> | string) => {
    const [path, params] = Array.isArray(key) ? key : [key, undefined];
    return axios.get(path, { params }).then((res) => res.data);
  }, []);

  const getKey = useCallback(() => {
    if (!timezone) {
      return null;
    }

    const params = {
      cameras: reviewCamerasParam,
      labels: reviewSearchParams["labels"],
      zones: reviewSearchParams["zones"],
      reviewed: null, // We want both reviewed and unreviewed items as we filter in the UI
      before: reviewSearchParams["before"] || last24Hours.before,
      after: reviewSearchParams["after"] || last24Hours.after,
      fields: REVIEW_LIST_FIELDS,
    };
    return ["review", params];
  }, [reviewSearchParams, reviewCamerasParam, last24Hours, timezone]);

  const { data: reviews, mutate: updateSegments } = useSWR<ReviewSegment[]>(
    getKey,
    reviewSegmentFetcher,
    {
      revalidateOnFocus: false,
      revalidateOnReconnect: false,
      keepPreviousData: true,
    },
  );

  const [liveReviews, setLiveReviews] = useState<Record<string, ReviewSegment>>(
    {},
  );
  const reviewUpdate = useFrigateReviews();
  const [endedReviews, setEndedReviews] = useState(
    new Map<string, ReviewSegment>(),
  );

  const activeReviewCameras = useMemo(() => {
    const selected = reviewFilter?.cameras;
    if (!selected || selected.length === 0) {
      return reviewCameras;
    }
    return reviewCameras.filter((camera) => selected.includes(camera));
  }, [reviewCameras, reviewFilter]);

  const reviewMatchesLiveFilters = useCallback(
    (review: ReviewSegment) => {
      if (!activeReviewCameras.includes(review.camera)) {
        return false;
      }
      if (reviewFilter?.labels?.length) {
        const labels = new Set(
          (review.data?.objects ?? []).map((label) =>
            label.replace("-verified", ""),
          ),
        );
        if (!reviewFilter.labels.some((label) => labels.has(label))) {
          return false;
        }
      }
      if (reviewFilter?.zones?.length) {
        const zones = review.data?.zones ?? [];
        if (!reviewFilter.zones.some((zone) => zones.includes(zone))) {
          return false;
        }
      }
      return true;
    },
    [activeReviewCameras, reviewFilter],
  );

  const mergedReviews = useMemo(() => {
    if (!reviews) {
      return reviews;
    }

    const merged = [...reviews];
    const indices = new Map(reviews.map((review, index) => [review.id, index]));
    Object.values(liveReviews).forEach((liveReview) => {
      const existingIndex = indices.get(liveReview.id);
      if (existingIndex !== undefined) {
        merged[existingIndex] = liveReview;
      } else if (reviewMatchesLiveFilters(liveReview)) {
        indices.set(liveReview.id, merged.length);
        merged.push(liveReview);
      }
    });

    return merged.sort((a, b) => (b.start_time ?? 0) - (a.start_time ?? 0));
  }, [liveReviews, reviewMatchesLiveFilters, reviews]);

  const reviewItems = useMemo<SegmentedReviewData>(() => {
    if (!mergedReviews) {
      return undefined;
    }

    const all: ReviewSegment[] = [];
    const alerts: ReviewSegment[] = [];
    const detections: ReviewSegment[] = [];
    const motion: ReviewSegment[] = [];

    mergedReviews.forEach((segment) => {
      all.push(segment);

      switch (segment.severity) {
        case "alert":
          alerts.push(segment);
          break;
        case "detection":
          detections.push(segment);
          break;
        default:
          motion.push(segment);
          break;
      }
    });

    return {
      all: all,
      alert: alerts,
      detection: detections,
      significant_motion: motion,
    };
  }, [mergedReviews]);

  // update review items in place when a review segment is streamed
  useEffect(() => {
    if (!reviewUpdate?.after?.id) {
      return;
    }

    const updatedReview = reviewUpdate.after;
    setLiveReviews((previous) => {
      if (previous[updatedReview.id] === updatedReview) {
        return previous;
      }
      return { ...previous, [updatedReview.id]: updatedReview };
    });

    if (!reviews) {
      return;
    }

    if (reviewUpdate.type === "end") {
      updateSegments(
        (data) => {
          if (!data) return data;
          return data.map((seg) =>
            seg.id === updatedReview.id ? updatedReview : seg,
          );
        },
        { revalidate: false, populateCache: true },
      );
      setEndedReviews((prev) =>
        new Map(prev).set(updatedReview.id, updatedReview),
      );
      return;
    }

    if (reviewUpdate.type === "new") {
      // Live segments are merged locally so a fixed time range does not
      // block new events from appearing in the recording list.
      return;
    }

    if (reviewUpdate.type === "update" || reviewUpdate.type === "genai") {
      updateSegments(
        (data) => {
          if (!data) return data;
          return data.map((seg) =>
            seg.id === updatedReview.id ? updatedReview : seg,
          );
        },
        { revalidate: false, populateCache: true },
      );
      return;
    }
    // reviews is intentionally excluded - only used to guard against
    // updating the SWR cache before data has loaded
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reviewUpdate, updateSegments]);

  const currentItems = useMemo(() => {
    if (!reviewItems || !severity) {
      return null;
    }

    let current;

    if (reviewFilter?.showAll) {
      current = reviewItems.all;
    } else {
      current = reviewItems[severity];
    }

    if (!current || current.length == 0) {
      return [];
    }

    if (!showReviewed) {
      return current.filter((seg) => !seg.has_been_reviewed);
    } else {
      return current;
    }
  }, [severity, reviewFilter, showReviewed, reviewItems]);

  // overlay end_time updates onto currentItems without re-running
  // the has_been_reviewed filter, so hover-reviewed items stay visible
  const displayItems = useMemo(() => {
    if (!currentItems || endedReviews.size === 0) return currentItems;
    return currentItems.map((seg) => endedReviews.get(seg.id) ?? seg);
  }, [currentItems, endedReviews]);

  // review summary

  const { data: reviewSummary, mutate: updateSummary } = useSWR<ReviewSummary>(
    timezone
      ? [
          "review/summary",
          {
            timezone: timezone,
            cameras: reviewCamerasParam,
            labels: reviewSearchParams["labels"] ?? null,
            zones: reviewSearchParams["zones"] ?? null,
          },
        ]
      : null,
    {
      revalidateOnFocus: true,
      refreshInterval: 30000,
      revalidateOnReconnect: false,
    },
  );

  const reloadData = useCallback(() => {
    setBeforeTs(Date.now() / 1000);
    updateSummary();
  }, [updateSummary]);

  // recordings summary

  const { data: recordingsSummary } = useSWR<RecordingsSummary>(
    timezone
      ? [
          "recordings/summary",
          {
            timezone: timezone,
            cameras: reviewCamerasParam,
          },
        ]
      : null,
  );

  // preview videos
  const previewTimes = useMemo(() => {
    const startDate = new Date(selectedTimeRange.after * 1000);
    startDate.setUTCMinutes(0, 0, 0);

    const endDate = new Date(selectedTimeRange.before * 1000);
    endDate.setHours(endDate.getHours() + 1, 0, 0, 0);

    return {
      after: startDate.getTime() / 1000,
      before: endDate.getTime() / 1000,
    };
  }, [selectedTimeRange]);

  const allPreviews = useCameraPreviews(
    previewTimes ?? { after: 0, before: 0 },
    {
      fetchPreviews: previewTimes != undefined,
      refreshOnHourRollover: true,
    },
  );

  // review status

  const markItemsAsReviewed = useCallback(
    async (
      currentItems: ReviewSegment[],
      itemsToMarkReviewed: ReviewSegment[] | undefined = undefined,
    ) => {
      const candidates = itemsToMarkReviewed ?? currentItems;
      const reviewList = Array.from(
        new Set(
          candidates
            .filter((seg) => seg.end_time && !seg.has_been_reviewed)
            .map((seg) => seg.id),
        ),
      );

      if (reviewList.length == 0) {
        return;
      }

      await axios.post(`reviews/viewed`, {
        ids: reviewList,
        reviewed: true,
      });

      const reviewedIds = new Set(reviewList);
      updateSegments(
        (data: ReviewSegment[] | undefined) => {
          if (!data) {
            return data;
          }

          return data.map((seg) =>
            reviewedIds.has(seg.id) ? { ...seg, has_been_reviewed: true } : seg,
          );
        },
        { revalidate: false, populateCache: true },
      );

      reloadData();

      if (reviewFilter?.after != undefined) {
        updateSegments();
      }
    },
    [reloadData, updateSegments, reviewFilter],
  );

  const markItemAsReviewed = useCallback(
    async (review: ReviewSegment) => {
      const resp = await axios.post(`reviews/viewed`, {
        ids: [review.id],
        reviewed: true,
      });

      if (resp.status == 200) {
        updateSegments(
          (data: ReviewSegment[] | undefined) => {
            if (!data) {
              return data;
            }

            const reviewIndex = data.findIndex((item) => item.id == review.id);
            if (reviewIndex == -1) {
              return data;
            }

            const newData = [
              ...data.slice(0, reviewIndex),
              { ...data[reviewIndex], has_been_reviewed: true },
              ...data.slice(reviewIndex + 1),
            ];

            return newData;
          },
          { revalidate: false, populateCache: true },
        );

        updateSummary(
          (data: ReviewSummary | undefined) => {
            if (!data) {
              return data;
            }

            const day = new Date(review.start_time * 1000);
            const today = new Date();
            today.setHours(0, 0, 0, 0);

            let key;
            if (day.getTime() > today.getTime()) {
              key = "last24Hours";
            } else {
              key = `${day.getFullYear()}-${("0" + (day.getMonth() + 1)).slice(-2)}-${("0" + day.getDate()).slice(-2)}`;
            }

            if (!Object.keys(data).includes(key)) {
              return data;
            }

            const item = data[key];
            return {
              ...data,
              [key]: {
                ...item,
                reviewed_alert:
                  review.severity == "alert"
                    ? item.reviewed_alert + 1
                    : item.reviewed_alert,
                reviewed_detection:
                  review.severity == "detection"
                    ? item.reviewed_detection + 1
                    : item.reviewed_detection,
              },
            };
          },
          { revalidate: false, populateCache: true },
        );
      }
    },
    [updateSegments, updateSummary],
  );

  const recordingAllCameras = reviewFilter?.cameras ?? reviewCameras;
  const recordingCamera = useMemo(() => {
    if (!recording) {
      return undefined;
    }
    if (!config || reviewCameras.length === 0) {
      return undefined;
    }
    return reviewCameras.includes(recording.camera)
      ? recording.camera
      : reviewCameras[0];
  }, [config, recording, reviewCameras]);

  if (!timezone || !config) {
    return <ActivityIndicator />;
  }

  if (recording) {
    if (!mergedReviews || !recordingCamera) {
      return <ActivityIndicator />;
    }

    return (
      <RecordingView
        startCamera={recordingCamera}
        startTime={recording.startTime}
        initialSelectTarget={recording.selectTarget === true}
        initialTimelineType={
          recording.timelineType ??
          initialSession.timelineType ??
          savedTimelineType ??
          "timeline"
        }
        initialPlaying={initialPlaying}
        initialReviewId={recording.reviewId}
        navigationSource={recording.navigationSource}
        allCameras={recordingAllCameras}
        reviewItems={mergedReviews}
        reviewSummary={reviewSummary}
        allPreviews={allPreviews}
        timeRange={selectedTimeRange}
        filter={reviewFilter}
        updateFilter={onUpdateFilter}
        refreshData={reloadData}
        onSessionUpdate={handleRecordingSessionUpdate}
        onMotionSearch={(camera) => {
          setMotionSearchCamera(camera);
          openRecording(undefined);
        }}
      />
    );
  }

  return motionSearchCamera ? (
    !config || !selectedMotionSearchCamera ? (
      <ActivityIndicator />
    ) : (
      <MotionSearchView
        config={config}
        cameras={reviewCameras}
        selectedCamera={selectedMotionSearchCamera}
        onCameraSelect={handleMotionSearchCameraSelect}
        cameraLocked={true}
        selectedDay={motionSearchDay}
        onDaySelect={handleMotionSearchDaySelect}
        timeRange={motionSearchTimeRange}
        timezone={timezone}
        onBack={closeMotionSearch}
      />
    )
  ) : (
    <EventView
      reviewItems={reviewItems}
      currentReviewItems={displayItems}
      reviewSummary={reviewSummary}
      recordingsSummary={recordingsSummary}
      relevantPreviews={allPreviews}
      timeRange={selectedTimeRange}
      filter={reviewFilter}
      severity={severity ?? "alert"}
      startTime={startTime}
      showReviewed={showReviewed ?? false}
      setShowReviewed={setShowReviewed}
      setSeverity={updateSeverity}
      markItemAsReviewed={markItemAsReviewed}
      markItemsAsReviewed={markItemsAsReviewed}
      onOpenRecording={openRecording}
      motionPreviewsCamera={motionPreviewsCamera ?? null}
      setMotionPreviewsCamera={(camera) =>
        setMotionPreviewsCamera(camera ?? undefined)
      }
      setMotionSearchCamera={setMotionSearchCamera}
      pullLatestData={reloadData}
      updateFilter={onUpdateFilter}
    />
  );
}

function getHoursAgo(hours: number): number {
  const now = new Date();
  now.setHours(now.getHours() - hours);
  return Math.ceil(now.getTime() / 1000);
}
