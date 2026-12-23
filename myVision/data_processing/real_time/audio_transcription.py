"""Handle processing audio for speech transcription using sherpa-onnx with FFmpeg pipe."""

import collections
import logging
import os
import queue
import threading
import time
import uuid
from typing import TYPE_CHECKING, Any

import numpy as np

from myVision.comms.inter_process import InterProcessRequestor
from myVision.config import CameraConfig, FrigateConfig
from myVision.config.classification import AudioTranscriptionModelEnum
from myVision.const import AUDIO_DURATION, MODEL_CACHE_DIR
from myVision.data_processing.common.audio_transcription.model import (
    AudioTranscriptionModelRunner,
)
from myVision.data_processing.real_time.transcription_protocol import (
    TranscriptionMessage,
    serialize_transcription_message,
)
from myVision.data_processing.real_time.whisper_online import (
    FasterWhisperASR,
    OnlineASRProcessor,
)
from myVision.util.audio import (
    clean_transcript,
    pcm16_to_wav,
    resolve_language,
    stitch_transcripts,
)

from ..types import DataProcessorMetrics
from .api import RealTimeProcessorApi

if TYPE_CHECKING:
    # importing myVision.genai eagerly would pull the provider SDKs into the
    # audio process even when transcription runs on a local model
    from myVision.genai.manager import GenAIClientManager

logger = logging.getLogger(__name__)

# Number of ~0.975s audio detector chunks per GenAI request. The window advances
# one chunk at a time, so two chunks means a 50% overlap: every word lands whole
# in at least one window, which whisper-family models need to avoid hallucinating
# on a clipped clip. The cadence is fixed by the audio detector's frame size, so
# this is a constant rather than a config knob.
GENAI_WINDOW_CHUNKS = 2

# Bound the queue at ~30s of audio so a slow or hung provider cannot grow it
# without limit. The producer is the ffmpeg read thread and must never block.
AUDIO_QUEUE_MAXSIZE = int(30 / AUDIO_DURATION)

# A backed-up queue drops a chunk per cycle, so warning on each one would spam
# the log once a second per camera for as long as the provider stays slow.
AUDIO_DROP_WARN_INTERVAL = 10.0

# Bound long continuous utterances so live captions do not accumulate an
# ever-growing block of text. These are intentionally conservative: short
# pauses still end utterances normally, and these limits only force a stable
# break for continuous speech.
MAX_UTTERANCE_SECONDS = 15.0
MAX_UTTERANCE_CHARS = 240

# Bounded retry behavior for transient cloud transcription failures.
GENAI_TRANSCRIBE_MAX_ATTEMPTS = 3
GENAI_RETRY_BASE_DELAY_SECONDS = 0.25
_RETRYABLE_TRANSCRIPTION_STATUSES = frozenset({408, 409, 425, 429, 500, 502, 503, 504})
_RETRYABLE_TRANSCRIPTION_TYPE_HINTS = (
    "timeout",
    "connection",
    "ratelimit",
    "serviceunavailable",
)


def _transcription_status_code(exc: Exception) -> int | None:
    for candidate in (
        getattr(exc, "status_code", None),
        getattr(exc, "status", None),
        getattr(getattr(exc, "response", None), "status_code", None),
    ):
        if isinstance(candidate, int):
            return candidate
    return None


def _is_retryable_transcription_error(exc: Exception) -> bool:
    status = _transcription_status_code(exc)
    if status is not None:
        return status in _RETRYABLE_TRANSCRIPTION_STATUSES

    error_name = type(exc).__name__.lower()
    return any(hint in error_name for hint in _RETRYABLE_TRANSCRIPTION_TYPE_HINTS)


def _legacy_transcription_protocol_enabled() -> bool:
    return os.environ.get("FRIGATE_LEGACY_LIVE_TRANSCRIPTION", "").lower() in {
        "1",
        "true",
        "yes",
    }


class AudioTranscriptionRealTimeProcessor(RealTimeProcessorApi):
    def __init__(
        self,
        config: FrigateConfig,
        camera_config: CameraConfig,
        requestor: InterProcessRequestor,
        model_runner: AudioTranscriptionModelRunner | None,
        metrics: DataProcessorMetrics,
        stop_event: threading.Event,
        genai_manager: "GenAIClientManager | None" = None,
    ):
        super().__init__(config, metrics)
        self.config = config
        self.camera_config = camera_config
        self.requestor = requestor
        self.stream: Any = None
        self.whisper_model: FasterWhisperASR | None = None
        self.model_runner = model_runner
        self.genai_manager = genai_manager
        self.transcription_segments: list[str] = []
        self.audio_queue: queue.Queue[tuple[dict[str, Any], np.ndarray]] = queue.Queue(
            maxsize=AUDIO_QUEUE_MAXSIZE
        )
        self.stop_event = stop_event
        self._use_genai = not isinstance(
            config.audio_transcription.model, AudioTranscriptionModelEnum
        )
        # sliding window of raw int16 chunks; the deque's maxlen is what evicts
        # the oldest chunk and so produces the overlap
        self._genai_window: collections.deque[np.ndarray] = collections.deque(
            maxlen=GENAI_WINDOW_CHUNKS
        )
        self._genai_committed = ""
        # set by the producer when it discards a chunk, so the consumer knows the
        # audio it is about to receive is not contiguous with what it buffered
        self._audio_dropped = threading.Event()
        self._last_drop_warning = 0.0
        self._utterance_id = ""
        self._utterance_seq = 0
        self._utterance_started_at: float | None = None
        self._last_emitted_text = ""
        self._pending_timestamp: float | None = None
        self._pending_audio_timestamp: float | None = None
        self._pending_window_seconds: float | None = None
        self._start_new_utterance()

    def _start_new_utterance(self) -> None:
        self._utterance_id = f"{self.camera_config.name}-{uuid.uuid4().hex[:12]}"
        self._utterance_seq = 0
        self._utterance_started_at = None
        self._last_emitted_text = ""

    def _record_window_timing(self, window_seconds: float | None) -> None:
        self._pending_timestamp = time.time()
        self._pending_audio_timestamp = time.monotonic()
        self._pending_window_seconds = window_seconds

    def _should_force_endpoint(self, text: str) -> bool:
        now = time.monotonic()
        if self._utterance_started_at is None:
            self._utterance_started_at = now

        return (
            len(text) >= MAX_UTTERANCE_CHARS
            or (now - self._utterance_started_at) >= MAX_UTTERANCE_SECONDS
        )

    def _emit_transcription(
        self,
        mode: str,
        text: str,
        *,
        timestamp: float | None = None,
        window_seconds: float | None = None,
    ) -> None:
        message = TranscriptionMessage(
            utterance_id=self._utterance_id,
            seq=self._utterance_seq,
            mode=mode,  # type: ignore[arg-type]
            text=text,
            timestamp=timestamp
            if timestamp is not None
            else (
                self._pending_timestamp
                if self._pending_timestamp is not None
                else time.time()
            ),
            audio_timestamp=self._pending_audio_timestamp,
            window_seconds=window_seconds
            if window_seconds is not None
            else self._pending_window_seconds,
        )
        self._utterance_seq += 1
        payload = serialize_transcription_message(
            message,
            legacy=_legacy_transcription_protocol_enabled(),
        )
        self.requestor.send_data(
            f"{self.camera_config.name}/audio/transcription",
            payload,
        )

    def _send_clear(self) -> None:
        self._emit_transcription(
            "clear",
            "",
            timestamp=time.time(),
        )

    def _publish_transcription_result(
        self,
        text: str,
        is_endpoint: bool,
        *,
        timestamp: float | None = None,
        window_seconds: float | None = None,
    ) -> None:
        if not text:
            return

        if is_endpoint:
            self._emit_transcription(
                "end",
                text,
                timestamp=timestamp,
                window_seconds=window_seconds,
            )
            return

        if text == self._last_emitted_text:
            return

        if self._last_emitted_text and text.startswith(self._last_emitted_text):
            delta = text[len(self._last_emitted_text) :]
            if delta:
                self._emit_transcription(
                    "delta",
                    delta,
                    timestamp=timestamp,
                    window_seconds=window_seconds,
                )
                self._last_emitted_text = text
            return

        self._emit_transcription(
            "cumulative",
            text,
            timestamp=timestamp,
            window_seconds=window_seconds,
        )
        self._last_emitted_text = text

    def __build_recognizer(self) -> None:
        if self._use_genai:
            # nothing local to load; never import sherpa or FasterWhisperASR
            return

        try:
            if self.config.audio_transcription.model_size == "large":
                # Whisper models need to be per-process and can only run one stream at a time
                # TODO: try parallel: https://github.com/SYSTRAN/faster-whisper/issues/100
                logger.debug(f"Loading Whisper model for {self.camera_config.name}")
                self.whisper_model = FasterWhisperASR(
                    modelsize="tiny",
                    device="cuda"
                    if self.config.audio_transcription.device == "GPU"
                    else "cpu",
                    lan=self.config.audio_transcription.language,
                    model_dir=os.path.join(MODEL_CACHE_DIR, "whisper"),
                )
                self.whisper_model.use_vad()
                self.stream = OnlineASRProcessor(
                    asr=self.whisper_model,
                )
            elif self.model_runner is not None:
                logger.debug(f"Loading sherpa stream for {self.camera_config.name}")
                self.stream = self.model_runner.model.create_stream()
            logger.debug(
                f"Audio transcription (live) initialized for {self.camera_config.name}"
            )
        except Exception as e:
            logger.error(
                f"Failed to initialize live streaming audio transcription: {e}"
            )

    def __process_audio_stream(self, audio_data: np.ndarray) -> tuple[str, bool] | None:
        # must precede both the model_runner guard (model_runner is None on this
        # path) and the float32 normalization below (GenAI wants untouched int16)
        if self._use_genai:
            return self.__process_audio_genai(audio_data)

        if self.model_runner is None:
            logger.debug("Audio transcription (live) model runner not initialized")
            return None

        if (
            self.model_runner.model is None
            and self.config.audio_transcription.model_size == "small"
        ):
            logger.debug("Audio transcription (live) model not initialized")
            return None

        if not self.stream:
            self.__build_recognizer()

        try:
            self._record_window_timing(AUDIO_DURATION)

            if audio_data.dtype != np.float32:
                audio_data = audio_data.astype(np.float32)

            if audio_data.max() > 1.0 or audio_data.min() < -1.0:
                audio_data = audio_data / 32768.0  # Normalize from int16

            rms = float(np.sqrt(np.mean(np.absolute(np.square(audio_data)))))
            logger.debug(f"Audio chunk size: {audio_data.size}, RMS: {rms:.4f}")

            if self.config.audio_transcription.model_size == "large":
                # large model
                self.stream.insert_audio_chunk(audio_data)
                output = self.stream.process_iter()
                text = output[2].strip()
                is_endpoint = (
                    text.endswith((".", "!", "?"))
                    and sum(len(str(lines)) for lines in self.transcription_segments)
                    > 300
                )

                if text:
                    self.transcription_segments.append(text)
                concatenated_text = " ".join(self.transcription_segments)
                logger.debug(f"Concatenated transcription: '{concatenated_text}'")
                text = concatenated_text

            else:
                # small model
                self.stream.accept_waveform(16000, audio_data)

                while self.model_runner.model.is_ready(self.stream):
                    self.model_runner.model.decode_stream(self.stream)

                text = self.model_runner.model.get_result(self.stream).strip()
                is_endpoint = self.model_runner.model.is_endpoint(self.stream)

            logger.debug(f"Transcription result: '{text}'")

            if not text:
                logger.debug("No transcription, returning")
                return None

            is_endpoint = is_endpoint or self._should_force_endpoint(text)
            logger.debug(f"Endpoint detected: {is_endpoint}")

            if is_endpoint and self.config.audio_transcription.model_size == "small":
                # reset sherpa if we've reached an endpoint
                self.model_runner.model.reset(self.stream)

            return text, is_endpoint
        except Exception as e:
            logger.error(f"Error processing audio stream: {e}")
            return None

    def _transcribe_with_retry(
        self,
        client: Any,
        wav: bytes,
        language: str | None,
    ) -> Any:
        last_error: Exception | None = None

        for attempt in range(1, GENAI_TRANSCRIBE_MAX_ATTEMPTS + 1):
            try:
                return client.transcribe(wav, language=language)
            except Exception as exc:
                status = _transcription_status_code(exc)
                retryable = _is_retryable_transcription_error(exc)
                logger.warning(
                    "Live transcription request failed for %s "
                    "(type=%s, status=%s, attempt=%d/%d, retryable=%s)",
                    self.camera_config.name,
                    type(exc).__name__,
                    status,
                    attempt,
                    GENAI_TRANSCRIBE_MAX_ATTEMPTS,
                    retryable,
                )
                last_error = exc

                if (
                    not retryable
                    or attempt >= GENAI_TRANSCRIBE_MAX_ATTEMPTS
                    or self.stop_event.wait(
                        GENAI_RETRY_BASE_DELAY_SECONDS * (2 ** (attempt - 1))
                    )
                ):
                    raise

        if last_error is not None:
            raise last_error

        return None

    def __process_audio_genai(self, audio_data: np.ndarray) -> tuple[str, bool] | None:
        """Transcribe a sliding overlapped window through the GenAI provider."""
        self._record_window_timing(AUDIO_DURATION)
        client = self.genai_manager.transcribe_client if self.genai_manager else None

        if not client:
            logger.error(
                "audio_transcription.model is '%s' (GenAI provider) but no transcribe "
                "client is configured. Ensure the GenAI provider has 'transcribe' in its roles",
                self.config.audio_transcription.model,
            )
            return None

        if self._audio_dropped.is_set():
            self._audio_dropped.clear()

            # Chunks were discarded between what is buffered and this one, so
            # concatenating them would splice non-adjacent audio into one window
            # and destroy the overlap the stitcher depends on.
            self._genai_window.clear()

            if self._genai_committed:
                # the transcript has a gap in it; close the utterance out rather
                # than stitching across missing speech
                return self.__end_genai_utterance()

        self._genai_window.append(audio_data)

        if len(self._genai_window) < GENAI_WINDOW_CHUNKS:
            # wait for a full window so the first request is never a clipped clip
            return None

        window = np.concatenate(list(self._genai_window))
        self._record_window_timing(AUDIO_DURATION * len(self._genai_window))

        # Silence gate, using the same threshold audio detection uses. Gate the
        # whole window rather than individual chunks; this is the primary cost
        # and privacy brake and is what keeps a quiet camera near zero requests.
        window_as_float = window.astype(np.float32)
        rms = float(np.sqrt(np.mean(np.absolute(np.square(window_as_float)))))

        if rms < self.camera_config.audio.min_volume:
            logger.debug(
                f"Window RMS {rms:.1f} below min_volume, skipping transcription"
            )
            return self.__end_genai_utterance()

        try:
            resolved_language = resolve_language(
                self.config.audio_transcription.language
            )
            text = self._transcribe_with_retry(
                client,
                pcm16_to_wav(window),
                resolved_language,
            )
        except Exception as exc:
            logger.warning(
                "Live transcription request failed for %s after retries "
                "(type=%s, status=%s); resetting utterance and keeping the stream alive",
                self.camera_config.name,
                type(exc).__name__,
                _transcription_status_code(exc),
            )
            self._genai_window.clear()
            return self.__end_genai_utterance()

        # cleaning has to come first: a silent window often comes back as the
        # model's preamble alone, which is silence, not a word to commit
        cleaned = clean_transcript(text)

        if not cleaned:
            return self.__end_genai_utterance()

        self._genai_committed = stitch_transcripts(self._genai_committed, cleaned)

        # no VAD on this path, so mirror the whisper branch's heuristic endpoint
        is_endpoint = (
            self._genai_committed.endswith((".", "!", "?"))
            and len(self._genai_committed) > 300
        ) or self._should_force_endpoint(self._genai_committed)

        logger.debug(f"GenAI transcription: '{self._genai_committed}'")

        return self._genai_committed, is_endpoint

    def __end_genai_utterance(self) -> tuple[str, bool] | None:
        """Close out the current utterance when a window carries no speech."""
        if not self._genai_committed:
            return None

        return self._genai_committed, True

    def process_frame(self, obj_data: dict[str, Any], frame: np.ndarray) -> None:
        pass

    def process_audio(self, obj_data: dict[str, Any], audio: np.ndarray) -> bool | None:
        if audio is None or audio.size == 0:
            logger.debug("No audio data provided for transcription")
            return None

        # enqueue audio data for processing in the thread. never block: the
        # producer is the ffmpeg read thread that audio detection depends on,
        # so on a backlog drop the oldest chunk instead.
        try:
            self.audio_queue.put_nowait((obj_data, audio))
        except queue.Full:
            try:
                self.audio_queue.get_nowait()
                self.audio_queue.task_done()
            except queue.Empty:
                pass

            # the stream now has a hole in it, which the consumer has to know
            # about before it splices the next chunk onto what it already holds
            self._audio_dropped.set()

            now = time.monotonic()

            if now - self._last_drop_warning >= AUDIO_DROP_WARN_INTERVAL:
                self._last_drop_warning = now
                logger.warning(
                    "Audio transcription queue for %s is full, dropping audio. The "
                    "provider is not keeping up with the %.2fs chunk rate",
                    self.camera_config.name,
                    AUDIO_DURATION,
                )

            try:
                self.audio_queue.put_nowait((obj_data, audio))
            except queue.Full:
                pass

        return None

    def run(self) -> None:
        """Run method for the transcription thread to process queued audio data."""
        logger.debug(
            f"Starting audio transcription thread for {self.camera_config.name}"
        )

        # start with an empty transcription
        self._send_clear()
        self._start_new_utterance()

        while not self.stop_event.is_set():
            try:
                # Get audio data from queue with a timeout to check stop_event
                _, audio = self.audio_queue.get(timeout=0.1)
            except queue.Empty:
                continue

            try:
                result = self.__process_audio_stream(audio)

                if result:
                    text, is_endpoint = result
                    logger.debug(
                        f"Transcribed audio: '{text}', Endpoint: {is_endpoint}"
                    )
                    self._publish_transcription_result(
                        text,
                        is_endpoint,
                        timestamp=self._pending_timestamp,
                        window_seconds=self._pending_window_seconds,
                    )
                    if is_endpoint:
                        self.reset()
            except Exception as exc:
                logger.error(
                    "Error processing audio in thread for %s (%s)",
                    self.camera_config.name,
                    type(exc).__name__,
                )
            finally:
                self.audio_queue.task_done()

        logger.debug(
            f"Stopping audio transcription thread for {self.camera_config.name}"
        )

    def clear_audio_queue(self) -> None:
        # Clear the audio queue
        while not self.audio_queue.empty():
            try:
                self.audio_queue.get_nowait()
                self.audio_queue.task_done()
            except queue.Empty:
                break

    def reset(self) -> None:
        if self._use_genai:
            self._genai_committed = ""
            # stale audio carried across an utterance boundary would be
            # re-transcribed into the next one
            self._genai_window.clear()
            self._start_new_utterance()
            logger.debug("Stream reset")
            return

        if self.config.audio_transcription.model_size == "large":
            # finalize the local whisper stream before resetting it
            self.stream.finish()
            self.transcription_segments = []

            # reset whisper
            self.stream.init()
            self.transcription_segments = []
        elif self.model_runner is not None:
            # reset sherpa
            self.model_runner.model.reset(self.stream)

        self._start_new_utterance()
        logger.debug("Stream reset")

    def check_unload_model(self) -> None:
        # regularly called in the loop in audio maintainer
        if self._use_genai:
            # no model to unload, but this is the hook that fires when
            # live_enabled flips off. guard on emptiness: called ~1x/s per camera.
            if self._genai_committed or self._genai_window:
                logger.debug(
                    f"Clearing GenAI transcription state for {self.camera_config.name}"
                )
                self.clear_audio_queue()
                self._genai_committed = ""
                self._genai_window.clear()
                self._send_clear()
                self._start_new_utterance()

            return

        if (
            self.config.audio_transcription.model_size == "large"
            and self.whisper_model is not None
        ):
            logger.debug(f"Unloading Whisper model for {self.camera_config.name}")
            self.clear_audio_queue()
            self.transcription_segments = []
            self.stream = None
            self.whisper_model = None
            self._send_clear()
            self._start_new_utterance()
        if (
            self.config.audio_transcription.model_size == "small"
            and self.stream is not None
        ):
            logger.debug(f"Clearing sherpa stream for {self.camera_config.name}")
            self.stream = None
            self._send_clear()
            self._start_new_utterance()

    def stop(self) -> None:
        """Stop the transcription thread and clean up."""
        self.stop_event.set()
        # Clear the queue to prevent processing stale data
        while not self.audio_queue.empty():
            try:
                self.audio_queue.get_nowait()
                self.audio_queue.task_done()
            except queue.Empty:
                break
        logger.debug(
            f"Transcription thread stop signaled for {self.camera_config.name}"
        )

    def handle_request(
        self, topic: str, request_data: dict[str, Any]
    ) -> dict[str, Any] | None:
        if topic == "clear_audio_recognizer":
            self._send_clear()
            if self._use_genai:
                self.reset()
                return {"message": "Audio transcription state cleared", "success": True}

            self.stream = None
            self.__build_recognizer()
            self._start_new_utterance()
            return {"message": "Audio recognizer cleared and rebuilt", "success": True}
        return None

    def expire_object(self, object_id: str, camera: str) -> None:
        pass
