import unittest
from unittest.mock import patch

import ezdxf
from ezdxf.math import Vec2
from ezdxf.lldxf.tagwriter import TagCollector
from ezdxf.render.mleader import ConnectionSide

from table_pipeline.pipeline import PipelineResult, Table, render_tables
from table_pipeline.render_annotations import expand_zero_dogleg_mleaders


def annotation_doc(*, zero):
    doc = ezdxf.new("R2018")
    block = doc.blocks.new("ANNOTATION")
    builder = block.add_multileader_mtext("Standard")
    builder.set_content("TEXTO DE PROVA", char_height=1)
    builder.add_leader_line(ConnectionSide.left, [Vec2(0, 0), Vec2(5, 5)])
    builder.build(insert=Vec2(10, 5))
    annotation = builder.multileader
    if zero:
        for leader in annotation.context.leaders:
            leader.dogleg_length = 0
        annotation.dxf.has_dogleg = 0
        annotation.dxf.dogleg_length = 0
    reference = doc.modelspace().add_blockref("ANNOTATION", (100, 200),
        dxfattribs={"rotation": 90, "xscale": 2, "yscale": 2, "zscale": 2})
    return doc, block, annotation, reference


class ZeroDoglegRenderTest(unittest.TestCase):
    def test_texto_e_posicao_sobrevivem_a_transformacao_do_bloco(self):
        doc, block, annotation, reference = annotation_doc(zero=True)
        with self.assertRaises(ZeroDivisionError):
            list(reference.virtual_entities())
        before = next(e for e in annotation.virtual_entities() if e.dxftype() == "MTEXT")
        expected = reference.matrix44().transform(before.dxf.insert)
        self.assertEqual(expand_zero_dogleg_mleaders(doc), 1)
        after = next(e for e in reference.virtual_entities() if e.dxftype() == "MTEXT")
        self.assertEqual(after.plain_text(), "TEXTO DE PROVA")
        self.assertTrue(after.dxf.insert.isclose(expected))
        self.assertEqual(after.dxf.char_height, before.dxf.char_height*2)
        self.assertEqual(expand_zero_dogleg_mleaders(doc), 0)

    def test_anotacao_normal_e_documento_permanecem_identicos(self):
        doc, block, annotation, reference = annotation_doc(zero=False)
        def snapshot():
            return [(layout.name, [(e.dxf.handle, TagCollector.dxftags(e)) for e in layout])
                    for layout in doc.blocks]
        before = snapshot()
        handles = set(doc.entitydb)
        self.assertEqual(expand_zero_dogleg_mleaders(doc), 0)
        self.assertEqual(before, snapshot())
        self.assertEqual(handles, set(doc.entitydb))
        self.assertTrue(annotation.is_alive)

    def test_expansao_vazia_falha_sem_apagar_anotacao(self):
        doc, block, annotation, reference = annotation_doc(zero=True)
        with patch.object(type(annotation), "virtual_entities", return_value=iter([])):
            with self.assertRaisesRegex(ValueError, "não produziu primitivas"):
                expand_zero_dogleg_mleaders(doc)
        self.assertTrue(annotation.is_alive)
        self.assertIn(annotation, block)

    def test_render_real_inclui_anotacao_sem_divisao_por_zero(self):
        doc, block, annotation, reference = annotation_doc(zero=True)
        result = PipelineResult(qualidade="media", motivo="ensaio", text_height=1,
            cell=1, gap_cells=2, tables=[Table(bbox=(70, 195, 110, 250),
                score=10, keyword_count=2, text_count=1, text_height=1)])
        images = render_tables(doc, result)
        self.assertEqual(len(images), 1)
        self.assertTrue(images[0]["png"].startswith(b"\x89PNG"))
        self.assertTrue(any(e.dxftype() == "MTEXT" and e.plain_text() == "TEXTO DE PROVA"
                            for e in block))
