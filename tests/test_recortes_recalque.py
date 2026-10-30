"""Contrato opt-in, limites e isolamento espacial dos complementos de recalque."""
import asyncio
import io
import json
import os
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import ezdxf
from PIL import Image

from table_pipeline.geometry import collect_text_boxes
from table_pipeline.inventario_conteudos import recalque_candidates
from table_pipeline.inventario_areas import normalize_cad_text
from table_pipeline.parsed_dwg import ParsedDWG
from table_pipeline.recortes_recalque import render_recalque_context, select_sources
from table_pipeline.router import RenderFinalRequest, render_final_endpoint


class RecalqueContextTest(unittest.TestCase):
    def setUp(self):
        self.doc = ezdxf.new()
        for i, text in enumerate(['HR DE COLUNA', 'H.R.', 'DETALHE HR', 'SHR', 'HR1']):
            self.doc.modelspace().add_text(text, dxfattribs={'insert': (i*100, 0), 'height': 1})
        sources, _ = recalque_candidates(collect_text_boxes(self.doc.modelspace()), normalize_cad_text)
        self.inventory = {'recalque_candidates': sources}

    def test_selection_preserves_origin_and_excludes_layout_and_detail(self):
        source = self.inventory['recalque_candidates'][0]
        self.inventory['recalque_candidates'].insert(0, {**source, 'space': 'Folha 1'})
        self.inventory['recalque_candidates'].insert(2, source.copy())
        selected = select_sources(self.inventory, max_images=2, max_chars=90)
        self.assertEqual([s['text_excerpt'] for s in selected], ['HR DE COLUNA', 'H.R.'])
        self.assertTrue(all(s['implantation_state'] == 'UNKNOWN' for s in selected))

    def test_real_render_bounded_and_traceable(self):
        with patch.dict(os.environ, {'VISAO_RECALQUE_MAX_IMAGENS': '1', 'VISAO_RECALQUE_MAX_PX': '400'}):
            rendered, report = render_recalque_context(self.doc, self.inventory)
        self.assertEqual(len(rendered), 1)
        bounds = rendered[0]['provenance']['rendered_bbox_dxf']
        self.assertLessEqual((bounds[2]-bounds[0])*(bounds[3]-bounds[1]), 92**2)
        with Image.open(io.BytesIO(rendered[0]['png'])) as image:
            self.assertLessEqual(max(image.size), 400)
        self.assertEqual(report['attempts'][0]['status'], 'RENDERED')
        self.assertEqual(report['coverage'], 'UNKNOWN')

    def test_dense_anchor_does_not_bypass_entity_cap(self):
        for _ in range(4):
            self.doc.modelspace().add_line((0, 0), (1, 0))
        with patch.dict(os.environ, {'VISAO_RECALQUE_MAX_ENTIDADES': '1', 'VISAO_RECALQUE_MAX_IMAGENS': '1'}), patch('table_pipeline.recortes_recalque.render_overview_with_rects') as render:
            output, report = render_recalque_context(self.doc, self.inventory)
        self.assertEqual(output, [])
        self.assertEqual(report['attempts'][0]['status'], 'ENTITY_LIMIT')
        render.assert_not_called()

    def test_failed_render_is_explicit(self):
        with patch('table_pipeline.recortes_recalque.render_overview_with_rects', return_value=False):
            output, report = render_recalque_context(self.doc, self.inventory)
        self.assertEqual(output, [])
        self.assertTrue(all(a['status'] == 'RENDER_FAILED' for a in report['attempts']))

    def test_invalid_limits_fail_early(self):
        with patch.dict(os.environ, {'VISAO_RECALQUE_RAIO_TH': 'nan'}):
            with self.assertRaises(ValueError):
                render_recalque_context(self.doc, self.inventory)

    def endpoint(self, enabled, has_group):
        table = dict(score=1, keyword_count=1, text_count=1, text_height=1,
                     bbox=dict(x_min=0,y_min=0,x_max=1,y_max=1), keywords=['HR'])
        body = RenderFinalRequest(job_id='fixture', resultados={'HIDRANTES_MANGOTINHOS': [table] if has_group else []}, include_recalque_context=enabled)
        parsed = ParsedDWG('alta', '', 1, 1, 1)
        extra = dict(name='extra.png', png=b'png', score=0, keyword_count=1,
                     bbox=(0,0,1,1), keywords=[], provenance={'coverage': 'UNKNOWN'})
        with patch('table_pipeline.router.load_parsed_dwg', return_value=parsed), patch('table_pipeline.router.recover.readfile', return_value=(self.doc,None)), patch('table_pipeline.router.aggregate_and_render', return_value=([],{})), patch('table_pipeline.router.build_inventory', return_value=self.inventory), patch('table_pipeline.router.cleanup_job'), patch('table_pipeline.recortes_recalque.render_recalque_context', return_value=([extra], {'version':1, 'status':'COMPLETED'})) as render:
            response = asyncio.run(render_final_endpoint(body))
        with zipfile.ZipFile(io.BytesIO(response.body)) as archive:
            manifest = json.loads(archive.read('manifest.json'))
        return manifest, render.call_count

    def test_off_preserves_contract(self):
        manifest, count = self.endpoint(False, True)
        self.assertNotIn('recalque_context', manifest)
        self.assertEqual(count, 0)

    def test_does_not_create_system_from_reference_alone(self):
        manifest, count = self.endpoint(True, False)
        self.assertEqual(count, 0)
        self.assertEqual(manifest['recalque_context']['status'], 'NO_EXISTING_GROUP')
        self.assertEqual(manifest['regras'], {})

    def test_on_routes_provenance_to_existing_group(self):
        manifest, count = self.endpoint(True, True)
        self.assertEqual(count, 1)
        extra = manifest['regras']['HIDRANTES_MANGOTINHOS'][0]
        self.assertEqual(extra['file'], 'extra.png')
        self.assertEqual(extra['provenance']['coverage'], 'UNKNOWN')
