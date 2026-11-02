import io
from pathlib import Path
import tempfile
import unittest

import ezdxf
from PIL import Image

from dxf_render import build_config, render_overview_with_rects, render_regions_grouped


class RenderPixelCapTest(unittest.TestCase):
    def setUp(self):
        self.doc = ezdxf.new()
        self.doc.modelspace().add_line((10, 10), (990, 490))
        self.region = (0, 0, 1000, 500)

    def test_render_individual_respeita_teto_abaixo_de_vinte_dpi(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder)/"crop.png"
            self.assertTrue(render_overview_with_rects(self.doc, [], output,
                region=self.region, dpi=200, max_px=128))
            with Image.open(output) as image:
                self.assertLessEqual(max(image.size), 128)
                self.assertGreater(min(image.size), 0)

    def test_render_agrupado_respeita_teto_abaixo_de_vinte_dpi(self):
        images = render_regions_grouped(self.doc, [(self.region, 200, build_config())], max_px=128)
        self.assertIsNotNone(images[0])
        with Image.open(io.BytesIO(images[0])) as image:
            self.assertLessEqual(max(image.size), 128)
            self.assertGreater(min(image.size), 0)

    def test_resolucao_anterior_e_preservada_quando_piso_cabe_no_teto(self):
        from dxf_render import _bounded_render_dpi
        for width, height, requested, cap in [(100, 50, 200, 4000), (1000, 500, 200, 4000),
                                               (5000, 2000, 300, 6000)]:
            previous = max(min(requested, int(cap*72/max(width,height))),20)
            self.assertEqual(_bounded_render_dpi(width,height,requested,cap), previous)
