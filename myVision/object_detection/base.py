import logging
import queue
import threading
import time
from abc import ABC, abstractmethod
from collections import deque
from collections.abc import Mapping
from multiprocessing import Event, Queue, Value
from multiprocessing.synchronize import Event as MpEvent
from typing import Any

import numpy as np
import zmq

from myVision.comms.object_detector_signaler import (
    ObjectDetectorPublisher,
    ObjectDetectorSubscriber,
)
from myVision.config import FrigateConfig
from myVision.const import PROCESS_PRIORITY_HIGH
from myVision.detectors import create_detector
from myVision.detectors.adaptation.chain import report_unadapted_detector
from myVision.detectors.adaptation.runtime import install_process_runtime
from myVision.detectors.adaptation.status import clear_status, create_status_buffer
from myVision.detectors.detector_config import (
    BaseDetectorConfig,
    InputDTypeEnum,
    ModelConfig,
)
from myVision.util.builtin import EventsPerSecond, InferenceSpeed, load_labels
from myVision.util.image import SharedMemoryFrameManager, UntrackedSharedMemory
from myVision.util.process import FrigateProcess

from .latency import LatencyReporter, LatencyValues
from .ondemand import cleanup_ondemand_detection
from .util import ONDEMAND_CONNECTION_PREFIX, tensor_transform

logger = logging.getLogger(__name__)


class ObjectDetector(ABC):
    @abstractmethod
    def detect(self, tensor_input: np.ndarray, threshold: float = 0.4) -> list:
        pass


class BaseLocalDetector(ObjectDetector):
    def __init__(
        self,
        detector_config: BaseDetectorConfig | None = None,
        labels: str | Mapping[int, str] | None = None,
        stop_event: MpEvent | None = None,
    ) -> None:
        self.fps = EventsPerSecond()
        if labels is None:
            self.labels: dict[int, str] = {}
        elif isinstance(labels, Mapping):
            self.labels = {int(key): str(value) for key, value in labels.items()}
        else:
            self.labels = load_labels(labels)

        if detector_config and detector_config.model:
            self.input_transform = tensor_transform(detector_config.model.input_tensor)
            self.dtype = detector_config.model.input_dtype
        else:
            self.input_transform = None
            self.dtype = InputDTypeEnum.int

        self.detect_api = create_detector(detector_config)

        # If the detector supports stop_event, pass it
        if hasattr(self.detect_api, "set_stop_event") and stop_event:
            self.detect_api.set_stop_event(stop_event)

    def _transform_input(self, tensor_input: np.ndarray) -> np.ndarray:
        # If the detector supports input transform offloading, return the frame unmodified
        if getattr(self.detect_api, "input_transform_offload", False) is True:
            return tensor_input

        if self.input_transform:
            tensor_input = np.transpose(tensor_input, self.input_transform)

        if self.dtype == InputDTypeEnum.float:
            tensor_input = tensor_input.astype(np.float32)
            tensor_input /= 255
        elif self.dtype == InputDTypeEnum.float_denorm:
            tensor_input = tensor_input.astype(np.float32)

        return tensor_input

    def detect(self, tensor_input: np.ndarray, threshold: float = 0.4) -> list:
        detections = []

        raw_detections = self.detect_raw(tensor_input)  # type: ignore[attr-defined]

        for d in raw_detections:
            if int(d[0]) not in self.labels:
                logger.warning(f"Raw Detect returned invalid label: {d}")
                continue
            if d[1] < threshold:
                break
            detections.append(
                (self.labels[int(d[0])], float(d[1]), (d[2], d[3], d[4], d[5]))
            )
        self.fps.update()
        return detections


class LocalObjectDetector(BaseLocalDetector):
    def detect_raw(self, tensor_input: np.ndarray) -> np.ndarray:
        tensor_input = self._transform_input(tensor_input)
        return self.detect_api.detect_raw(tensor_input=tensor_input)  # type: ignore[no-any-return]


class AsyncLocalObjectDetector(BaseLocalDetector):
    def async_send_input(self, tensor_input: np.ndarray, connection_id: str) -> None:
        tensor_input = self._transform_input(tensor_input)
        self.detect_api.send_input(connection_id, tensor_input)

    def async_receive_output(self) -> Any:
        return self.detect_api.receive_output()


def map_input_frame(
    frame_manager: SharedMemoryFrameManager, camera: str, model: ModelConfig
) -> np.ndarray | None:
    """Map a camera's detection input segment as this model's input tensor.

    The segment is sized for the largest configured model, so it can be larger
    than this model's input.
    """
    buf = frame_manager.write(camera)
    shape = (1, model.height, model.width, 3)

    if buf is None or len(buf) < model.height * model.width * 3:
        return None

    return np.ndarray(shape, dtype=np.uint8, buffer=buf)


class DetectorRunner(FrigateProcess):
    def __init__(
        self,
        name: str,
        detection_queue: Queue,
        cameras: list[str],
        avg_speed: Any,
        start_time: Any,
        config: FrigateConfig,
        detector_config: BaseDetectorConfig,
        stop_event: MpEvent,
        local_stop_event: MpEvent,
        ready_event: MpEvent,
        status_buffer: Any | None = None,
    ) -> None:
        super().__init__(stop_event, PROCESS_PRIORITY_HIGH, name=name, daemon=True)
        self.detection_queue = detection_queue
        self.cameras = cameras
        self.avg_speed = InferenceSpeed(avg_speed)
        self.start_time = start_time
        self.config = config
        self.detector_config = detector_config
        self.local_stop_event = local_stop_event
        self.ready_event = ready_event
        self.status_buffer = status_buffer
        self.outputs: dict[str, Any] = {}
        # assigned by the parent before this process starts
        self.latency_values: LatencyValues | None = None

    def create_output_shm(self, name: str) -> None:
        out_shm = UntrackedSharedMemory(name=f"out-{name}", create=False)
        out_np: np.ndarray = np.ndarray((20, 6), dtype=np.float32, buffer=out_shm.buf)
        self.outputs[name] = {"shm": out_shm, "np": out_np}

    def run(self) -> None:
        self.pre_run_setup(self.config.logger)
        install_process_runtime(self.config, self.status_buffer)

        frame_manager = SharedMemoryFrameManager()
        object_detector = LocalObjectDetector(detector_config=self.detector_config)
        # a detector that loads its model itself still reports probe diagnostics
        report_unadapted_detector(self.detector_config)
        detector_publisher = ObjectDetectorPublisher()
        latency = (
            LatencyReporter(self.latency_values)
            if self.latency_values is not None
            else None
        )

        for name in self.cameras:
            self.create_output_shm(name)

        # the model is loaded and all output segments are attached, so the
        # lifecycle manager can safely resume the cameras using this scene
        self.ready_event.set()

        while not self.stop_event.is_set() and not self.local_stop_event.is_set():
            try:
                connection_id = self.detection_queue.get(timeout=1)
            except queue.Empty:
                continue
            input_frame = map_input_frame(
                frame_manager,
                connection_id,
                self.detector_config.model,  # type: ignore[arg-type]
            )

            if input_frame is None:
                logger.warning(f"Failed to get frame {connection_id} from SHM")
                cleanup_ondemand_detection(frame_manager, self.outputs, connection_id)
                continue

            # detect and send the output. start_time is monotonic so the watchdog
            # doesn't mistake a wall clock step for a stuck detector
            mono_start = time.monotonic()
            self.start_time.value = mono_start
            detections = object_detector.detect_raw(input_frame)
            duration = time.monotonic() - mono_start

            if connection_id not in self.outputs:
                try:
                    self.create_output_shm(connection_id)
                except FileNotFoundError:
                    if connection_id.startswith(ONDEMAND_CONNECTION_PREFIX):
                        logger.warning(
                            "On-demand output for %s was released before detection finished",
                            connection_id,
                        )
                        cleanup_ondemand_detection(
                            frame_manager, self.outputs, connection_id
                        )
                        continue
                    raise

            self.outputs[connection_id]["np"][:] = detections[:]
            detector_publisher.publish(connection_id)
            cleanup_ondemand_detection(frame_manager, self.outputs, connection_id)
            self.start_time.value = 0.0

            self.avg_speed.update(duration)

            if latency is not None:
                latency.record(duration)

        detector_publisher.stop()
        logger.info("Exited detection process...")


class AsyncDetectorRunner(FrigateProcess):
    def __init__(
        self,
        name: str,
        detection_queue: Queue,
        cameras: list[str],
        avg_speed: Any,
        start_time: Any,
        config: FrigateConfig,
        detector_config: BaseDetectorConfig,
        stop_event: MpEvent,
        local_stop_event: MpEvent,
        ready_event: MpEvent,
        status_buffer: Any | None = None,
    ) -> None:
        super().__init__(stop_event, PROCESS_PRIORITY_HIGH, name=name, daemon=True)
        self.detection_queue = detection_queue
        self.cameras = cameras
        self.avg_speed = InferenceSpeed(avg_speed)
        self.start_time = start_time
        self.config = config
        self.detector_config = detector_config
        self.local_stop_event = local_stop_event
        self.ready_event = ready_event
        self.status_buffer = status_buffer
        self.outputs: dict[str, Any] = {}
        # assigned by the parent before this process starts
        self.latency_values: LatencyValues | None = None
        self._frame_manager: SharedMemoryFrameManager | None = None
        self._publisher: ObjectDetectorPublisher | None = None
        self._detector: AsyncLocalObjectDetector | None = None
        self._latency: LatencyReporter | None = None
        self.send_times: deque[float] = deque()

    def create_output_shm(self, name: str) -> None:
        out_shm = UntrackedSharedMemory(name=f"out-{name}", create=False)
        out_np: np.ndarray = np.ndarray((20, 6), dtype=np.float32, buffer=out_shm.buf)
        self.outputs[name] = {"shm": out_shm, "np": out_np}

    def _detect_worker(self) -> None:
        logger.info("Starting Detect Worker Thread")
        while not self.stop_event.is_set() and not self.local_stop_event.is_set():
            try:
                connection_id = self.detection_queue.get(timeout=1)
            except queue.Empty:
                continue

            assert self._frame_manager is not None
            input_frame = map_input_frame(
                self._frame_manager,
                connection_id,
                self.detector_config.model,  # type: ignore[arg-type]
            )

            if input_frame is None:
                logger.warning(f"Failed to get frame {connection_id} from SHM")
                cleanup_ondemand_detection(
                    self._frame_manager, self.outputs, connection_id
                )
                continue

            # mark start time and send to accelerator
            self.send_times.append(time.perf_counter())
            assert self._detector is not None
            self._detector.async_send_input(input_frame, connection_id)

    def _result_worker(self) -> None:
        logger.info("Starting Result Worker Thread")
        while not self.stop_event.is_set() and not self.local_stop_event.is_set():
            assert self._detector is not None
            connection_id, detections = self._detector.async_receive_output()

            # Handle timeout case (queue.Empty) - just continue
            if connection_id is None:
                continue

            if not self.send_times:
                # guard; shouldn't happen if send/recv are balanced
                continue
            ts = self.send_times.popleft()
            duration = time.perf_counter() - ts

            if connection_id not in self.outputs:
                try:
                    self.create_output_shm(connection_id)
                except FileNotFoundError:
                    if connection_id.startswith(ONDEMAND_CONNECTION_PREFIX):
                        logger.warning(
                            "On-demand output for %s was released before detection finished",
                            connection_id,
                        )
                        assert self._frame_manager is not None
                        cleanup_ondemand_detection(
                            self._frame_manager, self.outputs, connection_id
                        )
                        continue
                    raise

            # write results and publish
            if detections is not None:
                self.outputs[connection_id]["np"][:] = detections[:]
            assert self._publisher is not None
            self._publisher.publish(connection_id)
            assert self._frame_manager is not None
            cleanup_ondemand_detection(self._frame_manager, self.outputs, connection_id)

            # update timers
            self.avg_speed.update(duration)
            self.start_time.value = 0.0

            if self._latency is not None:
                self._latency.record(duration)

    def run(self) -> None:
        self.pre_run_setup(self.config.logger)
        install_process_runtime(self.config, self.status_buffer)

        self._frame_manager = SharedMemoryFrameManager()
        self._publisher = ObjectDetectorPublisher()
        self._detector = AsyncLocalObjectDetector(
            detector_config=self.detector_config,
            stop_event=self.stop_event,
        )
        self._latency = (
            LatencyReporter(self.latency_values)
            if self.latency_values is not None
            else None
        )
        # a detector that loads its model itself still reports probe diagnostics
        report_unadapted_detector(self.detector_config)

        for name in self.cameras:
            self.create_output_shm(name)

        # the model is loaded and all output segments are attached, so the
        # lifecycle manager can safely resume the cameras using this scene
        self.ready_event.set()

        t_detect = threading.Thread(target=self._detect_worker, daemon=False)
        t_result = threading.Thread(target=self._result_worker, daemon=False)
        t_detect.start()
        t_result.start()

        try:
            while not self.stop_event.is_set() and not self.local_stop_event.is_set():
                time.sleep(0.5)

            logger.info(
                "Stop event detected, waiting for detector threads to finish..."
            )

            # Wait for threads to finish processing
            t_detect.join(timeout=5)
            t_result.join(timeout=5)

            # Shutdown the AsyncDetector
            self._detector.detect_api.shutdown()

            self._publisher.stop()
        except Exception as e:
            logger.error(f"Error during async detector shutdown: {e}")
        finally:
            logger.info("Exited Async detection process...")


class ObjectDetectProcess:
    def __init__(
        self,
        name: str,
        detection_queue: Queue,
        cameras: list[str],
        config: FrigateConfig,
        detector_config: BaseDetectorConfig,
        stop_event: MpEvent,
        start: bool = True,
    ):
        self.name = name
        self.cameras = cameras
        self.detection_queue = detection_queue
        # stays 0 until the first inference, so stats can tell an idle detector
        self.avg_inference_speed = Value("d", 0.0)
        self.detection_start = Value("d", 0.0)
        # the detector process writes its optimization status here and stats
        # only ever reads it
        self.optimization_status = create_status_buffer()
        # the detector process publishes inference percentiles here and stats
        # only ever reads them
        self.latency_values = LatencyValues()
        self.detect_process: FrigateProcess | None = None
        self.config = config
        self.detector_config = detector_config
        self.stop_event = stop_event
        # stops only this detector, leaving other scenes running
        self.local_stop_event: MpEvent = Event()
        # set by the runner once the model is loaded and output segments attached
        self.ready_event: MpEvent = Event()
        self.state = "running" if start else "stopped"
        if start:
            self.start_or_restart()

    @property
    def state(self) -> str:
        """The runtime state of this detector."""
        return self._state

    @state.setter
    def state(self, state: str) -> None:
        self._state = state

        if state != "running":
            # a model that is not running keeps no governance values
            self.clear_governance_stats()

    def clear_governance_stats(self) -> None:
        """Forget the governance values this detector publishes."""
        latency_values = getattr(self, "latency_values", None)

        if latency_values is not None:
            latency_values.clear()

    def _reset_stats(self) -> None:
        self.avg_inference_speed.value = 0.0
        self.detection_start.value = 0.0
        # a process that was killed mid-export must not leave a model looking
        # like it is still optimizing
        clear_status(self.optimization_status)
        # a model that is not running must not keep reporting the latency it
        # had before it stopped
        self.clear_governance_stats()

    def stop(self, deadline: float | None = None) -> None:
        """Stop this detector, optionally sharing a shutdown deadline.

        Args:
            deadline: A monotonic time shared by all detectors of a model so
                they are waited on in parallel rather than one after another.
        """
        self.local_stop_event.set()
        process = self.detect_process

        if process is None:
            self._reset_stats()
            return

        if process.exitcode is None:
            if deadline is None:
                deadline = time.monotonic() + 5

            logging.info("Waiting for detection process to exit gracefully...")
            process.join(timeout=max(0.0, deadline - time.monotonic()))

            if process.exitcode is None:
                logging.info("Detection process didn't exit. Force killing...")
                process.kill()
                process.join()

        self._reset_stats()
        logging.info("Detection process has exited...")

    def start_or_restart(self) -> None:
        if (self.detect_process is not None) and self.detect_process.is_alive():
            logging.info("Waiting for detection process to exit gracefully...")
            self.detect_process.join(timeout=30)
            if self.detect_process.exitcode is None:
                # detection_start is set only after detection_queue.get()
                # returns. If it was reset during the grace period, the process
                # recovered and may be waiting on the shared queue again.
                if self.detection_start.value == 0.0:
                    logging.info("Detection process recovered before restart")
                    return

                logging.info("Detection process didn't exit. Force killing...")
                self.detect_process.kill()
                self.detect_process.join()
            logging.info("Detection process has exited...")

        self._spawn()

    def _spawn(self) -> None:
        """Create and start a fresh detector process for this device."""
        self.local_stop_event.clear()
        self.ready_event.clear()
        self._reset_stats()

        # Async path for MemryX and Axelera (send/receive contract)
        if self.detector_config.type in ("memryx", "axelera"):
            self.detect_process = AsyncDetectorRunner(
                f"myVision.detector:{self.name}",
                self.detection_queue,
                self.cameras,
                self.avg_inference_speed,
                self.detection_start,
                self.config,
                self.detector_config,
                self.stop_event,
                self.local_stop_event,
                self.ready_event,
                status_buffer=self.optimization_status,
            )
        else:
            self.detect_process = DetectorRunner(
                f"myVision.detector:{self.name}",
                self.detection_queue,
                self.cameras,
                self.avg_inference_speed,
                self.detection_start,
                self.config,
                self.detector_config,
                self.stop_event,
                self.local_stop_event,
                self.ready_event,
                status_buffer=self.optimization_status,
            )
        # assigned before the process starts so the runner inherits the shared
        # percentile values
        self.detect_process.latency_values = getattr(self, "latency_values", None)
        self.detect_process.start()


class RemoteObjectDetector:
    def __init__(
        self,
        name: str,
        labels: dict[int, str],
        detection_queue: Queue,
        model_config: ModelConfig,
        stop_event: MpEvent,
    ):
        self.labels = labels
        self.name = name
        self.fps = EventsPerSecond()
        # class ids already warned about, so an incomplete labelmap logs once
        # per id instead of once per frame
        self.unnamed_class_ids: set[int] = set()
        self.detection_queue = detection_queue
        self.stop_event = stop_event
        self.shm = UntrackedSharedMemory(name=self.name, create=False)
        self.np_shm: np.ndarray = np.ndarray(
            (1, model_config.height, model_config.width, 3),
            dtype=np.uint8,
            buffer=self.shm.buf,
        )
        self.out_shm = UntrackedSharedMemory(name=f"out-{self.name}", create=False)
        self.out_np_shm: np.ndarray = np.ndarray(
            (20, 6), dtype=np.float32, buffer=self.out_shm.buf
        )
        self.detector_subscriber = ObjectDetectorSubscriber(name)

    def detect(self, tensor_input: np.ndarray, threshold: float = 0.4) -> list:
        detections: list = []

        if self.stop_event.is_set():
            return detections

        # Drain any stale detection results from the ZMQ buffer before making a new request
        # This prevents reading detection results from a previous request
        # NOTE: This should never happen, but can in some rare cases
        while True:
            try:
                self.detector_subscriber.socket.recv_string(flags=zmq.NOBLOCK)
            except zmq.Again:
                break

        # copy input to shared memory
        self.np_shm[:] = tensor_input[:]
        self.detection_queue.put(self.name)
        result = self.detector_subscriber.check_for_update()

        # if it timed out
        if result is None:
            return detections

        for d in self.out_np_shm:
            if d[1] < threshold:
                break

            class_id = int(d[0])
            label = self.labels.get(class_id)

            if label is None:
                if class_id not in self.unnamed_class_ids:
                    self.unnamed_class_ids.add(class_id)
                    logger.warning(
                        "Detector returned class id %d for %s, which the labelmap does not name. Check that labelmap_path matches the model",
                        class_id,
                        self.name,
                    )
                continue

            detections.append((label, float(d[1]), (d[2], d[3], d[4], d[5])))
        self.fps.update()
        return detections

    def cleanup(self) -> None:
        self.detector_subscriber.stop()
        self.shm.unlink()
        self.out_shm.unlink()
