"""Casos de texto CAD observados nos desenhos do gold IT-03."""

import asyncio
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from table_pipeline.geometry import TextBox
from table_pipeline.inventario_areas import inventory_area_candidates
from table_pipeline.parsed_dwg import ParsedDWG
from table_pipeline.router import inventory_areas_endpoint


class InventoryAreaCandidatesTest(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
