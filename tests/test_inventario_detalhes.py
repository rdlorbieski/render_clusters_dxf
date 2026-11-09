"""Títulos e referências não viram prova automática de detalhe construído."""
import unittest
import os
from unittest.mock import patch
import ezdxf

from table_pipeline.geometry import TextBox
from table_pipeline.inventario_areas import normalize_cad_text
from table_pipeline.inventario_detalhes import detail_inventory
from table_pipeline.inventario_areas import build_inventory
from table_pipeline.parsed_dwg import ParsedDWG


def box(text, x=0, y=0, handle="A", space="Model", parent="B"):
    return TextBox(x,y,x+40,y+1.4,text,height=1,source_handle=handle,
                   space=space,source_path=[parent,handle])


class DetailInventoryTest(unittest.TestCase):
    def index(self, boxes, **kwargs):
        return detail_inventory(boxes, normalize_cad_text, **kwargs)

    def test_titulo_literal_preserva_origem_sem_aprovar(self):
        value=self.index([box('DETALHE CONSTRUTIVO DO CORRIMÃO')])['candidates'][0]
        self.assertEqual(value['target_rules'],['SE_03'])
        self.assertEqual(value['source_path'],['B','A'])
        self.assertEqual(value['kind'],'DETAIL_TITLE')
        self.assertEqual(value['drawing_identity'],'UNKNOWN')
        self.assertEqual(value['coverage'],'UNKNOWN')

    def test_titulo_generico_adquire_elemento_da_legenda_local(self):
        values=self.index([box('DETALHE 03'),box('GUARDA-CORPO E CORRIMÃO EM RAMPA',y=-2,handle='C')])
        value=values['candidates'][0]
        self.assertEqual(value['target_rules'],['SE_03','SE_04'])
        self.assertEqual(value['explicit_target_rules'],[])
        self.assertEqual(len(value['caption_sources']),1)

    def test_chamada_liga_codigo_sem_confundir_com_titulo(self):
        values=self.index([box('GUARDA-CORPO E CORRIMÃO VER DETALHE 03',y=100),
            box('DETALHE 03',handle='C'),box('GUARDA-CORPO E CORRIMÃO EM RAMPA',y=-2,handle='D')])
        ref=values['candidates'][0]
        self.assertEqual(ref['kind'],'DETAIL_REFERENCE')
        self.assertEqual(ref['link_state'],'UNIQUE_CODE_CANDIDATE')
        self.assertEqual(len(ref['reference_links']),1)

    def test_multiplas_instancias_continuam_ambiguas(self):
        values=self.index([box('CORRIMÃO VER DETALHE 01',y=100),
            box('DETALHE 01 CORRIMÃO',handle='C'),
            box('DETALHE 01 CORRIMÃO',x=100,handle='C',parent='OTHER')])
        self.assertEqual(values['candidates'][0]['link_state'],'AMBIGUOUS')
        self.assertEqual(len(values['candidates'][0]['reference_links']),2)

    def test_outro_espaco_ou_bloco_nao_contamina_legenda(self):
        for neighbor in [box('CORRIMÃO',y=-2,space='Layout1'),box('CORRIMÃO',y=-2,parent='OTHER')]:
            with self.subTest(neighbor=neighbor):
                title=self.index([box('DETALHE 01'),neighbor])['candidates'][0]
                self.assertEqual(title['target_rules'],[])

    def test_nota_geral_e_fim_de_paragrafo_nao_sao_titulos(self):
        self.assertEqual(self.index([box('OS CORRIMÃOS DEVEM POSSUIR DETALHE COMPLETO'),
                                    box('DETALHE).'),box('CORRIMÃO',y=-2)])['candidates'],[])

    def test_plural_sem_codigo_nao_inventa_identificador_s(self):
        self.assertEqual(self.index([box('DETALHES')])['candidates'], [])
        candidate = self.index([box('DETALHES DO CORRIMÃO')])['candidates'][0]
        self.assertIsNone(candidate['code'])
        self.assertEqual(candidate['target_rules'], ['SE_03'])

    def test_limite_deduplica_e_informa_truncamento(self):
        a=box('DETALHE DO DEGRAU')
        self.assertEqual(len(self.index([a,a])['candidates']),1)
        self.assertTrue(self.index([a],max_candidates=1)['truncated'])
        with self.assertRaises(ValueError):self.index([a],max_candidates=0)

    def test_fonte_ausente_nao_vira_candidato(self):
        value=box('DETALHE DO DEGRAU');value.source_handle=None
        self.assertEqual(self.index([value])['candidates'],[])

    def test_opcao_soma_campo_sem_alterar_inventario_anterior(self):
        doc=ezdxf.new();entity=doc.modelspace().add_text('DETALHE DO DEGRAU')
        parsed=ParsedDWG('media','',1,1,2,text_boxes=[box('DETALHE DO DEGRAU',handle=entity.dxf.handle)])
        with patch.dict(os.environ,{'VISAO_INVENTARIO_DETALHES':'0'}):before=build_inventory(doc,parsed)
        with patch.dict(os.environ,{'VISAO_INVENTARIO_DETALHES':'1'}):after=build_inventory(doc,parsed)
        self.assertNotIn('detail_inventory',before)
        self.assertEqual(after.pop('detail_inventory')['candidates'][0]['target_rules'],['SE_02'])
        self.assertEqual(before,after)
