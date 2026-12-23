from unittest import TestCase, main

from myVision.util.object import box_overlaps, reduce_boxes


class TestBoxOverlaps(TestCase):
    def test_overlap(self):
        assert box_overlaps((100, 100, 200, 200), (50, 50, 150, 150))

    def test_overlap_2(self):
        assert box_overlaps((50, 50, 150, 150), (100, 100, 200, 200))

    def test_no_overlap(self):
        assert not box_overlaps((100, 100, 200, 200), (250, 250, 350, 350))


class TestReduceBoxes(TestCase):
    def test_cluster(self):
        clusters = reduce_boxes(
            [(144, 290, 221, 459), (225, 178, 426, 341), (343, 105, 584, 250)]
        )
        assert len(clusters) == 2

    def test_cluster_union_preserves_order_and_input_types(self):
        clusters = reduce_boxes(
            [
                (10, 10, 20, 20),
                (12, 12, 22, 22),
                (30, 30, 40, 40),
            ]
        )

        self.assertEqual(clusters, [(10, 10, 22, 22), (30, 30, 40, 40)])
        for cluster in clusters:
            for value in cluster:
                self.assertIsInstance(value, int)

    def test_touching_boxes_use_inclusive_pixel_area(self):
        clusters = reduce_boxes([(0, 0, 9, 9), (9, 0, 18, 9)])

        self.assertEqual(clusters, [(0, 0, 18, 9)])

    def test_empty_boxes_return_empty_list(self):
        self.assertEqual(reduce_boxes([]), [])


if __name__ == "__main__":
    main(verbosity=2)
