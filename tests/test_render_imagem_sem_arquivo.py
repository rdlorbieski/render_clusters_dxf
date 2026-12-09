"""Regressão do 500 no /tables/render-final de 04/12/2026 (homologação).

A planta tinha uma IMAGE cujo arquivo de origem tinha nome vazio. Na política
padrão do ezdxf, o caminho vira '.', a abertura levanta IsADirectoryError e o
render do job inteiro cai, levando junto a etapa 3.
"""
import io
import tempfile
import unittest
from pathlib import Path

import ezdxf
from PIL import Image

from dxf_render import build_config, render_regions_grouped


def _doc_com_imagem(nome_arquivo: str):
    doc = ezdxf.new()
    msp = doc.modelspace()
    msp.add_line((10, 50), (90, 50))
    definicao = doc.add_image_def(filename=nome_arquivo, size_in_pixel=(100, 100))
    msp.add_image(definicao, insert=(20, 20), size_in_units=(30, 30))
    # Relido do disco, como o DXF convertido chega ao render.
    with tempfile.TemporaryDirectory() as pasta:
        caminho = Path(pasta) / "planta.dxf"
        doc.saveas(caminho)
        return ezdxf.readfile(caminho)


class ImagemRasterSemArquivoTest(unittest.TestCase):
    def _renderiza(self, nome_arquivo: str) -> bytes:
        doc = _doc_com_imagem(nome_arquivo)
        (png,) = render_regions_grouped(doc, [((0, 0, 100, 100), 200, build_config())])
        self.assertIsNotNone(png)
        return png

    def test_imagem_com_nome_vazio_nao_derruba_o_render(self):
        png = self._renderiza("")
        with Image.open(io.BytesIO(png)).convert("L") as imagem:
            # A linha do desenho continua no recorte.
            self.assertGreater(sum(imagem.histogram()[:128]), 0)

    def test_imagem_com_arquivo_inexistente_continua_renderizando(self):
        self._renderiza("logo_que_nao_existe.png")


if __name__ == "__main__":
    unittest.main()
