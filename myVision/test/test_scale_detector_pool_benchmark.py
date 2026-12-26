"""Tests for the detector pool throughput and latency benchmark."""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = REPO_ROOT / "scripts" / "benchmark_detector_pool.py"


def _load_script():
    spec = importlib.util.spec_from_file_location(
        "benchmark_detector_pool", SCRIPT_PATH
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


benchmark = _load_script()


class TestDetectorPoolBenchmark(unittest.TestCase):
    def _scenario(self):
        return benchmark.DetectorBenchmarkScenario(
            cameras=6,
            tasks_per_camera=8,
            batch_window_ms=0.5,
            simulated_batch_ms=0.2,
        )

    def test_collect_benchmark_records_throughput_and_latency(self) -> None:
        scenario = self._scenario()
        report = benchmark.collect_detector_benchmark(scenario)

        self.assertEqual(report["schema_version"], 1)
        self.assertEqual(report["scenario"], benchmark.asdict(scenario))
        self.assertEqual(report["tasks"], 48)
        self.assertEqual(report["completed"], 48)
        self.assertEqual(report["errors"], 0)
        self.assertGreater(report["throughput_tasks_per_s"], 0)
        self.assertGreater(report["elapsed_ms"], 0)
        self.assertGreater(report["batches"], 0)
        self.assertGreaterEqual(report["max_batch_size_observed"], 2)

        latency = report["latency_ms"]
        self.assertGreaterEqual(latency["p50"], 0)
        self.assertLessEqual(latency["p50"], latency["p95"])
        self.assertLessEqual(latency["p95"], latency["p99"])
        self.assertLessEqual(latency["p99"], latency["max"])
        self.assertGreater(latency["max"], 0)

        devices = report["devices"]
        self.assertEqual(
            [device["kind"] for device in devices],
            ["gpu", "npu", "cpu"],
        )
        per_device = report["per_device"]
        self.assertEqual(sorted(per_device), ["cpu-0", "gpu-0", "npu-0"])
        self.assertEqual(
            sum(device["tasks"] for device in per_device.values()),
            48,
        )
        for device in per_device.values():
            self.assertGreater(device["batches"], 0)
            self.assertGreater(device["tasks"], 0)
            self.assertGreater(device["max_batch_size"], 0)

    def test_cli_writes_json_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "nested" / "detector-pool.json"
            exit_code = benchmark.main(
                [
                    "--cameras",
                    "2",
                    "--tasks-per-camera",
                    "4",
                    "--batch-window-ms",
                    "0.1",
                    "--simulated-batch-ms",
                    "0",
                    "--output",
                    str(output),
                ]
            )

            self.assertEqual(exit_code, 0)
            report = json.loads(output.read_text())
            self.assertEqual(report["tasks"], 8)
            self.assertEqual(report["completed"], 8)
            self.assertIn("throughput_tasks_per_s", report)
            self.assertIn("latency_ms", report)

    def test_scenario_rejects_invalid_inputs(self) -> None:
        with self.assertRaises(ValueError):
            benchmark.DetectorBenchmarkScenario(cameras=0)
        with self.assertRaises(ValueError):
            benchmark.DetectorBenchmarkScenario(tasks_per_camera=0)
        with self.assertRaises(ValueError):
            benchmark.DetectorBenchmarkScenario(batch_window_ms=-1)
        with self.assertRaises(ValueError):
            benchmark.DetectorBenchmarkScenario(simulated_batch_ms=-1)
        with self.assertRaises(ValueError):
            benchmark.collect_detector_benchmark(devices=[])


if __name__ == "__main__":
    unittest.main()
