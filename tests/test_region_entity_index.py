from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import ezdxf
from ezdxf import bbox

from dxf_render import (RegionEntityIndex, build_config, filter_entities_by_bbox,
                        render_overview_with_rects, render_regions_grouped)
from table_pipeline.pipeline import _regiao_capada


def drawing():
    doc = ezdxf.new()
    msp = doc.modelspace()
    for index in range(40):
        msp.add_line((index, -10), (index, 30))
    msp.add_text('PROVA', height=2, dxfattribs={'insert': (5, 5)})
    block = doc.blocks.new('DETAIL')
    block.add_circle((0, 0), 4)
    msp.add_blockref('DETAIL', (20, 20), dxfattribs={'rotation': 30, 'xscale': 2})
    msp.add_spline([(0, 0), (10, 20), (30, 5)])
    return doc


class RegionEntityIndexTest(unittest.TestCase):
    def test_queries_preserve_entities_order_and_boundaries(self):
        doc = drawing()
        doc.modelspace().add_xline((0, 0), (1, 1))
        index = RegionEntityIndex(doc.modelspace())
        for region in [(-1, -1, 5, 5), (0, -10, 0, 30), (12, 12, 28, 28),
                       (-100, -100, -90, -90), (-1000, -1000, 1000, 1000)]:
            with self.subTest(region=region):
                expected = filter_entities_by_bbox(doc.modelspace(), region)
                self.assertEqual(index.select(region), expected)
                self.assertEqual(index.count(region), len(expected))

    def test_unknown_bbox_and_bbox_failure_remain_included(self):
        doc = drawing()
        entity = doc.modelspace().add_circle((100, 100), 3)
        original = bbox.extents

        def extents(entities, **kwargs):
            if entities[0] is entity:
                raise ValueError('bbox indisponível no ensaio')
            return original(entities, **kwargs)

        with patch('ezdxf.bbox.extents', side_effect=extents):
            region = (-100, -100, -90, -90)
            expected = filter_entities_by_bbox(doc.modelspace(), region)
            actual = RegionEntityIndex(doc.modelspace()).select(region)
        self.assertIn(entity, actual)
        self.assertEqual(actual, expected)

    def test_capped_regions_are_identical(self):
        doc = drawing()
        index = RegionEntityIndex(doc.modelspace())
        for maximum in [1, 10, 30, 1000]:
            args = (doc, (10, 5, 15, 10), 40, maximum, bbox.Cache())
            self.assertEqual(_regiao_capada(*args),
                             _regiao_capada(*args, region_index=index))

    def test_real_pngs_are_identical_in_both_render_paths(self):
        doc = drawing()
        index = RegionEntityIndex(doc.modelspace())
        regions = [(0, 0, 25, 25), (15, 15, 45, 35), (200, 200, 210, 210)]
        requests = [(region, 200, build_config()) for region in regions]
        old = render_regions_grouped(doc, requests, max_px=256)
        new = render_regions_grouped(doc, requests, max_px=256, region_index=index)
        self.assertEqual(new, old)
        with tempfile.TemporaryDirectory() as folder:
            for number, region in enumerate(regions):
                paths = [Path(folder)/f'{number}_{version}.png' for version in ['old', 'new']]
                results = [render_overview_with_rects(doc, [], paths[0], region=region, max_px=256),
                           render_overview_with_rects(doc, [], paths[1], region=region,
                                                      max_px=256, region_index=index)]
                self.assertEqual(results[0], results[1])
                if results[0]:
                    self.assertEqual(paths[0].read_bytes(), paths[1].read_bytes())

    def test_queries_do_not_recalculate_bboxes(self):
        doc = drawing()
        index = RegionEntityIndex(doc.modelspace())
        with patch('ezdxf.bbox.extents', side_effect=AssertionError('bbox recalculada')):
            self.assertGreater(index.count((0, 0, 25, 25)), 0)
            self.assertTrue(index.select((0, 0, 25, 25)))

    def test_empty_model_is_supported(self):
        index = RegionEntityIndex(ezdxf.new().modelspace())
        self.assertEqual(index.select((0, 0, 1, 1)), [])
        self.assertEqual(index.count((0, 0, 1, 1)), 0)
