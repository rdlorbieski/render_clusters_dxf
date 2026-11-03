import unittest
import asyncio
import io
import json
import zipfile
from unittest.mock import patch

import ezdxf

from table_pipeline.contexto_reservatorio import reservoir_section_region, render_reservoir_sections
from table_pipeline.proveniencia_textos import TextEvidenceIndex, render_provenance
from table_pipeline.parsed_dwg import ParsedDWG
from table_pipeline.router import RenderFinalRequest, render_final_endpoint
from table_pipeline.pipeline import PipelineResult, Table, render_tables


class ReservoirSectionTests(unittest.TestCase):
    def build(self):
        doc=ezdxf.new();m=doc.modelspace()
        m.add_text('RESERVA INCENDIO 8,02 M3',dxfattribs={'insert':(1,4),'height':.2})
        m.add_text('CORTE B-B',dxfattribs={'insert':(1,-2),'height':1})
        return doc,TextEvidenceIndex.build(doc)

    def test_only_untitled_reservoir_volume_can_expand(self):
        doc,index=self.build()
        region,audit=reservoir_section_region(index,[0,0,10,10],lambda _:2)
        self.assertLess(region[1],0);self.assertEqual(audit['status'],'CONTEXT_RECOVERED')
        doc.modelspace().add_text('PLANTA',dxfattribs={'insert':(1,6),'height':.2})
        region,audit=reservoir_section_region(TextEvidenceIndex.build(doc),[0,0,10,10],lambda _:2)
        self.assertEqual(region,(0,0,10,10));self.assertEqual(audit['status'],'EXISTING_TITLE')

    def test_no_volume_or_incomplete_source_preserves_region(self):
        doc,index=self.build();index.truncated=True
        self.assertEqual(reservoir_section_region(index,[0,0,10,10],lambda _:2)[0],(0,0,10,10))
        doc=ezdxf.new();doc.modelspace().add_text('HIDRANTE',dxfattribs={'height':1})
        self.assertEqual(reservoir_section_region(TextEvidenceIndex.build(doc),[-1,-1,10,10],lambda _:2)[1]['status'],'NO_RESERVOIR_VOLUME')

    def test_render_preserves_original_and_excludes_other_group_sources(self):
        doc,index=self.build()
        source={'name':'base.png','png':b'old','bbox':(0,0,10,10),'score':1,'keywords':['RESERVA'],
                'provenance':render_provenance(index,[0,0,10,10],b'old',[0,0,10,10])}
        with patch('table_pipeline.pipeline._render_um',return_value=b'new'):
            extra,report=render_reservoir_sections(doc,[source],{'base.png'},index)
        self.assertEqual(source['png'],b'old');self.assertEqual(len(extra),1)
        self.assertEqual(extra[0]['provenance']['reservoir_section_context']['source_file'],'base.png')
        self.assertEqual(report['version'],1)
        self.assertEqual(render_reservoir_sections(doc,[source],set(),index)[0],[])

    def test_render_failure_keeps_original(self):
        doc,index=self.build()
        source={'name':'base.png','png':b'old','bbox':(0,0,10,10),'score':1,'keywords':[],
                'provenance':render_provenance(index,[0,0,10,10],b'old',[0,0,10,10])}
        with patch('table_pipeline.pipeline._render_um',return_value=None):
            extra,report=render_reservoir_sections(doc,[source],{'base.png'},index)
        self.assertEqual(extra,[]);self.assertEqual(report['attempts'][0]['status'],'RENDER_FAILED')

    def test_shared_text_index_preserves_base_png(self):
        doc,index=self.build()
        result=PipelineResult('media','', [Table((0,0,10,10),1,1,1,[],1)],1,1,1)
        with patch('table_pipeline.pipeline._render_um',return_value=b'unchanged'):
            before=render_tables(doc,result)
            after=render_tables(doc,result,text_index=index)
        self.assertEqual(before[0]['png'],after[0]['png'])
        self.assertEqual(before[0]['bbox'],after[0]['bbox'])
        self.assertIn('provenance',after[0])

    def test_endpoint_routes_extra_only_to_existing_hydrants_group(self):
        doc,index=self.build()
        table=dict(score=1,keyword_count=1,text_count=1,text_height=1,bbox=dict(x_min=0,y_min=0,x_max=1,y_max=1),keywords=['RESERVA'])
        base=dict(name='base.png',png=b'old',bbox=(0,0,1,1),score=1,keyword_count=1,keywords=[])
        extra={**base,'name':'context.png','png':b'new'}
        for enabled in [False,True]:
            body=RenderFinalRequest(job_id='fixture',resultados={'HIDRANTES_MANGOTINHOS':[table],'_GENERICO_GERAL':[table]},include_reservoir_section_context=enabled)
            with patch('table_pipeline.router.load_parsed_dwg',return_value=ParsedDWG('alta','',1,1,1)),patch('table_pipeline.router.recover.readfile',return_value=(doc,None)),patch('table_pipeline.router.aggregate_and_render',return_value=([dict(base)],{'HIDRANTES_MANGOTINHOS':['base.png'],'_GENERICO_GERAL':['base.png']})),patch('table_pipeline.router.cleanup_job'),patch('table_pipeline.contexto_reservatorio.render_reservoir_sections',return_value=([extra],{'version':1,'status':'COMPLETED'})) as render:
                response=asyncio.run(render_final_endpoint(body))
            with zipfile.ZipFile(io.BytesIO(response.body)) as archive:
                manifest=json.loads(archive.read('manifest.json'))
                self.assertEqual(archive.read('base.png'),b'old')
            self.assertEqual([t['file'] for t in manifest['regras']['_GENERICO_GERAL']],['base.png'])
            self.assertEqual(render.call_count,int(enabled))
            self.assertEqual(len(manifest['regras']['HIDRANTES_MANGOTINHOS']),1+int(enabled))
