"""Casos de texto CAD observados nos desenhos do gold IT-03."""

import asyncio
import unittest
from unittest.mock import patch

import ezdxf
from fastapi import HTTPException

from table_pipeline.folhas import model_frames, sheet_for_point
from table_pipeline.fontes_inventario import (
    direct_layout_text, expanded_layout_text, expanded_model_text, inventory_sources,
)
from table_pipeline.geometry import TextBox, collect_text_boxes
from table_pipeline.inventario_areas import build_inventory, inventory_area_candidates
from table_pipeline.inventario_areas import normalize_cad_text
from table_pipeline.inventario_vistas import view_candidates
from table_pipeline.parsed_dwg import ParsedDWG
from table_pipeline.router import inventory_areas_endpoint


class InventoryAreaCandidatesTest(unittest.TestCase):
    def test_texto_de_bloco_tem_posicao_e_instancia_distintas(self):
        doc = ezdxf.new()
        block = doc.blocks.new("QUADRO-AREAS")
        text = block.add_text("QUADRO DE ÁREAS", dxfattribs={"height": 2})
        text.dxf.insert = (5, 10)
        first = doc.modelspace().add_blockref(block.name, (100, 200))
        second = doc.modelspace().add_blockref(block.name, (1000, 200))

        boxes, scan = expanded_model_text(doc, set())

        self.assertEqual(len(boxes), 2)
        self.assertEqual([round(box.x_min) for box in boxes], [105, 1005])
        self.assertEqual(boxes[0].source_path, [first.dxf.handle, text.dxf.handle])
        self.assertEqual(boxes[1].source_path, [second.dxf.handle, text.dxf.handle])
        self.assertFalse(scan["truncated"])

    def test_falha_geometrica_do_bloco_recupera_texto(self):
        doc = ezdxf.new()
        block = doc.blocks.new("BLOCO-COM-GEOMETRIA")
        title = block.add_text("PLANTA COBERTURA", dxfattribs={"height": 2})
        title.dxf.insert = (3, 4)
        block.add_line((0, 0), (10, 0))
        insert = doc.modelspace().add_blockref(block.name, (100, 200))

        with patch.object(type(insert), "virtual_entities",
                          side_effect=ZeroDivisionError("geometria invalida")):
            boxes, scan = expanded_model_text(doc, set())

        self.assertEqual(len(boxes), 1)
        self.assertEqual(boxes[0].source_path,
                         [insert.dxf.handle, title.dxf.handle])
        self.assertEqual((round(boxes[0].x_min), round(boxes[0].y_min)), (103, 204))
        self.assertEqual(scan["skipped"], {"BLOCK_GEOMETRY_FALLBACK": 1})
        self.assertEqual(scan["recovered_inserts"], [[insert.dxf.handle]])
        self.assertFalse(scan["failed_text_sources"])

    def test_layout_e_model_tem_fontes_e_coordenadas_separadas(self):
        doc = ezdxf.new()
        doc.modelspace().add_text("PLANTA TÉRREO", dxfattribs={"height": 2})
        paper = doc.layouts.new("Folha 01")
        title = paper.add_text("PLANTA COBERTURA", dxfattribs={"height": 2})
        title.dxf.insert = (30, 40)

        boxes = direct_layout_text(doc, set())
        sources = inventory_sources(doc, set(), {"block_text_count": 0})

        self.assertEqual(len(boxes), 1)
        self.assertEqual(boxes[0].space, "Folha 01")
        self.assertEqual(boxes[0].sheet_id, "LAYOUT:Folha 01")
        layout_source = next(source for source in sources["spaces"]
                             if source["name"] == "Folha 01")
        self.assertEqual(layout_source["entity_types"]["TEXT"], 1)

    def test_bloco_no_layout_mantem_origem_e_espaco_do_papel(self):
        doc = ezdxf.new()
        block = doc.blocks.new("TITULO-PAPEL")
        title = block.add_text("PLANTA TÉRREO", dxfattribs={"height": 2})
        title.dxf.insert = (3, 4)
        paper = doc.layouts.new("Folha 02")
        insert = paper.add_blockref(block.name, (100, 200))

        boxes, scans = expanded_layout_text(doc, set())

        self.assertEqual(len(boxes), 1)
        self.assertEqual((round(boxes[0].x_min), round(boxes[0].y_min)), (103, 204))
        self.assertEqual(boxes[0].space, "Folha 02")
        self.assertEqual(boxes[0].sheet_id, "LAYOUT:Folha 02")
        self.assertEqual(boxes[0].source_path,
                         [insert.dxf.handle, title.dxf.handle])
        self.assertEqual(scans["Folha 02"]["block_text_count"], 1)

    def test_flag_legada_de_blocos_nao_duplica_titulos(self):
        doc = ezdxf.new()
        block = doc.blocks.new("VISTA")
        block.add_text("PLANTA COBERTURA", dxfattribs={"height": 2})
        doc.modelspace().add_blockref(block.name, (100, 200))
        direct = doc.modelspace().add_text("PLANTA TÉRREO", dxfattribs={"height": 2})
        direct.dxf.insert = (500, 200)
        paper = doc.layouts.new("Folha 01")
        paper.add_blockref(block.name, (10, 20))

        with patch.dict("os.environ", {"VISAO_BUSCA_LE_BLOCOS": "1"}):
            legacy_boxes = collect_text_boxes(doc.modelspace())
            self.assertEqual(len(legacy_boxes), 2)
            parsed = ParsedDWG(qualidade="alta", motivo="", text_height=2,
                               cell=2, gap_cells=2, text_boxes=legacy_boxes)
            inventory = build_inventory(doc, parsed)

        self.assertEqual(inventory["text_counts"], {
            "model_direct": 1, "model_blocks": 1,
            "layout_direct": 0, "layout_blocks": 1,
        })
        self.assertEqual(len(inventory["view_candidates"]), 3)
        self.assertEqual(len({view["view_id"] for view in inventory["view_candidates"]}), 3)

    def test_coordenadas_de_layout_nao_preenchem_area_do_model(self):
        title = TextBox(0, 100, 200, 110, "PLANTA COBERTURA", height=10,
                        sheet_id="MODEL_FRAME:A")
        parsed = ParsedDWG(
            qualidade="alta", motivo="", text_height=10, cell=10, gap_cells=2,
            text_boxes=[title],
        )
        layout_area = TextBox(0, 70, 100, 80, "ÁREA: 180,11 M²", height=10,
                              sheet_id="LAYOUT:Folha 1", space="Folha 1")

        result = inventory_area_candidates(parsed, extra_boxes=[layout_area])

        self.assertIsNone(result["observed_relations"][0]["title_area_m2"])
        self.assertEqual(result["observed_relations"][0]["status"], "UNRESOLVED")

    def test_bloco_aninhado_mantem_caminho_de_origem(self):
        doc = ezdxf.new()
        child = doc.blocks.new("TEXTO")
        text = child.add_text("PLANTA TÉRREO", dxfattribs={"height": 2})
        text.dxf.insert = (3, 4)
        parent = doc.blocks.new("PRANCHA")
        inner = parent.add_blockref(child.name, (10, 20))
        outer = doc.modelspace().add_blockref(parent.name, (100, 200))

        boxes, scan = expanded_model_text(doc, set())

        self.assertEqual(len(boxes), 1)
        self.assertEqual((round(boxes[0].x_min), round(boxes[0].y_min)), (113, 224))
        self.assertEqual(boxes[0].source_path,
                         [outer.dxf.handle, inner.dxf.handle, text.dxf.handle])
        self.assertFalse(scan["skipped"])

    def test_titulos_iguais_na_folha_nao_se_fundem_sem_vista(self):
        boxes = [
            TextBox(100, 100, 300, 110, "PLANTA COBERTURA", height=10,
                    source_handle="A", sheet_id="FOLHA:1"),
            TextBox(100, 80, 180, 90, "ESCALA 1:100", height=10,
                    source_handle="B", sheet_id="FOLHA:1"),
            TextBox(500, 100, 700, 110, "PLANTA COBERTURA", height=10,
                    source_handle="C", sheet_id="FOLHA:1"),
            TextBox(500, 80, 580, 90, "ESCALA 1:200", height=10,
                    source_handle="D", sheet_id="FOLHA:1"),
        ]

        views = view_candidates(boxes, normalize_cad_text)

        self.assertEqual(len(views), 2)
        self.assertNotEqual(views[0]["view_id"], views[1]["view_id"])
        self.assertEqual([v["scale_candidates"][0]["value"] for v in views],
                         ["1:100", "1:200"])
        self.assertTrue(all(v["duplicate_title_on_sheet"] for v in views))
        self.assertTrue(all(v["coverage"] == "UNKNOWN" for v in views))

    def test_escala_com_pontos_e_escala_em_textos_separados(self):
        boxes = [
            TextBox(100, 300, 300, 320,
                    "PLANTA FORNO ROTATIVO ESCALA........1/200", height=20,
                    source_handle="A"),
            TextBox(100, 200, 280, 220, "PLANTA TÉRREO", height=20,
                    source_handle="B"),
            TextBox(100, 170, 150, 190, "ESC", height=20,
                    source_handle="C"),
            TextBox(360, 170, 430, 190, "1/75", height=20,
                    source_handle="D"),
        ]

        views = view_candidates(boxes, normalize_cad_text)

        self.assertEqual([v["scale_state"] for v in views], ["OBSERVED", "OBSERVED"])
        self.assertEqual([[c["value"] for c in v["scale_candidates"]] for v in views],
                         [["1/200"], ["1/75"]])
        self.assertEqual(views[1]["scale_candidates"][0]["label_source_handle"], "C")

    def test_vista_numerada_e_plantas_de_contexto(self):
        boxes = [
            TextBox(100, 300, 300, 320, "15_FACHADA BLOCO A", height=20,
                    source_handle="A"),
            TextBox(100, 270, 200, 290, "Esc: 1/200", height=20,
                    source_handle="B"),
            TextBox(600, 300, 800, 320, "PLANTA - SITUAÇÃO ESC 1:1000",
                    height=20, source_handle="C"),
            TextBox(900, 300, 1100, 320, "PLANTA DE RISCO ESC 1:200",
                    height=20, source_handle="D"),
        ]

        views = view_candidates(boxes, normalize_cad_text)

        self.assertEqual([v["kind"] for v in views],
                         ["ELEVATION", "CONTEXT_PLAN", "CONTEXT_PLAN"])
        self.assertEqual([v["scale_candidates"][0]["value"] for v in views],
                         ["1/200", "1:1000", "1:200"])

    def test_build_inventory_liga_relacao_a_candidato_de_vista(self):
        doc = ezdxf.new()
        title = doc.modelspace().add_text("PLANTA COBERTURA ÁREA: 180,11 M²",
                                          dxfattribs={"height": 10})
        title.dxf.insert = (100, 200)
        parsed = ParsedDWG(
            qualidade="alta", motivo="", text_height=10, cell=10, gap_cells=2,
            text_boxes=[TextBox(100, 200, 450, 214,
                                "PLANTA COBERTURA ÁREA: 180,11 M²", height=10,
                                source_handle=title.dxf.handle)],
        )

        result = build_inventory(doc, parsed)

        self.assertEqual(len(result["view_candidates"]), 1)
        self.assertEqual(result["observed_relations"][0]["view_id"],
                         result["view_candidates"][0]["view_id"])
        self.assertEqual(result["coverage"], "UNKNOWN")

    def test_dois_quadros_observados_divergem_do_titulo(self):
        boxes = [TextBox(20000, 2000, 20500, 2050,
                         "PLANTA BAIXA - TÉRREO ÁREA: 9.759,80 M²", height=40)]
        for x, value in [(0, "9.353,31M²"), (1000, "9.977,92M²")]:
            boxes.extend([
                TextBox(x, 3000, x + 250, 3040, "QUADRO DE ÁREAS", height=40),
                TextBox(x, 2940, x + 100, 2970, "TÉRREO", height=40),
                TextBox(x + 150, 2940, x + 280, 2970, value, height=40),
            ])
        parsed = ParsedDWG(qualidade="alta", motivo="", text_height=40,
                           cell=40, gap_cells=2, text_boxes=boxes)

        relation = inventory_area_candidates(parsed)["observed_relations"][0]

        self.assertEqual(relation["status"], "ALL_OBSERVED_ROWS_DIVERGE")
        self.assertEqual({row["total_m2"] for row in relation["matching_board_rows"]},
                         {9353.31, 9977.92})

        boxes[-1].text = "9.759,80M²"
        relation_with_match = inventory_area_candidates(parsed)["observed_relations"][0]
        self.assertEqual(relation_with_match["status"], "AMBIGUOUS")

    def test_cabecalho_proximo_nao_rouba_celula_da_linha(self):
        boxes = [
            TextBox(0, 100, 230, 105, "PLANTA BAIXA 3º PAVIMENTO ÁREA: 174,70 M²", height=1),
            TextBox(10, 40, 20, 41, "QUADRO DE ÁREAS", height=1),
            TextBox(8, 35, 15, 36, "3º PAVIMENTO", height=1),
            TextBox(19, 35, 23, 36, "173,16 M²", height=1),
            TextBox(24, 31, 30, 32, "QUADRO DE ÁREAS", height=1),
            TextBox(25, 27, 29, 28, "BATERIA", height=1),
            TextBox(31, 27, 35, 28, "16,30 M²", height=1),
        ]
        parsed = ParsedDWG(qualidade="alta", motivo="", text_height=1,
                           cell=1, gap_cells=2, text_boxes=boxes)

        relation = inventory_area_candidates(parsed)["observed_relations"][0]

        self.assertEqual(relation["status"], "OBSERVED_DIVERGENCE")
        self.assertEqual([(row["label"], row["total_m2"])
                          for row in relation["matching_board_rows"]],
                         [("3O PAVIMENTO", 173.16)])

    def test_moldura_explica_folha_sem_inferir_proximidade(self):
        doc = ezdxf.new()
        frame = doc.blocks.new(name="RP - FORMATO A1")
        frame.add_lwpolyline([(0, 0), (841, 0), (841, 594), (0, 594)], close=True)
        doc.modelspace().add_blockref(frame.name, (0, 0))
        doc.modelspace().add_blockref(frame.name, (1000, 0))

        sheets = model_frames(doc)

        self.assertEqual(len(sheets), 2)
        self.assertEqual(sheet_for_point(100, 100, sheets), sheets[0]["sheet_id"])
        self.assertEqual(sheet_for_point(1100, 100, sheets), sheets[1]["sheet_id"])
        self.assertIsNone(sheet_for_point(900, 100, sheets))

    def test_molduras_fechadas_com_carimbos_distintos(self):
        doc = ezdxf.new()
        model = doc.modelspace()
        for offset in (0, 1200):
            model.add_lwpolyline([(offset, 0), (offset + 1000, 0),
                                  (offset + 1000, 700), (offset, 700)], close=True)
            model.add_text("TAMANHO FOLHA", dxfattribs={"insert": (offset + 900, 70)})
            for index in range(35):
                model.add_text(f"ITEM {index}", dxfattribs={"insert": (offset + 80, 150 + index * 12)})

        sheets = model_frames(doc)

        self.assertEqual(len(sheets), 2)
        self.assertEqual(sheet_for_point(100, 400, sheets), sheets[0]["sheet_id"])
        self.assertEqual(sheet_for_point(1300, 400, sheets), sheets[1]["sheet_id"])
        self.assertIsNone(sheet_for_point(1100, 400, sheets))

    def test_molduras_compostas_por_quatro_lines(self):
        doc = ezdxf.new()
        model = doc.modelspace()
        for offset, number in ((0, "01/02"), (1200, "02/02")):
            points = [(offset, 0), (offset + 1000, 0),
                      (offset + 1000, 700), (offset, 700)]
            for a, b in zip(points, points[1:] + points[:1]):
                model.add_line(a, b, dxfattribs={"layer": "MOLDURA"})
            model.add_text(f"FOLHA {number}", dxfattribs={"insert": (offset + 900, 70)})
            for index in range(35):
                model.add_text(f"ITEM {index}", dxfattribs={"insert": (offset + 80, 150 + index * 12)})

        sheets = model_frames(doc)

        self.assertEqual(len(sheets), 2)
        self.assertEqual([len(sheet["source_handles"]) for sheet in sheets], [4, 4])
        self.assertEqual(sheet_for_point(300, 350, sheets), sheets[0]["sheet_id"])

    def test_bloco_de_nome_numerico_com_lateral_segmentada(self):
        doc = ezdxf.new()
        border = doc.blocks.new(name="434532")
        border.add_line((0, 0), (1000, 0), dxfattribs={"layer": "FORMATO"})
        border.add_line((0, 700), (1000, 700), dxfattribs={"layer": "FORMATO"})
        border.add_line((1000, 0), (1000, 700), dxfattribs={"layer": "FORMATO"})
        border.add_line((0, 0), (0, 250), dxfattribs={"layer": "FORMATO"})
        border.add_line((0, 280), (0, 700), dxfattribs={"layer": "FORMATO"})
        stamp = doc.blocks.new(name="SELO")
        stamp.add_line((0, 0), (120, 0))
        stamp.add_line((120, 0), (120, 100))
        stamp.add_line((120, 100), (0, 100))
        stamp.add_line((0, 100), (0, 0))
        model = doc.modelspace()
        for offset in (0, 1200):
            model.add_blockref(border.name, (offset, 0))
            model.add_blockref(stamp.name, (offset + 850, 20))
            model.add_text("FOLHA:", dxfattribs={"insert": (offset + 900, 70)})
            for index in range(35):
                model.add_text(f"ITEM {index}", dxfattribs={"insert": (offset + 100, 150 + index * 12)})

        sheets = model_frames(doc)

        self.assertEqual(len(sheets), 2)
        self.assertTrue(all(sheet["source_handles"] for sheet in sheets))
        self.assertEqual(sheet_for_point(100, 400, sheets), sheets[0]["sheet_id"])
        self.assertEqual(sheet_for_point(1300, 400, sheets), sheets[1]["sheet_id"])

    def test_bloco_sem_contorno_completo_nao_atribui_folha(self):
        doc = ezdxf.new()
        border = doc.blocks.new(name="434532")
        border.add_line((0, 0), (1000, 0))
        border.add_line((0, 700), (1000, 700))
        border.add_line((1000, 0), (1000, 700))
        model = doc.modelspace()
        for offset in (0, 1200):
            model.add_blockref(border.name, (offset, 0))
            model.add_text("FOLHA:", dxfattribs={"insert": (offset + 900, 70)})
            for index in range(35):
                model.add_text(f"ITEM {index}", dxfattribs={"insert": (offset + 100, 150 + index * 12)})

        self.assertEqual(model_frames(doc), [])

    def test_bloco_com_contorno_e_pouco_texto_preserva_folha(self):
        doc = ezdxf.new()
        border = doc.blocks.new(name="434532")
        corners = [(0, 0), (1000, 0), (1000, 700), (0, 700)]
        for a, b in zip(corners, corners[1:] + corners[:1]):
            border.add_line(a, b)
        model = doc.modelspace()
        for offset in (0, 1200):
            model.add_blockref(border.name, (offset, 0))
            model.add_text("FOLHA:", dxfattribs={"insert": (offset + 900, 70)})
            for index in range(12):
                model.add_text(f"NOTA {index}", dxfattribs={"insert": (offset + 100, 150 + index * 12)})

        sheets = model_frames(doc)

        self.assertEqual(len(sheets), 2)
        self.assertEqual(sheet_for_point(300, 350, sheets), sheets[0]["sheet_id"])

    def test_quadro_que_cobre_duas_folhas_nao_vira_folha(self):
        doc = ezdxf.new()
        model = doc.modelspace()
        model.add_lwpolyline([(0, 0), (2400, 0), (2400, 900), (0, 900)], close=True)
        for x in (850, 2050):
            model.add_lwpolyline([(x, 50), (x + 100, 50), (x + 100, 130), (x, 130)], close=True)
            model.add_text("FOLHA:", dxfattribs={"insert": (x + 80, 80)})

        self.assertEqual(model_frames(doc), [])

    def test_celula_do_carimbo_sem_conteudo_nao_vira_folha(self):
        doc = ezdxf.new()
        model = doc.modelspace()
        for offset in (0, 1200):
            model.add_lwpolyline([(offset, 0), (offset + 1000, 0),
                                  (offset + 1000, 700), (offset, 700)], close=True)
            model.add_text("FOLHA:", dxfattribs={"insert": (offset + 900, 70)})

        self.assertEqual(model_frames(doc), [])

    def test_proveniencia_sobrevive_serializacao_do_job(self):
        parsed = ParsedDWG(
            qualidade="alta", motivo="", text_height=10, cell=10, gap_cells=2,
            text_boxes=[TextBox(10, 20, 30, 40, "PLANTA BAIXA", source_handle="AB",
                                layer="TEXTOS", sheet_id="MODEL_FRAME:FF",
                                source_path=["AB"])],
            sheets=[{"sheet_id": "MODEL_FRAME:FF", "source_handle": "FF"}],
        )

        loaded = ParsedDWG.from_dict(parsed.to_dict())

        self.assertEqual(loaded.text_boxes[0].source_handle, "AB")
        self.assertEqual(loaded.text_boxes[0].sheet_id, "MODEL_FRAME:FF")
        self.assertEqual(loaded.text_boxes[0].source_path, ["AB"])
        self.assertEqual(loaded.sheets[0]["source_handle"], "FF")

    def test_quadro_de_outra_folha_continua_candidato_com_origem_explicita(self):
        parsed = ParsedDWG(
            qualidade="alta", motivo="", text_height=30, cell=30, gap_cells=2,
            text_boxes=[
                TextBox(4000, 2000, 4700, 2050, "PLANTA BAIXA - SUBSOLO ÁREA: 100,00 M²",
                        50, "A1", "TEXTOS", "MODEL_FRAME:A"),
                TextBox(900, 2100, 1200, 2140, "QUADRO DE ÁREAS",
                        35, "B1", "TEXTOS", "MODEL_FRAME:B"),
                TextBox(800, 1950, 900, 1980, "SUBSOLO",
                        30, "B2", "TEXTOS", "MODEL_FRAME:B"),
                TextBox(920, 1957, 1020, 1987, "90,00M²",
                        30, "B3", "TEXTOS", "MODEL_FRAME:B"),
            ],
        )

        relation = inventory_area_candidates(parsed)["observed_relations"][0]

        self.assertEqual(relation["status"], "OBSERVED_DIVERGENCE")
        self.assertEqual(relation["sheet_id"], "MODEL_FRAME:A")
        self.assertEqual(relation["sheet_relation"], "OTHER_SHEET")
        self.assertEqual(relation["matching_board_rows"][0]["total_m2"], 90.0)

    def test_texto_de_layer_oculta_nao_comprova_area(self):
        parsed = ParsedDWG(
            qualidade="alta", motivo="", text_height=10, cell=10, gap_cells=2,
            text_boxes=[
                TextBox(0, 0, 300, 20, "PLANTA BAIXA - SUBSOLO ÁREA: 100,00 M²",
                        source_handle="A", layer="DESLIGADA"),
                TextBox(0, 50, 300, 70, "PLANTA BAIXA - TÉRREO ÁREA: 90,00 M²",
                        source_handle="B", layer="VISIVEL"),
            ],
            hidden_layers=["DESLIGADA"],
        )

        result = inventory_area_candidates(parsed)

        self.assertEqual(len(result["observed_relations"]), 1)
        self.assertEqual(result["observed_relations"][0]["title_area_m2"], 90.0)

    def test_quadro_de_areas_compartimentadas_nao_substitui_quadro_geral(self):
        parsed = ParsedDWG(
            qualidade="alta", motivo="", text_height=10, cell=10, gap_cells=2,
            text_boxes=[
                TextBox(400, 200, 700, 220, "PLANTA BAIXA - 5º PAVIMENTO Ac= 174,45 m²"),
                TextBox(100, 260, 200, 270, "QUADRO DE ÁREAS"),
                TextBox(100, 250, 109, 260, "5º PAVIMENTO"),
                TextBox(110, 250, 120, 260, "173,16M²"),
                TextBox(900, 260, 1100, 270, "QUADRO DE ÁREAS COMPARTIMENTADAS"),
                TextBox(900, 250, 909, 260, "5º PAVIMENTO"),
                TextBox(910, 250, 920, 260, "17,59M²"),
            ],
        )

        relation = inventory_area_candidates(parsed)["observed_relations"][0]

        self.assertEqual(relation["status"], "OBSERVED_DIVERGENCE")
        self.assertEqual([row["total_m2"] for row in relation["matching_board_rows"]], [173.16])
        self.assertEqual([row["total_m2"] for row in relation["compartmented_board_rows"]], [17.59])

    def test_propriedade_de_paragrafo_mtext_nao_vira_prefixo_do_titulo(self):
        raw = "\\pxsm1;{\\H0.64x;PLANTA BAIXA - SUBSOLO\\PÁREA: 1.350,21 m²}"
        self.assertEqual(normalize_cad_text(raw), "PLANTA BAIXA - SUBSOLO AREA: 1.350,21 M2")

    def test_formatacao_mtext_no_meio_da_palavra_e_area_ac(self):
        raw = (
            "\\A1;{\\fCentury Gothic|b1|i0|c0|p34;\\H0.5625x;"
            "\\C253;P\\H1.156x;lanta Baixa 5º Pavimento "
            "\\P\\H0.57674x;esc. 1:100 Ac= 174,45 m²}"
        )
        normalized = normalize_cad_text(raw)
        self.assertEqual(normalized, "PLANTA BAIXA 5O PAVIMENTO ESC. 1:100 AC= 174,45 M2")
        parsed = ParsedDWG(
            qualidade="alta", motivo="", text_height=10, cell=10, gap_cells=2,
            text_boxes=[TextBox(0, 0, 400, 40, raw, source_handle="7E0184")],
        )
        result = inventory_area_candidates(parsed)
        self.assertEqual(result["observed_relations"][0]["title_area_m2"], 174.45)
        self.assertEqual(result["observed_relations"][0]["title_area_source_handle"], "7E0184")

    def test_titulo_com_mtext_e_quadro_em_unidades_distintas(self):
        parsed = ParsedDWG(
            qualidade="alta", motivo="", text_height=20, cell=20, gap_cells=2,
            text_boxes=[
                TextBox(100, 200, 700, 230, "PLANTA BAIXA-SEDE DO GRÊMIO \\P{\\H0.5x;ESCALA 1/100\\PÁREA:...497,25 M²}"),
                TextBox(100, 250, 300, 270, "QUADRO DE ÁREAS"),
                TextBox(210, 260, 310, 280, "470,40"),
            ],
        )

        result = inventory_area_candidates(parsed)

        self.assertEqual(result["coverage"], "UNKNOWN")
        self.assertEqual([x["kind"] for x in result["candidates"]], ["TITLE", "BOARD_HEADING", "AREA_VALUE"])
        self.assertEqual(result["candidates"][0]["area_values_m2"], [497.25])
        self.assertEqual(result["candidates"][2]["numeric_values"], [470.40])
        self.assertEqual(result["candidates"][2]["area_values_m2"], [])
        self.assertIsNone(result["candidates"][0]["sheet_id"])

    def test_limite_nao_alega_cobertura(self):
        parsed = ParsedDWG(
            qualidade="alta", motivo="", text_height=10, cell=10, gap_cells=2,
            text_boxes=[
                TextBox(0, 0, 30, 10, "PLANTA COBERTURA"),
                TextBox(0, 20, 30, 30, "QUADRO DE AREAS"),
            ],
        )
        result = inventory_area_candidates(parsed, max_candidates=1)
        self.assertTrue(result["truncated"])
        self.assertEqual(result["coverage"], "UNKNOWN")
        self.assertEqual(len(result["candidates"]), 1)

    def test_soma_linha_do_subsolo_e_divergencia_explicitada(self):
        parsed = ParsedDWG(
            qualidade="alta", motivo="", text_height=30, cell=30, gap_cells=2,
            text_boxes=[
                TextBox(4000, 2000, 4700, 2050, "PLANTA BAIXA - SUBSOLO ESC.: 1:100 ÁREA: 1.350,21 M²", 50),
                TextBox(900, 2100, 1200, 2140, "QUADRO DE ÁREAS", 35),
                TextBox(800, 1950, 900, 1980, "SUBSOLO", 30),
                TextBox(920, 1957, 1020, 1987, "218,02M²", 30),
                TextBox(1100, 1957, 1200, 1987, "467,91M²", 30),
                TextBox(1300, 1957, 1400, 1987, "664,28M²", 30),
                TextBox(800, 1860, 900, 1890, "TÉRREO", 30),
                TextBox(920, 1867, 1020, 1897, "339,68M²", 30),
                TextBox(4000, 1700, 4700, 1750, "PLANTA BAIXA - SEDE DO GRÊMIO ÁREA: 497,25 M²", 50),
                TextBox(900, 1600, 1200, 1640, "QUADRO DE ÁREAS", 35),
                TextBox(800, 1450, 930, 1480, "SEDE GRÊMIO", 30),
                TextBox(1200, 1457, 1300, 1487, "470,40M²", 30),
            ],
        )
        result = inventory_area_candidates(parsed)
        statuses = {r["identity"]: r["status"] for r in result["observed_relations"]}
        self.assertEqual(statuses["SUBSOLO"], "OBSERVED_MATCH")
        self.assertEqual(statuses["SEDE GREMIO"], "OBSERVED_DIVERGENCE")
        self.assertEqual(result["coverage"], "UNKNOWN")

    def test_endpoint_retorna_candidatos_do_job_sem_declarar_cobertura(self):
        parsed = ParsedDWG(
            qualidade="alta", motivo="", text_height=10, cell=10, gap_cells=2,
            text_boxes=[TextBox(0, 0, 30, 10, "PLANTA COBERTURA ÁREA: 180,11 m²",
                                source_handle="A")],
        )
        with patch("table_pipeline.router.load_parsed_dwg", return_value=parsed), patch(
            "table_pipeline.router._doc_em_memoria", {"job-teste": ezdxf.new()}
        ):
            response = asyncio.run(inventory_areas_endpoint("job-teste"))
        self.assertEqual(response["coverage"], "UNKNOWN")
        self.assertEqual(response["candidates"][0]["area_values_m2"], [180.11])

    def test_endpoint_reabre_dxf_quando_doc_nao_esta_em_memoria(self):
        parsed = ParsedDWG(
            qualidade="alta", motivo="", text_height=10, cell=10, gap_cells=2,
            text_boxes=[TextBox(0, 0, 30, 10, "PLANTA COBERTURA")],
        )
        doc = ezdxf.new()
        with patch("table_pipeline.router.load_parsed_dwg", return_value=parsed), patch(
            "table_pipeline.router._doc_em_memoria", {}
        ), patch("table_pipeline.router.recover.readfile", return_value=(doc, None)) as reader:
            response = asyncio.run(inventory_areas_endpoint("job-disco"))

        reader.assert_called_once()
        self.assertEqual(response["job_id"], "job-disco")
        self.assertEqual(response["coverage"], "UNKNOWN")

    def test_endpoint_job_expirado(self):
        with patch("table_pipeline.router.load_parsed_dwg", side_effect=FileNotFoundError):
            with self.assertRaises(HTTPException) as caught:
                asyncio.run(inventory_areas_endpoint("inexistente"))
        self.assertEqual(caught.exception.status_code, 404)

    def test_area_em_texto_separado_fica_sem_par_de_quadro(self):
        parsed = ParsedDWG(
            qualidade="alta", motivo="", text_height=35, cell=35, gap_cells=2,
            text_boxes=[
                TextBox(136622, -15423, 137000, -15374, "PLANTA DO GALPÃO 1", 35),
                TextBox(136625, -15496, 136700, -15468, "ÁREA", 20),
                TextBox(137055, -15496, 137200, -15468, "2.058,00M²", 20),
            ],
        )
        relation = inventory_area_candidates(parsed)["observed_relations"][0]
        self.assertEqual(relation["title_area_m2"], 2058.0)
        self.assertEqual(relation["status"], "UNRESOLVED")

    def test_coluna_total_nao_e_somada_as_parcelas(self):
        parsed = ParsedDWG(
            qualidade="alta", motivo="", text_height=30, cell=30, gap_cells=2,
            text_boxes=[
                TextBox(4000, 2000, 4500, 2050, "PLANTA BAIXA - SUBSOLO ÁREA: 914,59 M²", 50),
                TextBox(900, 2100, 1200, 2140, "QUADRO DE ÁREAS", 35),
                TextBox(800, 1950, 900, 1980, "SUBSOLO", 30),
                TextBox(920, 1957, 1020, 1987, "719,84M²", 30),
                TextBox(1100, 1957, 1200, 1987, "194,75M²", 30),
                TextBox(1300, 1957, 1400, 1987, "914,59M²", 30),
            ],
        )
        relation = inventory_area_candidates(parsed)["observed_relations"][0]
        self.assertEqual(relation["status"], "OBSERVED_MATCH")
        row = relation["matching_board_rows"][0]
        self.assertEqual(row["aggregation"], "EXPLICIT_TOTAL")
        self.assertEqual(row["total_m2"], 914.59)


if __name__ == "__main__":
    unittest.main()
