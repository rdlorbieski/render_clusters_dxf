"""A janela fixa preserva pixels, clipping e as figuras que usam autoscale."""
import io
import unittest
from unittest.mock import patch

import ezdxf
from matplotlib.axes import Axes
from matplotlib.figure import Figure
from PIL import Image

from dxf_render import build_config, render_regions_grouped


def drawing():
    doc = ezdxf.new('R2018')
    msp = doc.modelspace()
    msp.add_line((-60, 10), (160, 10))
    msp.add_circle((35, 40), 12)
    msp.add_spline([(0, 0), (18, 45), (60, 20), (95, 70)])
    msp.add_text('ABC 028', height=5, dxfattribs={'insert': (10, 20)})
    msp.add_mtext('IT-03\\PPROVA 123', dxfattribs={
        'insert': (20, 55), 'char_height': 4, 'width': 45})
    block = doc.blocks.new('DETAIL')
    block.add_arc((0, 0), 8, 10, 280)
    block.add_text('DETALHE', height=3, dxfattribs={'insert': (0, 3)})
    msp.add_blockref('DETAIL', (70, 40), dxfattribs={
        'rotation': 27, 'xscale': 1.7, 'yscale': 0.8})
    msp.add_line((1000, 1000), (1100, 1100))
    return doc


class FixedViewportRenderTest(unittest.TestCase):
    def test_preserves_pixels_for_text_curves_blocks_and_different_crops(self):
        doc = drawing()
        thin = build_config(min_lineweight=0.1, lineweight_scaling=0.5)
        normal = build_config(min_lineweight=0.2)
        requests = [((-5, -10, 80, 65), 200, normal),
                    ((45, -5, 130, 80), 400, thin),
                    ((15, 15, 35, 35), 600, thin),
                    ((-100, -100, -90, -90), 200, normal)]
        with patch('dxf_render._FixedViewportAxes', Axes):
            previous = render_regions_grouped(doc, requests, max_px=512)
        actual = render_regions_grouped(doc, requests, max_px=512)
        self.assertEqual(actual, previous)
        self.assertIsNone(actual[-1])
        for png in actual[:-1]:
            with Image.open(io.BytesIO(png)) as image:
                self.assertLessEqual(max(image.size), 512)
                self.assertGreater(min(image.size), 0)

    def test_grouped_render_does_not_update_automatic_limits(self):
        with patch.object(Axes, '_update_patch_limits', side_effect=AssertionError('limites de patch')):
            with patch.object(Axes, '_update_line_limits', side_effect=AssertionError('limites de linha')):
                images = render_regions_grouped(drawing(), [((0, 0, 90, 80), 200, build_config())], max_px=256)
        self.assertIsNotNone(images[0])

    def test_regular_figure_keeps_autoscale(self):
        fig = Figure()
        ax = fig.add_subplot(1, 1, 1)
        ax.plot([100, 200], [300, 400])
        self.assertLess(ax.get_xlim()[0], 100)
        self.assertGreater(ax.get_xlim()[1], 200)
        self.assertLess(ax.get_ylim()[0], 300)
        self.assertGreater(ax.get_ylim()[1], 400)
