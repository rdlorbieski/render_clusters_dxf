import hashlib
import os
import unittest
import asyncio
import io
import json
import zipfile
from unittest.mock import patch

import ezdxf

from table_pipeline.proveniencia_textos import TextEvidenceIndex
from table_pipeline.referencias_recalque import annotate_recalque_views, named_recalque_references
from table_pipeline.router import RenderFinalRequest, render_final_endpoint
from table_pipeline.parsed_dwg import ParsedDWG


class NamedRecalqueReferencesTests(unittest.TestCase):
    def make_doc(self):
        doc=ezdxf.new();block=doc.blocks.new('HIDRANTE DE RECALQUE')
        block.add_line((0,0),(1,1))
        insert=doc.modelspace().add_blockref(block.name,(5,5))
        doc.modelspace().add_text('ISOMETRICO DE HIDRANTES',dxfattribs={'insert':(1,1),'height':.2})
        return doc,insert

    def test_visible_named_object_and_title_are_bound_to_png(self):
        doc,insert=self.make_doc()
        rendered=[{'name':'a.png','png':b'image','provenance':{'rendered_bbox_dxf':[0,0,20,20]}}]
        report=annotate_recalque_views(doc,rendered,{'a.png'},TextEvidenceIndex.build(doc))
        p=rendered[0]['provenance']['recalque_view_context']
        self.assertEqual(report['eligible_files'],['a.png'])
        self.assertEqual(p['references'][0]['source_path'],[insert.dxf.handle])
        self.assertEqual(p['image_sha256'],hashlib.sha256(b'image').hexdigest())
        self.assertEqual(p['view_ownership'],'UNKNOWN')

    def test_partial_object_or_other_group_is_not_annotated(self):
        for names,region in [({'a.png'},[5.5,0,20,20]),(set(),[0,0,20,20])]:
            doc,_=self.make_doc();rendered=[{'name':'a.png','png':b'image','provenance':{'rendered_bbox_dxf':region}}]
            report=annotate_recalque_views(doc,rendered,names,TextEvidenceIndex.build(doc))
            self.assertEqual(report['eligible_files'],[])
            self.assertNotIn('recalque_view_context',rendered[0]['provenance'])

    def test_layout_hidden_and_named_detail_are_not_model_symbol_references(self):
        doc,_=self.make_doc();doc.modelspace().delete_all_entities()
        doc.layouts.new('Papel').add_blockref('HIDRANTE DE RECALQUE',(0,0))
        doc.blocks.new('DETALHE_RECALQUE').add_line((0,0),(1,1))
        doc.modelspace().add_blockref('DETALHE_RECALQUE',(0,0))
        doc.layers.new('hidden',dxfattribs={'color':-7})
        doc.modelspace().add_blockref('HIDRANTE DE RECALQUE',(0,0),dxfattribs={'layer':'hidden'})
        self.assertEqual(named_recalque_references(doc)['references'],[])

    def test_scan_limit_is_explicit_and_does_not_annotate(self):
        doc,_=self.make_doc();doc.modelspace().add_blockref('HIDRANTE DE RECALQUE',(8,8))
        with patch.dict(os.environ,{'VISAO_RECALQUE_REFERENCIAS_MAX_OBJETOS':'1'}):
            self.assertTrue(named_recalque_references(doc)['truncated'])
            rendered=[{'name':'a.png','png':b'image','provenance':{'rendered_bbox_dxf':[0,0,20,20]}}]
            self.assertEqual(annotate_recalque_views(doc,rendered,{'a.png'},TextEvidenceIndex.build(doc))['eligible_files'],[])
        with patch.dict(os.environ,{'VISAO_RECALQUE_REFERENCIAS_MAX_INSERTS':'0'}):
            with self.assertRaises(ValueError):named_recalque_references(doc)

    def test_endpoint_confirms_option_without_changing_png_or_creating_group(self):
        for enabled,existing in [(False,True),(True,True),(True,False)]:
            doc,_=self.make_doc()
            table=dict(score=1,keyword_count=1,text_count=1,text_height=1,bbox=dict(x_min=0,y_min=0,x_max=20,y_max=20),keywords=['RECALQUE'])
            rendered={'name':'base.png','png':b'image','bbox':(0,0,20,20),'score':1,'keyword_count':1,'keywords':[],
                      'provenance':{'rendered_bbox_dxf':[0,0,20,20]}}
            body=RenderFinalRequest(job_id='fixture',resultados={'HIDRANTES_MANGOTINHOS':[table] if existing else []},include_recalque_view_context=enabled)
            with patch('table_pipeline.router.load_parsed_dwg',return_value=ParsedDWG('alta','',1,1,1)),patch('table_pipeline.router.recover.readfile',return_value=(doc,None)),patch('table_pipeline.router.aggregate_and_render',return_value=([rendered],{'HIDRANTES_MANGOTINHOS':['base.png'] if existing else []})),patch('table_pipeline.router.cleanup_job'):
                response=asyncio.run(render_final_endpoint(body))
            with zipfile.ZipFile(io.BytesIO(response.body)) as zf:
                manifest=json.loads(zf.read('manifest.json'));self.assertEqual(zf.read('base.png'),b'image')
            if not enabled:self.assertNotIn('recalque_view_context',manifest)
            elif not existing:self.assertEqual(manifest['recalque_view_context']['status'],'NO_EXISTING_GROUP')
            else:self.assertEqual(manifest['recalque_view_context']['eligible_files'],['base.png'])
