import io
import unittest

import ezdxf
from PIL import Image

from dxf_render import build_config, render_regions_grouped


class GroupedStrokeConfigurationTest(unittest.TestCase):
    def test_sobreposicao_preserva_espessuras_distintas(self):
        doc = ezdxf.new()
        doc.modelspace().add_line((10, 50), (90, 50))
        region = (0, 0, 100, 100)
        thin = build_config(min_lineweight=0.2, lineweight_scaling=0)
        thick = build_config(min_lineweight=2, lineweight_scaling=0)
        images = render_regions_grouped(
            doc, [(region, 200, thin), (region, 200, thick)]
        )
        counts = []
        for data in images:
            self.assertIsNotNone(data)
            with Image.open(io.BytesIO(data)).convert("L") as image:
                counts.append(sum(image.histogram()[:128]))
        self.assertGreater(counts[0], 0)
        self.assertGreater(counts[1], 3 * counts[0])
