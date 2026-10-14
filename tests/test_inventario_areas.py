"""Casos de texto CAD observados nos desenhos do gold IT-03."""

import asyncio
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from table_pipeline.geometry import TextBox
from table_pipeline.inventario_areas import inventory_area_candidates
from table_pipeline.inventario_areas import normalize_cad_text
from table_pipeline.parsed_dwg import ParsedDWG
from table_pipeline.router import inventory_areas_endpoint


class InventoryAreaCandidatesTest(unittest.TestCase):
    def test_propriedade_de_paragrafo_mtext_nao_vira_prefixo_do_titulo(self):
        raw = "\\pxsm1;{\\H0.64x;PLANTA BAIXA - SUBSOLO\\PÁREA: 1.350,21 m²}"
        self.assertEqual(normalize_cad_text(raw), "PLANTA BAIXA - SUBSOLO AREA: 1.350,21 M2")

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
            text_boxes=[TextBox(0, 0, 30, 10, "PLANTA COBERTURA ÁREA: 180,11 m²")],
        )
        with patch("table_pipeline.router.load_parsed_dwg", return_value=parsed):
            response = asyncio.run(inventory_areas_endpoint("job-teste"))
        self.assertEqual(response["coverage"], "UNKNOWN")
        self.assertEqual(response["candidates"][0]["area_values_m2"], [180.11])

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
