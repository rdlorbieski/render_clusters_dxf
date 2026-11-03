import ezdxf
import unittest
from unittest.mock import patch

from table_pipeline.exceptions import LowQualityDXFError
from table_pipeline.parsed_dwg import parse_dwg


def _small_dwg(*, with_frame: bool, texts_in_frame: int):
    doc = ezdxf.new()
    model = doc.modelspace()
    if with_frame:
        frame = doc.blocks.new("FORMATO A1")
        frame.add_lwpolyline(
            [(0, 0), (200, 0), (200, 150), (0, 150)], close=True
        )
        model.add_blockref("FORMATO A1", (0, 0))
    for index in range(30):
        x = 10 if index < texts_in_frame else 240
        model.add_text(
            f"DETALHE {index}",
            height=1.5,
            dxfattribs={"insert": (x, 10 + 4 * index)},
        )
    return doc


class SmallDWGQualityTest(unittest.TestCase):
    def test_dimensao_pequena_exige_flag_e_textos_vinculados(self):
        doc = _small_dwg(with_frame=True, texts_in_frame=30)
        with patch.dict("os.environ", {"VISAO_FOLHA_DIMENSAO_PEQUENA": "0"}):
            with self.assertRaises(LowQualityDXFError):
                parse_dwg(doc)

        with patch.dict("os.environ", {"VISAO_FOLHA_DIMENSAO_PEQUENA": "1"}):
            parsed = parse_dwg(doc)
        self.assertEqual(parsed.qualidade, "media")
        self.assertEqual(len(parsed.sheets), 1)
        self.assertEqual(sum(bool(text.sheet_id) for text in parsed.text_boxes), 30)

    def test_sem_moldura_continua_bloqueado(self):
        self._assert_blocked(with_frame=False, texts_in_frame=0)

    def test_poucos_textos_na_moldura_continua_bloqueado(self):
        self._assert_blocked(with_frame=True, texts_in_frame=19)

    def _assert_blocked(self, *, with_frame, texts_in_frame):
        doc = _small_dwg(with_frame=with_frame, texts_in_frame=texts_in_frame)
        with patch.dict("os.environ", {"VISAO_FOLHA_DIMENSAO_PEQUENA": "1"}):
            with self.assertRaises(LowQualityDXFError):
                parse_dwg(doc)


class SmallDWGCropTrialTest(unittest.TestCase):
    def test_ensaio_sem_moldura_preserva_falta_de_cobertura(self):
        doc = _small_dwg(with_frame=False, texts_in_frame=30)
        with patch.dict("os.environ", {"VISAO_DIMENSAO_PEQUENA_POR_RECORTES": "1"}):
            parsed = parse_dwg(doc)
        self.assertEqual(parsed.qualidade, "media")
        self.assertEqual(parsed.sheets, [])
        self.assertTrue(all(text.sheet_id is None for text in parsed.text_boxes))
        self.assertIn("não comprova cobertura", parsed.motivo)

    def test_ensaio_nao_libera_arquivo_com_poucos_textos(self):
        doc = ezdxf.new()
        for index in range(19):
            doc.modelspace().add_text("DETALHE", height=1, dxfattribs={"insert": (index, index)})
        with patch.dict("os.environ", {"VISAO_DIMENSAO_PEQUENA_POR_RECORTES": "1"}):
            with self.assertRaises(LowQualityDXFError):
                parse_dwg(doc)

    def test_ensaio_nao_libera_proporcao_extrema(self):
        doc = ezdxf.new()
        for index in range(30):
            doc.modelspace().add_text("DETALHE", height=1, dxfattribs={"insert": (index*100, 0)})
        with patch.dict("os.environ", {"VISAO_DIMENSAO_PEQUENA_POR_RECORTES": "1"}):
            with self.assertRaises(LowQualityDXFError):
                parse_dwg(doc)

    def test_ensaio_sem_termo_pscip_nao_inventa_recorte(self):
        from table_pipeline.pipeline import run_pipeline
        doc = ezdxf.new()
        for index in range(30):
            doc.modelspace().add_text("xyz", height=1, dxfattribs={"insert": (index%5*10, index//5*10)})
        with patch.dict("os.environ", {"VISAO_DIMENSAO_PEQUENA_POR_RECORTES": "1"}):
            result = run_pipeline(doc)
        self.assertEqual(result.tables, [])
