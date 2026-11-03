"""Rastreio em WCS e isolamento da janela usada na imagem."""
import hashlib
import io
import json
import os
import unittest
import zipfile
from unittest.mock import patch

import ezdxf
from ezdxf.enums import TextEntityAlignment

from table_pipeline.pipeline import PipelineResult, Table, render_tables
from table_pipeline.proveniencia_textos import TextEvidenceIndex
from table_pipeline.router import _empacotar_zip


class TextProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.doc=ezdxf.new()

    def test_window_does_not_import_distant_legend_or_layout(self):
        self.doc.modelspace().add_text('HID',dxfattribs={'insert':(0,0),'height':1})
        self.doc.modelspace().add_text('HR LEGENDA',dxfattribs={'insert':(100,0),'height':1})
        self.doc.layouts.new('Folha').add_text('HR',dxfattribs={'insert':(0,0),'height':1})
        result=TextEvidenceIndex.build(self.doc).region([-5,-5,10,10])
        self.assertEqual([t['text'] for t in result['texts']],['HID'])
        self.assertEqual(result['coverage'],'UNKNOWN')

    def test_text_ocs_is_converted_to_world_coordinates(self):
        self.doc.modelspace().add_text('HR',dxfattribs={'insert':(10,0),'height':1,'extrusion':(0,0,-1)})
        node=TextEvidenceIndex.build(self.doc).texts[0]
        self.assertAlmostEqual(node['insert_wcs'][0],-10)
        self.assertLess(node['bbox_wcs'][2],0)

    def test_alignment_and_rotation_use_geometric_bounds(self):
        self.doc.modelspace().add_text('HIDRANTE',dxfattribs={'height':1,'rotation':90}).set_placement((10,10),align=TextEntityAlignment.RIGHT)
        node=TextEvidenceIndex.build(self.doc).texts[0]
        self.assertGreater(node['bbox_wcs'][3]-node['bbox_wcs'][1],node['bbox_wcs'][2]-node['bbox_wcs'][0])
        self.assertNotEqual(node['bbox_wcs'][0],node['insert_wcs'][0])

    def test_nested_mirrored_instances_keep_different_paths(self):
        inner=self.doc.blocks.new('inner')
        text=inner.add_text('HR',dxfattribs={'height':1})
        outer=self.doc.blocks.new('outer')
        outer.add_blockref('inner',(2,0))
        first=self.doc.modelspace().add_blockref('outer',(10,0),dxfattribs={'xscale':-2,'yscale':2})
        second=self.doc.modelspace().add_blockref('outer',(30,0))
        nodes=TextEvidenceIndex.build(self.doc).texts
        self.assertEqual(len(nodes),2)
        self.assertEqual(nodes[0]['source_path'][0],first.dxf.handle)
        self.assertEqual(nodes[1]['source_path'][0],second.dxf.handle)
        self.assertEqual(nodes[0]['source_handle'],text.dxf.handle)
        self.assertAlmostEqual(nodes[0]['insert_wcs'][0],6)
        self.assertAlmostEqual(nodes[1]['insert_wcs'][0],32)

    def test_attribute_and_mtext_inside_block_are_traceable(self):
        block=self.doc.blocks.new('tag')
        block.add_attdef('ID',(0,0),height=1)
        block.add_mtext('HIDRANTE\\PDE RECALQUE',dxfattribs={'insert':(0,3),'char_height':1})
        insert=self.doc.modelspace().add_blockref('tag',(20,0))
        insert.add_auto_attribs({'ID':'HR'})
        nodes=TextEvidenceIndex.build(self.doc).texts
        self.assertEqual({n['source_type'] for n in nodes},{'ATTRIB','MTEXT'})
        self.assertTrue(all(n['source_path'][0]==insert.dxf.handle for n in nodes))
        self.assertTrue(all(n['insert_wcs'][0]==20 for n in nodes))

    def test_hidden_parent_and_invisible_attribute_are_excluded(self):
        self.doc.layers.new('hidden',dxfattribs={'color':-7})
        block=self.doc.blocks.new('tag');block.add_text('HR',dxfattribs={'height':1})
        self.doc.modelspace().add_blockref('tag',(0,0),dxfattribs={'layer':'hidden'})
        self.doc.blocks.new('empty')
        insert=self.doc.modelspace().add_blockref('empty',(0,0))
        insert.add_attrib('ID','HR',(0,0),dxfattribs={'flags':1,'height':1})
        self.assertEqual(TextEvidenceIndex.build(self.doc).texts,[])

    def test_block_depth_limit_does_not_claim_complete_reading(self):
        inner=self.doc.blocks.new('inner');inner.add_text('HR',dxfattribs={'height':1})
        outer=self.doc.blocks.new('outer');outer.add_blockref('inner',(0,0))
        self.doc.modelspace().add_blockref('outer',(0,0))
        index=TextEvidenceIndex.build(self.doc,max_depth=1)
        self.assertEqual(index.texts,[])
        self.assertEqual(index.issues[0]['code'],'BLOCK_DEPTH_LIMIT')

    def test_partial_text_is_not_reported_as_fully_visible(self):
        self.doc.modelspace().add_text('HIDRANTE DE RECALQUE',dxfattribs={'height':1})
        result=TextEvidenceIndex.build(self.doc).region([0,-1,1,2])
        self.assertEqual(result['texts'][0]['clip_state'],'PARTIAL')

    def test_limits_are_explicit(self):
        for i in range(3):self.doc.modelspace().add_text('HR',dxfattribs={'insert':(i*5,0),'height':1})
        index=TextEvidenceIndex.build(self.doc,max_texts=2)
        self.assertTrue(index.truncated)
        region=index.region([-10,-10,30,30],max_texts=1)
        self.assertTrue(region['region_texts_truncated'])
        self.assertEqual(region['text_count'],2)
        self.assertEqual(len(region['texts']),1)

    def test_invalid_limits_fail(self):
        with self.assertRaises(ValueError):TextEvidenceIndex.build(self.doc,max_texts=0)
        with self.assertRaises(ValueError):TextEvidenceIndex.build(self.doc).region([0,0,0,0])

    def test_empty_blocks_also_have_an_instance_budget(self):
        self.doc.blocks.new('empty')
        self.doc.modelspace().add_blockref('empty',(0,0),dxfattribs={
            'row_count':1000,'column_count':1000,'row_spacing':1,'column_spacing':1})
        index=TextEvidenceIndex.build(self.doc,max_instances=2)
        self.assertTrue(index.truncated)
        self.assertEqual(index.issues[-1]['code'],'BLOCK_INSTANCE_LIMIT')

    def test_real_render_metadata_does_not_change_pixels_and_reaches_zip(self):
        self.doc.modelspace().add_text('HID',dxfattribs={'height':1})
        table=Table(bbox=(-1,-1,5,2),score=1,keyword_count=1,text_count=1,keywords=['HID'],text_height=1)
        result=PipelineResult(qualidade='alta',motivo='',text_height=1,cell=1,gap_cells=1,tables=[table])
        with patch.dict(os.environ,{'VISAO_TEXTO_PROVENIENCIA':'0','VISAO_REGIAO_RAIO_TH':'0','VISAO_RENDER_AGRUPADO':'0'}):
            old=render_tables(self.doc,result)
        with patch.dict(os.environ,{'VISAO_TEXTO_PROVENIENCIA':'1','VISAO_REGIAO_RAIO_TH':'0','VISAO_RENDER_AGRUPADO':'0'}):
            new=render_tables(self.doc,result)
        self.assertNotIn('provenance',old[0])
        self.assertEqual(old[0]['png'],new[0]['png'])
        meta=new[0]['provenance']
        self.assertEqual(meta['image_sha256'],hashlib.sha256(new[0]['png']).hexdigest())
        self.assertEqual(meta['rendered_bbox_dxf'],[-2.5,-2.5,6.5,3.5])
        self.assertEqual(meta['component_bbox_dxf'],[-1,-1,5,2])
        response=_empacotar_zip(result,new)
        with zipfile.ZipFile(io.BytesIO(response.body)) as archive:
            manifest=json.loads(archive.read('manifest.json'))
        self.assertEqual(manifest['tabelas'][0]['provenance'],meta)


if __name__=='__main__':unittest.main()
