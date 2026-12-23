"""Tests for person state derived from review frames."""

import tempfile
import unittest
from unittest.mock import MagicMock, patch

import numpy as np

from myVision.const import UPSERT_REVIEW_SEGMENT
from myVision.review.maintainer import PendingReviewSegment, ReviewSegmentMaintainer
from myVision.review.types import SeverityEnum


def make_segment() -> PendingReviewSegment:
    return PendingReviewSegment(
        camera="front",
        frame_time=100.0,
        severity=SeverityEnum.detection,
        detections={},
        sub_labels={},
        zones=[],
        audio=set(),
    )


class TestReviewPersonState(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_dir.cleanup)
        self.clips_patcher = patch(
            "myVision.review.maintainer.CLIPS_DIR", self.tmp_dir.name
        )
        self.clips_patcher.start()
        self.addCleanup(self.clips_patcher.stop)

        self.crop_patcher = patch(
            "myVision.review.maintainer.calculate_16_9_crop",
            return_value=(0, 0, 96, 96),
        )
        self.crop_patcher.start()
        self.addCleanup(self.crop_patcher.stop)

        self.camera_config = MagicMock()
        self.camera_config.frame_shape = (96, 96)
        self.frame = np.zeros((144, 96), dtype=np.uint8)

    def update(self, segment: PendingReviewSegment, objects: list[dict]) -> None:
        segment.update_frame(self.camera_config, self.frame, objects)

    def test_counts_people_and_collects_unique_zones(self):
        segment = make_segment()

        self.update(
            segment,
            [
                {
                    "label": "person",
                    "box": [0, 0, 10, 10],
                    "current_zones": ["yard"],
                },
                {
                    "label": "person",
                    "box": [10, 10, 20, 20],
                    "current_zones": ["yard", "driveway"],
                },
                {
                    "label": "car",
                    "box": [20, 20, 30, 30],
                    "current_zones": ["street"],
                },
            ],
        )

        self.assertEqual(segment.person_count, 2)
        self.assertEqual(segment.person_zones, ["driveway", "yard"])

    def test_people_leaving_clears_state(self):
        segment = make_segment()
        self.update(
            segment,
            [
                {
                    "label": "person",
                    "box": [0, 0, 10, 10],
                    "current_zones": ["yard"],
                }
            ],
        )

        self.update(
            segment,
            [
                {
                    "label": "car",
                    "box": [0, 0, 10, 10],
                    "current_zones": ["street"],
                }
            ],
        )

        self.assertEqual(segment.person_count, 0)
        self.assertEqual(segment.person_zones, [])

    def test_empty_objects_clears_state(self):
        segment = make_segment()
        self.update(
            segment,
            [
                {
                    "label": "person",
                    "box": [0, 0, 10, 10],
                    "current_zones": ["yard"],
                }
            ],
        )

        self.update(segment, [])

        self.assertEqual(segment.person_count, 0)
        self.assertEqual(segment.person_zones, [])

    def test_get_data_includes_person_state(self):
        segment = make_segment()
        self.update(
            segment,
            [
                {
                    "label": "person",
                    "box": [0, 0, 10, 10],
                    "current_zones": ["yard"],
                },
                {
                    "label": "person",
                    "box": [10, 10, 20, 20],
                    "current_zones": ["porch"],
                },
            ],
        )

        data = segment.get_data(ended=False)["data"]

        self.assertEqual(data["person_count"], 2)
        self.assertEqual(data["person_zones"], ["porch", "yard"])

    def test_classification_update_without_frame_keeps_person_state(self):
        segment = make_segment()
        self.update(
            segment,
            [
                {
                    "label": "person",
                    "box": [0, 0, 10, 10],
                    "current_zones": ["yard"],
                }
            ],
        )

        maintainer = ReviewSegmentMaintainer.__new__(ReviewSegmentMaintainer)
        maintainer.requestor = MagicMock()
        maintainer.review_publisher = MagicMock()

        maintainer._publish_segment_update(
            segment,
            self.camera_config,
            None,
            [],
            segment.get_data(ended=False),
        )

        upsert_data = next(
            call.args[1]
            for call in maintainer.requestor.send_data.call_args_list
            if call.args[0] == UPSERT_REVIEW_SEGMENT
        )
        self.assertEqual(upsert_data["data"]["person_count"], 1)
        self.assertEqual(upsert_data["data"]["person_zones"], ["yard"])


if __name__ == "__main__":
    unittest.main()
