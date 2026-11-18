"""Falhas de upload/parse não deixam arquivos de jobs incompletos."""

import asyncio
import importlib
import io
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import UploadFile

import api
from table_pipeline.parsed_dwg import ParsedDWG

router_module = importlib.import_module("table_pipeline.router")


class ParseCleanupTest(unittest.TestCase):
    def test_leitura_do_upload_falha_sem_deixar_temporario(self):
        def broken_read():
            raise OSError("falha de leitura")

        broken = SimpleNamespace(filename="teste.dxf", file=SimpleNamespace(read=broken_read))
        with TemporaryDirectory() as folder, patch("tempfile.tempdir", folder):
            with self.assertRaises(OSError):
                api._load_dxf_to_tmp(broken)
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_dxf_ilegivel_nao_deixa_job_no_disco(self):
        upload = UploadFile(filename="teste.dxf", file=io.BytesIO(b"dxf de teste"))
        with TemporaryDirectory() as folder, patch("tempfile.tempdir", folder):
            with patch.object(router_module.recover, "readfile", side_effect=ValueError("DXF ilegível")):
                with self.assertRaisesRegex(ValueError, "DXF ilegível"):
                    asyncio.run(router_module.parse_endpoint(upload))
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_falha_ao_persistir_remove_dxf_e_json_parcial(self):
        upload = UploadFile(filename="teste.dxf", file=io.BytesIO(b"dxf de teste"))

        def save_partial(parsed, job_id):
            (Path(folder) / f"table_pipeline_parsed_{job_id}.json").write_text("{")
            raise OSError("sem espaço")

        with TemporaryDirectory() as folder, patch("tempfile.tempdir", folder):
            with patch.object(router_module.recover, "readfile", return_value=(object(), None)), \
                    patch.object(router_module, "parse_dwg", return_value=object()), \
                    patch.object(router_module, "save_parsed_dwg", side_effect=save_partial):
                with self.assertRaisesRegex(OSError, "sem espaço"):
                    asyncio.run(router_module.parse_endpoint(upload))
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_job_valido_preserva_arquivos_para_as_proximas_etapas(self):
        upload = UploadFile(filename="teste.dxf", file=io.BytesIO(b"dxf de teste"))
        parsed = ParsedDWG(qualidade="alta", motivo="teste", text_height=1, cell=1, gap_cells=1)
        with TemporaryDirectory() as folder, patch("tempfile.tempdir", folder):
            with patch.object(router_module.recover, "readfile", return_value=(object(), None)), \
                    patch.object(router_module, "parse_dwg", return_value=parsed), \
                    patch.object(router_module, "_REUSA_DOC", False):
                result = asyncio.run(router_module.parse_endpoint(upload))
            self.assertEqual(result["qualidade"], "alta")
            self.assertEqual(len(list(Path(folder).iterdir())), 2)

    def test_new_parse_releases_abandoned_document_before_reading(self):
        upload = UploadFile(filename="teste.dxf", file=io.BytesIO(b"dxf de teste"))
        document = object()
        parsed = ParsedDWG(qualidade="alta", motivo="teste", text_height=1, cell=1, gap_cells=1)

        def read_without_previous_document(path):
            self.assertEqual(router_module._doc_em_memoria, {})
            return document, None

        with TemporaryDirectory() as folder, patch("tempfile.tempdir", folder), \
                patch.dict(router_module._doc_em_memoria, {'abandoned': object()}, clear=True), \
                patch.object(router_module, '_REUSA_DOC', True), \
                patch.object(router_module.recover, 'readfile', side_effect=read_without_previous_document), \
                patch.object(router_module, 'parse_dwg', return_value=parsed):
            result = asyncio.run(router_module.parse_endpoint(upload))
            self.assertEqual(router_module._doc_em_memoria, {result['job_id']: document})


if __name__ == "__main__":
    unittest.main()
