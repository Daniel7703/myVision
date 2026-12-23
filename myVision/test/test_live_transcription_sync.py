"""Tests for structured live transcription messages and failure handling."""

import json
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

import numpy as np

from myVision.config import FrigateConfig
from myVision.const import AUDIO_DURATION, AUDIO_SAMPLE_RATE
from myVision.data_processing.real_time.audio_transcription import (
    GENAI_TRANSCRIBE_MAX_ATTEMPTS,
    MAX_UTTERANCE_CHARS,
    MAX_UTTERANCE_SECONDS,
    AudioTranscriptionRealTimeProcessor,
)
from myVision.data_processing.real_time.transcription_protocol import (
    TranscriptionMessage,
)

CHUNK_SAMPLES = int(round(AUDIO_DURATION * AUDIO_SAMPLE_RATE))


def _chunk(amplitude: int) -> np.ndarray:
    return np.full(CHUNK_SAMPLES, amplitude, dtype=np.int16)


class _RateLimitError(Exception):
    status_code = 429


class TestLiveTranscriptionSync(unittest.TestCase):
    def setUp(self):
        self.config = FrigateConfig(
            **{
                "mqtt": {"host": "mqtt"},
                "genai": {
                    "whisper_cloud": {
                        "provider": "openai",
                        "model": "gpt-4o-transcribe",
                        "api_key": "secret-key",
                        "roles": ["transcribe"],
                    }
                },
                "audio_transcription": {
                    "enabled": True,
                    "model": "whisper_cloud",
                    "language": "en",
                },
                "cameras": {
                    "back": {
                        "ffmpeg": {
                            "inputs": [
                                {
                                    "path": "rtsp://10.0.0.1:554/video",
                                    "roles": ["detect", "audio"],
                                }
                            ]
                        },
                        "detect": {"height": 1080, "width": 1920, "fps": 5},
                        "audio": {"enabled": True},
                    }
                },
            }
        )
        self.client = MagicMock()
        self.client.transcribe.return_value = "hello"
        self.manager = MagicMock()
        self.manager.transcribe_client = self.client
        self.requestor = MagicMock()
        self.processor = AudioTranscriptionRealTimeProcessor(
            config=self.config,
            camera_config=self.config.cameras["back"],
            requestor=self.requestor,
            model_runner=None,
            metrics=MagicMock(),
            stop_event=threading.Event(),
            genai_manager=self.manager,
        )

    def _feed(self, chunk: np.ndarray):
        return (
            self.processor._AudioTranscriptionRealTimeProcessor__process_audio_stream(
                chunk
            )
        )

    def test_protocol_message_serialization(self):
        message = TranscriptionMessage(
            utterance_id="u1",
            seq=2,
            mode="delta",
            text=" world",
            timestamp=12.5,
            window_seconds=1.95,
        )

        payload = message.as_dict()
        self.assertEqual(payload["version"], 1)
        self.assertEqual(payload["utterance_id"], "u1")
        self.assertEqual(payload["seq"], 2)
        self.assertEqual(payload["mode"], "delta")
        self.assertEqual(payload["text"], " world")
        self.assertEqual(payload["timestamp"], 12.5)
        self.assertEqual(payload["window_seconds"], 1.95)

    def test_structured_updates_use_utterance_sequence_and_delta(self):
        self.processor._publish_transcription_result("hello", False)
        self.processor._publish_transcription_result("hello world", False)
        self.processor._publish_transcription_result("hello world", True)

        payloads = [
            json.loads(call.args[1]) for call in self.requestor.send_data.call_args_list
        ]
        self.assertEqual([p["mode"] for p in payloads], ["cumulative", "delta", "end"])
        self.assertEqual([p["seq"] for p in payloads], [0, 1, 2])
        self.assertEqual(len({p["utterance_id"] for p in payloads}), 1)
        self.assertEqual(payloads[0]["text"], "hello")
        self.assertEqual(payloads[1]["text"], " world")
        self.assertEqual(payloads[2]["text"], "hello world")

    def test_run_loop_emits_end_and_rotates_utterance(self):
        self.processor.audio_queue.put(({"id": "back_audio"}, _chunk(4000)))
        self.processor.audio_queue.put(({"id": "back_audio"}, _chunk(4000)))
        self.processor.audio_queue.put(({"id": "back_audio"}, _chunk(4000)))

        def stop_on_end(topic, payload):
            if isinstance(payload, str):
                decoded = json.loads(payload)
                if decoded.get("mode") == "end":
                    self.processor.stop_event.set()

        self.requestor.send_data.side_effect = stop_on_end
        self.processor._record_window_timing(AUDIO_DURATION)

        with patch.object(
            self.processor,
            "_AudioTranscriptionRealTimeProcessor__process_audio_stream",
            side_effect=[
                ("hello", False),
                ("hello world", False),
                ("hello world", True),
            ],
        ):
            self.processor.run()

        payloads = [
            json.loads(call.args[1]) for call in self.requestor.send_data.call_args_list
        ]
        self.assertEqual(payloads[0]["mode"], "clear")
        self.assertEqual(
            [p["mode"] for p in payloads[1:]], ["cumulative", "delta", "end"]
        )
        utterance_ids = {p["utterance_id"] for p in payloads[1:]}
        self.assertEqual(len(utterance_ids), 1)
        self.assertIn("timestamp", payloads[1])
        self.assertIn("window_seconds", payloads[1])
        self.assertEqual(self.processor.audio_queue.unfinished_tasks, 0)

    def test_max_utterance_length_and_duration_force_endpoint(self):
        self.assertTrue(
            self.processor._should_force_endpoint("x" * MAX_UTTERANCE_CHARS)
        )

        self.processor._start_new_utterance()
        self.processor._utterance_started_at = (
            time.monotonic() - MAX_UTTERANCE_SECONDS - 1
        )
        self.assertTrue(self.processor._should_force_endpoint("short"))

    def test_genai_long_utterance_returns_endpoint(self):
        self.client.transcribe.return_value = "x" * (MAX_UTTERANCE_CHARS + 1)
        self._feed(_chunk(4000))
        result = self._feed(_chunk(4000))

        self.assertIsNotNone(result)
        self.assertTrue(result[1])
        self.assertGreaterEqual(len(result[0]), MAX_UTTERANCE_CHARS)

    def test_transient_error_retries_without_logging_secret(self):
        self.client.transcribe.side_effect = [
            _RateLimitError("api_key=very-secret-token"),
            "recovered",
        ]

        with (
            patch.object(self.processor.stop_event, "wait", return_value=False),
            self.assertLogs(
                "myVision.data_processing.real_time.audio_transcription",
                level="WARNING",
            ) as logs,
        ):
            self._feed(_chunk(4000))
            result = self._feed(_chunk(4000))

        self.assertEqual(self.client.transcribe.call_count, 2)
        self.assertEqual(result, ("recovered", False))
        log_text = "\n".join(logs.output)
        self.assertIn("RateLimitError", log_text)
        self.assertIn("retryable=True", log_text)
        self.assertNotIn("very-secret-token", log_text)

    def test_non_retryable_error_does_not_retry(self):
        self.client.transcribe.side_effect = RuntimeError("bad request")

        with self.assertLogs(
            "myVision.data_processing.real_time.audio_transcription",
            level="WARNING",
        ):
            self._feed(_chunk(4000))
            self._feed(_chunk(4000))

        self.assertEqual(self.client.transcribe.call_count, 1)
        self.assertEqual(
            self.client.transcribe.call_count < GENAI_TRANSCRIBE_MAX_ATTEMPTS, True
        )

    def test_retry_exhaustion_keeps_pipeline_alive(self):
        self.client.transcribe.side_effect = _RateLimitError("rate limited")

        with (
            patch.object(self.processor.stop_event, "wait", return_value=False),
            self.assertLogs(
                "myVision.data_processing.real_time.audio_transcription",
                level="WARNING",
            ),
        ):
            self._feed(_chunk(4000))
            self.assertIsNone(self._feed(_chunk(4000)))

        self.assertEqual(
            self.client.transcribe.call_count,
            GENAI_TRANSCRIBE_MAX_ATTEMPTS,
        )
        self.assertEqual(len(self.processor._genai_window), 0)

    def test_legacy_plain_text_protocol_fallback(self):
        with patch.dict("os.environ", {"FRIGATE_LEGACY_LIVE_TRANSCRIPTION": "1"}):
            self.processor._emit_transcription("cumulative", "legacy text")

        self.requestor.send_data.assert_called_once_with(
            "back/audio/transcription", "legacy text"
        )


if __name__ == "__main__":
    unittest.main()
