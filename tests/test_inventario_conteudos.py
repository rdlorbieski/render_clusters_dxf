"""Controles de origem e limites do inventário de cálculos."""

import unittest

import ezdxf

from table_pipeline.geometry import TextBox, collect_text_boxes
from table_pipeline.inventario_areas import build_inventory, normalize_cad_text
from table_pipeline.inventario_conteudos import (
    calculation_candidates, link_calculation_views, recalque_candidates,
)
from table_pipeline.parsed_dwg import ParsedDWG


class CalculationInventoryTest(unittest.TestCase):
    def test_hr_em_chamada_composta_preserva_incerteza_e_origem(self):
        texts = ["HR DE COLUNA", "DISTÂNCIA DE HR ATÉ PASSEIO 50CM VER DETALHE FOLHA 02",
                 "VER H.R. NA PLANTA", "SHR", "HR1", "HID Ø63mm"]
        boxes = [TextBox(0, i, 20, i + 1, text, source_handle=str(i),
                         source_path=[str(i)], space="Model")
                 for i, text in enumerate(texts)]
        candidates, truncated = recalque_candidates(boxes, normalize_cad_text)
        self.assertEqual([c["source_handle"] for c in candidates], ["0", "1", "2"])
        self.assertFalse(truncated)
        for candidate in candidates:
            self.assertEqual(candidate["source_role"], "UNKNOWN")
            self.assertEqual(candidate["implantation_state"], "UNKNOWN")
            self.assertEqual(candidate["coverage"], "UNKNOWN")
            self.assertEqual(candidate["source_path"], [candidate["source_handle"]])

    def test_recalque_so_classifica_rotulo_explicito_e_nunca_implantacao(self):
        texts = ["DETALHE DO REGISTRO DE RECALQUE", "LEGENDA HR RECALQUE",
                 "ISOMETRICO DO RECALQUE", "HR", "H.R.",
                 "HIDRANTE DE RECALQUE", "NOTA: VER DETALHE DO RECALQUE",
                 "EXTINTOR", "HIDRANTE DE PAREDE"]
        boxes = [TextBox(0, i, 20, i + 1, text, source_handle=str(i),
                         sheet_id="F1", space="Layout1") for i, text in enumerate(texts)]
        candidates, truncated = recalque_candidates(boxes, normalize_cad_text)
        self.assertEqual(len(candidates), 7)
        self.assertEqual([c["source_role"] for c in candidates], [
            "EXPLICIT_DETAIL_LABEL", "EXPLICIT_LEGEND_LABEL", "EXPLICIT_ISOMETRIC_LABEL",
            "SHORT_LABEL", "SHORT_LABEL", "UNKNOWN", "UNKNOWN",
        ])
        self.assertTrue(all(c["implantation_state"] == "UNKNOWN" for c in candidates))
        self.assertTrue(all(c["space"] == "Layout1" for c in candidates))
        self.assertFalse(truncated)
        limited, truncated = recalque_candidates(boxes, normalize_cad_text, max_candidates=1)
        self.assertEqual(len(limited), 1)
        self.assertTrue(truncated)
        with self.assertRaises(ValueError):
            recalque_candidates(boxes, normalize_cad_text, max_excerpt_chars=0)
    @staticmethod
    def view(view_id="TERREO", sheet="F2", space="Model"):
        return {"view_id": view_id, "kind": "PLAN", "title": "PLANTA TERREO",
                "sheet_id": sheet, "space": space}

    def test_nivel_em_outra_folha_e_candidato_nao_prova_de_falha(self):
        box = TextBox(0, 0, 20, 2,
                      "CALCULO DE SAIDAS GALPAO 1 TERREO OCUPACAO C-2",
                      sheet_id="F1")
        candidates, _ = calculation_candidates([box], normalize_cad_text)
        link_calculation_views(candidates, [self.view()])
        candidate = candidates[0]
        self.assertEqual(candidate["mentioned_levels"], ["TERREO"])
        self.assertEqual(candidate["reference_sheet_relation"], "CANDIDATE_OTHER_SHEET")
        self.assertEqual(candidate["view_relation"], "UNKNOWN")
        self.assertIsNone(candidate["view_id"])
        self.assertEqual(candidate["coverage"], "UNKNOWN")

    def test_sem_folha_multiplos_niveis_e_mesma_folha_nao_inferem_conflito(self):
        for text, sheet, views in [
            ("CALCULO DE SAIDAS TERREO", None, [self.view()]),
            ("CALCULO DE SAIDAS TERREO", "F1", [self.view(sheet="F1")]),
            ("CALCULO DE SAIDAS TERREO E SUBSOLO", "F1", [self.view()]),
            ("CALCULO DE SAIDAS TERREO", "F1", [self.view(space="Layout1")]),
        ]:
            with self.subTest(text=text, sheet=sheet, views=views):
                candidates, _ = calculation_candidates(
                    [TextBox(0, 0, 20, 2, text, sheet_id=sheet)], normalize_cad_text,
                )
                link_calculation_views(candidates, views)
                self.assertEqual(candidates[0]["reference_sheet_relation"], "UNKNOWN")

    def test_limite_e_mencao_no_corpo_nao_geram_associacao(self):
        boxes = [TextBox(0, 0, 20, 2, "CALCULO DE SAIDAS TERREO", sheet_id="F1"),
                 TextBox(0, 0, 20, 2, "CALCULO DE SAIDAS POPULACAO DO TERREO 10", sheet_id="F1")]
        candidates, _ = calculation_candidates(boxes, normalize_cad_text)
        link_calculation_views(candidates, [self.view("A"), self.view("B")], max_view_links=1)
        self.assertTrue(candidates[0]["view_links_truncated"])
        self.assertEqual(candidates[0]["reference_sheet_relation"], "UNKNOWN")
        self.assertEqual(candidates[1]["mentioned_levels"], [])
        with self.assertRaises(ValueError):
            link_calculation_views(candidates, [], max_view_links=0)

    def test_distingue_calculo_de_mencao_em_carimbo_ou_nota(self):
        texts = [
            "CÁLCULO DE SAÍDAS DE EMERGÊNCIA\\PGALPÃO 1 - TÉRREO",
            "MEMÓRIA DE CÁLCULO DE POPULAÇÃO",
            "PLANTA BAIXA SUBSOLO, CALCULO DE SAIDAS DE EMERGENCIAS",
            "NOTA: CONFERIR O CALCULO DE SAIDAS DE EMERGENCIA",
            "LEGENDA DE SINALIZACAO",
            "CALCULO DE SAIDA DE FUMACA",
        ]
        boxes = [TextBox(0, i * 10, 20, i * 10 + 2, text,
                         source_handle=str(i), sheet_id="F1")
                 for i, text in enumerate(texts)]
        candidates, truncated = calculation_candidates(boxes, normalize_cad_text)
        self.assertEqual([c["source_handle"] for c in candidates], ["0", "1"])
        self.assertFalse(truncated)
        self.assertTrue(all(c["view_relation"] == "UNKNOWN" for c in candidates))
        self.assertTrue(all(c["view_id"] is None for c in candidates))

    def test_variantes_observadas_na_coorte(self):
        titles = ["DIMENSIONAMENTO DAS SAIDAS", "CALCULO SAIDAS F-6",
                  "MEMORIA DE DIMENSIONAMENTO DE SAIDA UNIDADES RESIDENCIAIS",
                  "QUADRO DE DIMENSIONAMENTO DA POPULACAO",
                  "CALCULO DE LOTACAO"]
        boxes = [TextBox(0, 0, 20, 2, text) for text in titles]
        candidates, truncated = calculation_candidates(boxes, normalize_cad_text)
        self.assertEqual(len(candidates), len(titles))
        self.assertFalse(truncated)

    def test_limites_distinguem_texto_cortado_de_lista_cortada(self):
        boxes = [TextBox(0, i, 20, i + 1,
                         "CALCULO DE SAIDAS DE EMERGENCIA " + "X" * 100)
                 for i in range(2)]
        candidates, truncated = calculation_candidates(
            boxes, normalize_cad_text, max_candidates=1, max_excerpt_chars=40,
        )
        self.assertEqual(len(candidates), 1)
        self.assertEqual(len(candidates[0]["text_excerpt"]), 40)
        self.assertTrue(candidates[0]["text_truncated"])
        self.assertTrue(truncated)
        for kwargs in ({"max_candidates": 0}, {"max_excerpt_chars": 0}):
            with self.assertRaises(ValueError):
                calculation_candidates(boxes, normalize_cad_text, **kwargs)

    def test_bloco_repetido_e_layout_preservam_instancias_e_espacos(self):
        doc = ezdxf.new()
        block = doc.blocks.new("CALCULO")
        text = block.add_text("CALCULO DE SAIDAS DE EMERGENCIA")
        first = doc.modelspace().add_blockref("CALCULO", (10, 20))
        second = doc.modelspace().add_blockref("CALCULO", (1000, 20))
        layout = doc.layouts.new("Folha 2")
        paper_text = layout.add_text("MEMORIA DE CALCULO DE POPULACAO")
        parsed = ParsedDWG(qualidade="alta", motivo="", text_height=1,
                           cell=1, gap_cells=1,
                           text_boxes=collect_text_boxes(doc.modelspace()))

        inventory = build_inventory(doc, parsed)
        candidates = inventory["content_candidates"]
        self.assertEqual(len(candidates), 3)
        self.assertEqual(len({c["content_id"] for c in candidates}), 3)
        model = [c for c in candidates if c["space"] == "Model"]
        self.assertEqual([c["source_path"] for c in model],
                         [[first.dxf.handle, text.dxf.handle],
                          [second.dxf.handle, text.dxf.handle]])
        paper = next(c for c in candidates if c["space"] == "Folha 2")
        self.assertEqual(paper["source_handle"], paper_text.dxf.handle)
        self.assertEqual(paper["sheet_id"], "LAYOUT:Folha 2")
        self.assertFalse(inventory["content_candidates_truncated"])


if __name__ == "__main__":
    unittest.main()
