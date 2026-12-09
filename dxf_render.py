"""
dxf_render.py
═════════════════════════════════════════════════════════════════════════════
Biblioteca para extração e renderização de regiões de arquivos DXF como
imagens PNG em alta qualidade.

Resolve três problemas técnicos comuns ao usar o backend matplotlib do
`ezdxf.addons.drawing`:

  1. **Cor 7 ("by-layer" branco)**: em DXFs autorados no AutoCAD com
     fundo escuro, ~80–95% das entidades têm cor efetiva branca ou
     próxima de branca. Sem inversão, elas ficam invisíveis em fundo
     branco. → Detectado e corrigido automaticamente via amostragem.

  2. **`set_xlim`/`set_ylim` antes do `draw_layout` é sobrescrito** por
     `finalize=True` (que chama `autoscale_view`). → Sempre usar
     `draw_entities` e definir os limites DEPOIS.

  3. **Performance em arquivos grandes**: iterar 70k+ entidades é caro.
     → Pré-filtra por bounding box (via `ezdxf.bbox`, que entende blocos,
     splines, hatches etc.) antes de renderizar.

Função pública principal:
    render_region(doc, cx, cy, side, output_path, ...)

Funções auxiliares de alto nível:
    collect_text_positions(msp)         — extrai (x, y, texto) de TEXT/MTEXT
    find_top_clusters(positions, n, side) — top-N regiões com mais texto
    analyze_dxf(doc)                    — caracterização do arquivo
    auto_detect_color_policy(doc)       — escolhe COLOR vs COLOR_SWAP_BW
    suggest_region_size(doc)            — TAMANHO razoável dado o bbox
═════════════════════════════════════════════════════════════════════════════
"""

from __future__ import annotations

import random
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, NamedTuple

import matplotlib.pyplot as plt
from matplotlib.axes import Axes as _MplAxes
from matplotlib.figure import Figure as _MplFigure
from matplotlib.lines import Line2D as _MplLine
from matplotlib.patches import PathPatch as _MplPathPatch

import ezdxf
from ezdxf import bbox
from ezdxf.addons.drawing import RenderContext, Frontend
from ezdxf.addons.drawing.matplotlib import MatplotlibBackend
from ezdxf.addons.drawing.config import (
    Configuration, BackgroundPolicy, ColorPolicy,
    LineweightPolicy, TextPolicy, HatchPolicy, ImagePolicy,
)


# LEADER é excluído porque entidades LEADER corrompidas geram virtual entities
# enormes que destroem a render. O conteúdo real está em INSERT e TEXT.
_FILL_ENTITY_TYPES: frozenset[str] = frozenset({"HATCH", "MPOLYGON", "WIPEOUT", "LEADER"})


def _no_fill_filter(entity) -> bool:
    """Retorna False para entidades de preenchimento — pula na renderização."""
    return entity.dxftype() not in _FILL_ENTITY_TYPES


class _FixedViewportAxes(_MplAxes):
    """Reutiliza artistas estáticos entre recortes com janela explícita."""

    def _update_patch_limits(self, patch):
        # Os extremos das curvas são caros e não determinam a janela deste render.
        self._crop_bounds = None

    def _update_line_limits(self, line):
        # A janela vem de set_xlim/set_ylim, inclusive para linhas fora do recorte.
        self._crop_bounds = None

    def _artist_crop_bounds(self, artist):
        """Usa o casco dos pontos de controle; estilos desconhecidos ficam visíveis."""
        import numpy as np

        unknown = (float('nan'),) * 4 + (0.0,)
        if (not artist.get_clip_on() or artist.get_path_effects()
                or artist.get_agg_filter() is not None or artist.get_sketch_params() is not None):
            return unknown
        if type(artist) is _MplPathPatch:
            if (not artist.get_fill() or artist.get_linewidth() != 0
                    or artist.get_data_transform() is not self.transData
                    or not artist.get_patch_transform().is_affine):
                return unknown
            vertices = artist.get_patch_transform().transform(artist.get_path().vertices)
            padding = 0.0
        elif type(artist) is _MplLine:
            marker = artist.get_marker()
            if (artist.get_transform() is not self.transData
                    or not (marker is None or isinstance(marker, str) and marker in ('None', '', ' '))):
                return unknown
            vertices = artist.get_path().vertices
            # Segmentos de dois pontos não têm junções que ampliem o traço.
            if len(vertices) != 2:
                return unknown
            padding = 2 * artist.get_linewidth()
        else:
            return unknown
        if (len(vertices) == 0 or not np.isfinite(vertices).all()
                or not np.isfinite(padding) or padding < 0):
            return unknown
        lower = vertices.min(axis=0)
        upper = vertices.max(axis=0)
        return (lower[0], lower[1], upper[0], upper[1], padding)

    def _children_in_crop(self, renderer):
        import numpy as np

        if not self.transData.is_affine:
            return self._children
        bounds = getattr(self, '_crop_bounds', None)
        if bounds is None or len(bounds) != len(self._children):
            # A geometria dos artistas é imutável durante o render deste grupo.
            bounds = np.asarray([self._artist_crop_bounds(a) for a in self._children],
                                dtype=float).reshape((-1, 5))
            self._crop_bounds = bounds
        self.apply_aspect()
        xmin, xmax = sorted(self.get_xlim())
        ymin, ymax = sorted(self.get_ylim())
        if self.bbox.width <= 0 or self.bbox.height <= 0:
            return self._children
        units_per_pixel = max((xmax - xmin) / self.bbox.width,
                              (ymax - ymin) / self.bbox.height)
        # Folga em pixels protege antialiasing, snap e as pontas dos segmentos.
        margin = (2 + renderer.points_to_pixels(1) * bounds[:, 4]) * units_per_pixel
        outside = ((bounds[:, 2] < xmin - margin) | (bounds[:, 0] > xmax + margin)
                   | (bounds[:, 3] < ymin - margin) | (bounds[:, 1] > ymax + margin))
        return [self._children[index] for index in np.flatnonzero(~outside)]

    def draw(self, renderer):
        children = self._children
        self._children = self._children_in_crop(renderer)
        try:
            return super().draw(renderer)
        finally:
            # O próximo recorte pode precisar dos artistas que este não exibe.
            self._children = children


# ═════════════════════════════════════════════════════════════════════════════
# Tipos e estruturas
# ═════════════════════════════════════════════════════════════════════════════


class TextPos(NamedTuple):
    """Posição e conteúdo de uma entidade TEXT ou MTEXT.

    Attributes:
        x: Coordenada X do ponto de inserção (`entity.dxf.insert.x`).
        y: Coordenada Y do ponto de inserção.
        text: Conteúdo textual cru (pode conter códigos MTEXT como
            ``\\P``, ``\\C0;``, ``\\pxsm1;`` etc.).
    """
    x: float
    y: float
    text: str


@dataclass
class Cluster:
    """Um cluster (região) de textos contíguos.

    Attributes:
        cx: Coordenada X do centro da janela (centroide dos textos).
        cy: Coordenada Y do centro da janela.
        side: Lado da janela usada na detecção (em unidades DXF).
        members: Textos contidos no cluster.
    """
    cx: float
    cy: float
    side: float
    members: list[TextPos] = field(default_factory=list)

    @property
    def count(self) -> int:
        """Número de textos no cluster."""
        return len(self.members)

    @property
    def region(self) -> tuple[float, float, float, float]:
        """Bounds da janela usada na detecção: ``(xmin, ymin, xmax, ymax)``."""
        h = self.side / 2.0
        return (self.cx - h, self.cy - h, self.cx + h, self.cy + h)

    def render_bounds(
        self,
        margin: float = 0.30,
        min_side: float = 0.0,
    ) -> tuple[float, float, float, float, float, float]:
        """Calcula bounds quadrados ideais para renderizar este cluster.

        Em vez de usar ``side`` fixo, computa o bbox real dos pontos de
        inserção dos textos e adiciona margem. Isso garante que:
          • Janelas pequenas não cortem textos longos (texto estende
            à direita do insert point).
          • Janelas grandes não desperdicem espaço com vazio.

        O resultado é forçado a quadrado (lado = maior dimensão).

        Args:
            margin: Fração do lado a adicionar como margem
                (0.30 = 30% extra em cada direção).
            min_side: Lado mínimo permitido (em unidades DXF). Evita
                que clusters de 1-2 textos virem janelas minúsculas.

        Returns:
            Tupla ``(cx, cy, side, xmin, ymin, xmax, ymax)`` — centro,
            lado e bounds da janela de renderização.
        """
        if not self.members:
            return (self.cx, self.cy, self.side,
                    *self.region)

        xs = [p.x for p in self.members]
        ys = [p.y for p in self.members]
        xmin, xmax = min(xs), max(xs)
        ymin, ymax = min(ys), max(ys)
        dx, dy = xmax - xmin, ymax - ymin
        base = max(dx, dy, min_side)
        side = base * (1.0 + 2 * margin)
        cx = (xmin + xmax) / 2.0
        cy = (ymin + ymax) / 2.0
        h = side / 2.0
        return (cx, cy, side, cx - h, cy - h, cx + h, cy + h)


@dataclass
class DXFInfo:
    """Resumo das características de um arquivo DXF.

    Attributes:
        version: Versão do formato (ex.: ``"AC1032"``).
        units: Código ``$INSUNITS`` (4 = mm, 6 = m, 1 = in, ...).
        units_name: Nome humano do código de unidades.
        extents: Bounding box ``(xmin, ymin, xmax, ymax)`` do modelspace.
        size: Lado característico ``sqrt(dx * dy)`` em unidades DXF.
        n_entities: Total de entidades no modelspace.
        n_texts: Total de TEXT + MTEXT.
        pct_bright: Porcentagem de entidades cuja cor efetiva é clara
            (brightness > 200) — usada para decidir se inverter b/w.
    """
    version: str
    units: int
    units_name: str
    extents: tuple[float, float, float, float] | None
    size: float
    n_entities: int
    n_texts: int
    pct_bright: float


# ═════════════════════════════════════════════════════════════════════════════
# Coleta e clusterização de textos
# ═════════════════════════════════════════════════════════════════════════════


def find_dominant_text_layer(msp) -> str | None:
    """Retorna o nome da layer com mais entidades TEXT/MTEXT."""
    counts: dict[str, int] = {}
    for e in msp:
        if e.dxftype() in ("TEXT", "MTEXT"):
            layer = e.dxf.get("layer", "0")
            counts[layer] = counts.get(layer, 0) + 1
    return max(counts, key=counts.get) if counts else None


def collect_text_positions(msp, layer: str | None = None) -> list[TextPos]:
    """Extrai posições e conteúdos de todas as entidades TEXT/MTEXT.

    Itera o modelspace e coleta o ponto de inserção e o texto cru de cada
    entidade TEXT ou MTEXT que contenha conteúdo não-vazio. Entidades
    sem ``insert`` válido ou sem texto são ignoradas silenciosamente.

    Args:
        msp: Modelspace do DXF (resultado de ``doc.modelspace()``).
        layer: Se fornecido, filtra apenas entidades desta layer.

    Returns:
        Lista de :class:`TextPos`. Vazia se o DXF não tiver textos.

    Notes:
        O texto retornado é cru — inclui códigos de formatação MTEXT
        (``\\P``, ``\\pxsm1;``, ``\\C0;`` etc.). Para preview legível,
        use :func:`clean_mtext_preview`.
    """
    out: list[TextPos] = []
    for e in msp:
        et = e.dxftype()
        if et not in ("TEXT", "MTEXT"):
            continue
        if layer is not None and e.dxf.get("layer", "0") != layer:
            continue
        try:
            p = e.dxf.insert
            txt = e.dxf.text if et == "TEXT" else getattr(e.dxf, "text", "")
            if txt and txt.strip():
                out.append(TextPos(p.x, p.y, txt))
        except Exception:
            pass
    return out


def clean_mtext_preview(text: str, max_len: int = 60) -> str:
    """Remove códigos comuns de formatação MTEXT para exibição em log/console.

    Não é um parser completo — só remove os códigos mais frequentes para
    melhorar legibilidade em previews. O render real (via `ezdxf`) trata
    todos corretamente.

    Args:
        text: Texto cru, possivelmente com códigos MTEXT.
        max_len: Limite de caracteres no preview.

    Returns:
        Texto limpo, truncado em ``max_len`` caracteres.
    """
    cleaned = (text
               .replace("\\P", " | ")
               .replace("\\pxsm1;", "")
               .replace("\\pxqc;", "")
               .replace("{\\C0;", "")
               .replace("{\\W0.9;", "")
               .replace("}", "")
               .strip())
    return cleaned[:max_len]


def find_top_clusters(
    positions: list[TextPos],
    n_clusters: int,
    side: float,
) -> list[Cluster]:
    """Acha as N janelas quadradas mais densas em texto (greedy NMS).

    Algoritmo: para cada candidato, conta quantos textos caem na janela
    ``side × side`` centrada nele. Pega a melhor janela, recentra no
    centroide, registra como cluster, remove esses textos da pool e
    repete N vezes. Clusters retornados são disjuntos por construção.

    Complexidade: O(N² · k), com N = nº de textos e k = ``n_clusters``.
    Para N ≤ ~5k e k pequeno (≤ 10), roda em poucos segundos.

    Args:
        positions: Lista de :class:`TextPos` (saída de
            :func:`collect_text_positions`).
        n_clusters: Quantos clusters retornar. Se houver menos textos que
            isso suporta, retorna menos.
        side: Lado da janela quadrada (em unidades DXF).

    Returns:
        Lista de :class:`Cluster`, ordenada por densidade decrescente.

    Example:
        >>> textos = collect_text_positions(doc.modelspace())
        >>> clusters = find_top_clusters(textos, n_clusters=3, side=2000)
        >>> for c in clusters:
        ...     print(c.cx, c.cy, c.count)
    """
    half = side / 2.0
    remaining = list(positions)
    clusters: list[Cluster] = []

    for _ in range(n_clusters):
        if not remaining:
            break

        # Para cada ponto, conta textos na janela centrada nele
        best_count = 0
        best_window: list[TextPos] = []
        for tp in remaining:
            window = [
                p for p in remaining
                if abs(p.x - tp.x) <= half and abs(p.y - tp.y) <= half
            ]
            if len(window) > best_count:
                best_count = len(window)
                best_window = window

        if not best_window:
            break

        # Recentra no centroide (janela mais simétrica visualmente)
        wx = sum(p.x for p in best_window) / len(best_window)
        wy = sum(p.y for p in best_window) / len(best_window)
        final = [p for p in remaining
                 if abs(p.x - wx) <= half and abs(p.y - wy) <= half]

        clusters.append(Cluster(cx=wx, cy=wy, side=side, members=final))

        # Remove textos cobertos para garantir disjunção
        used = {(p.x, p.y) for p in final}
        remaining = [p for p in remaining if (p.x, p.y) not in used]

    return clusters


# ═════════════════════════════════════════════════════════════════════════════
# Filtragem de entidades por bbox
# ═════════════════════════════════════════════════════════════════════════════


_EXCLUDE_TYPES_DEFAULT: frozenset[str] = frozenset({"HATCH", "WIPEOUT", "LEADER"})


class RegionEntityIndex:
    """Reutiliza as mesmas bboxes ao consultar várias regiões de um render.

    Preserva a ordem das entidades e a inclusão conservadora de entidades cuja
    bbox é desconhecida. Só vale enquanto o documento permanecer sem mutações.
    """

    def __init__(self, msp, *, cache=None):
        import numpy as np

        self.entities = []
        bounds = []
        cache = cache if cache is not None else bbox.Cache()
        for entity in msp:
            if entity.dxftype() in _EXCLUDE_TYPES_DEFAULT:
                continue
            coordinates = (float('nan'),) * 4
            try:
                box = bbox.extents([entity], fast=True, cache=cache)
                if box.has_data:
                    coordinates = (box.extmin.x, box.extmin.y, box.extmax.x, box.extmax.y)
            except Exception:
                # Mesmo contrato do filtro anterior: falha de bbox não apaga
                # uma entidade que ainda pode contribuir com o desenho.
                pass
            self.entities.append(entity)
            bounds.append(coordinates)
        self.bounds = np.asarray(bounds, dtype=float).reshape((-1, 4))

    def _mask(self, region):
        xmin, ymin, xmax, ymax = region
        b = self.bounds
        # A negação mantém a semântica anterior inclusive para bboxes com NaN.
        return ~((b[:, 2] < xmin) | (b[:, 0] > xmax)
                 | (b[:, 3] < ymin) | (b[:, 1] > ymax))

    def select(self, region):
        import numpy as np

        return [self.entities[index] for index in np.flatnonzero(self._mask(region))]

    def count(self, region):
        import numpy as np

        return int(np.count_nonzero(self._mask(region)))


def filter_entities_by_bbox(
    msp,
    region: tuple[float, float, float, float],
    layer: str | None = None,
    cache: "bbox.Cache | None" = None,
    exclude_types: frozenset[str] | None = None,
):
    """Retorna apenas as entidades cuja bbox intersecta a região.

    Usa ``ezdxf.bbox.extents(..., fast=True)``, que conhece *todos* os
    tipos DXF (INSERT, BLOCK, SPLINE, HATCH, DIMENSION, LEADER, etc.) e
    resolve recursivamente blocos aninhados. Entidades sem bbox calculável
    (raro — ex.: proxy graphics) são incluídas por segurança.

    A flag ``fast=True`` usa heurísticas em vez de cálculos exatos
    (especialmente em splines e curvas), trocando precisão por velocidade.
    Para o uso de filtragem prévia isso é suficiente: o backend
    matplotlib clipa novamente depois.

    Args:
        msp: Modelspace do DXF.
        region: ``(xmin, ymin, xmax, ymax)`` em unidades DXF.
        layer: Se fornecido, inclui apenas entidades desta layer.
        cache: ``bbox.Cache`` compartilhado entre chamadas do mesmo arquivo.
            Se None, cria um cache local descartável. Passar o mesmo cache
            entre múltiplos renders do mesmo DXF evita recalcular bbox de
            blocos repetidos (INSERTs) — principal ganho de performance.
        exclude_types: Tipos de entidade DXF a ignorar. Se None, usa
            _EXCLUDE_TYPES_DEFAULT (HATCH e WIPEOUT), que são preenchimentos
            que raramente contribuem com informação útil em análise PSCIP e
            frequentemente cobrem o conteúdo real. Passe frozenset() para
            incluir todos os tipos.

    Returns:
        Lista de entidades DXF cuja bounding box intersecta ``region``.

    Performance:
        70.000 entidades → ~6s. Cache interno acelera bbox de blocos
        repetidos (INSERTs). Reutilizar o cache entre chamadas reduz esse
        custo para a primeira chamada apenas.
    """
    _excl = _EXCLUDE_TYPES_DEFAULT if exclude_types is None else exclude_types
    xmin, ymin, xmax, ymax = region
    _cache = cache if cache is not None else bbox.Cache()
    keep = []
    for e in msp:
        if e.dxftype() in _excl:
            continue
        if layer is not None and e.dxf.get("layer", "0") != layer:
            continue
        try:
            b = bbox.extents([e], fast=True, cache=_cache)
            if b.has_data:
                mn, mx = b.extmin, b.extmax
                if not (mx.x < xmin or mn.x > xmax or
                        mx.y < ymin or mn.y > ymax):
                    keep.append(e)
            else:
                keep.append(e)  # sem bbox → mantém por segurança
        except Exception:
            keep.append(e)
    return keep


# ═════════════════════════════════════════════════════════════════════════════
# Auto-detecção
# ═════════════════════════════════════════════════════════════════════════════


_UNIT_NAMES = {
    0: "adimensional", 1: "polegadas", 2: "pés", 3: "milhas",
    4: "milímetros", 5: "centímetros", 6: "metros", 7: "quilômetros",
}


def analyze_dxf(doc, sample_size: int = 2000) -> DXFInfo:
    """Caracteriza um DXF: versão, unidades, extensão, densidade de cores.

    Usa amostragem aleatória (seed fixa para reprodutibilidade) para
    estimar a proporção de cores claras. O ``RenderContext`` resolve
    BYLAYER/BYBLOCK até a cor RGB final.

    Args:
        doc: Documento DXF (``ezdxf.recover.readfile(...)[0]``).
        sample_size: Tamanho da amostra para cálculo de ``pct_bright``.
            Aumentar dá mais precisão e custa mais tempo.

    Returns:
        :class:`DXFInfo` populado.

    Notes:
        Brightness = média (R+G+B)/3. Limite de 200 escolhido
        empiricamente: separa bem branco/cinza-claro de cores médias.
    """
    msp = doc.modelspace()

    # Extensão
    try:
        b = bbox.extents(msp, fast=True)
        if b.has_data:
            ext = (b.extmin.x, b.extmin.y, b.extmax.x, b.extmax.y)
            dx = ext[2] - ext[0]
            dy = ext[3] - ext[1]
            size = (dx * dy) ** 0.5
        else:
            ext, size = None, 0.0
    except Exception:
        ext, size = None, 0.0

    # Contagens básicas
    n_entities = len(msp)
    n_texts = sum(1 for e in msp if e.dxftype() in ("TEXT", "MTEXT"))

    # Amostragem de cor efetiva
    ctx = RenderContext(doc)
    all_ents = list(msp)
    random.seed(42)
    sample = random.sample(all_ents, min(sample_size, len(all_ents))) \
        if all_ents else []

    bright = total = 0
    for e in sample:
        try:
            props = ctx.resolve_all(e)
            c = props.color  # "#RRGGBB" ou "#RRGGBBAA"
            r = int(c[1:3], 16); g = int(c[3:5], 16); b_ = int(c[5:7], 16)
            if (r + g + b_) / 3 > 200:
                bright += 1
            total += 1
        except Exception:
            pass

    pct_bright = (100.0 * bright / total) if total else 0.0
    units = doc.header.get("$INSUNITS", 0)

    return DXFInfo(
        version=doc.dxfversion,
        units=units,
        units_name=_UNIT_NAMES.get(units, "?"),
        extents=ext,
        size=size,
        n_entities=n_entities,
        n_texts=n_texts,
        pct_bright=pct_bright,
    )


def auto_detect_color_policy(
    info: DXFInfo,
    threshold_pct: float = 50.0,
) -> ColorPolicy:
    """Escolhe automaticamente entre ``COLOR`` e ``COLOR_SWAP_BW``.

    Se a maioria das entidades tem cor efetiva clara, o autor presumiu
    fundo escuro do AutoCAD → precisa swap para visibilidade em fundo
    branco. Caso contrário, usa cores como estão.

    Args:
        info: Resultado de :func:`analyze_dxf`.
        threshold_pct: Acima desta % de entidades claras, ativa SWAP_BW.
            Default 50% é conservador; reduza para casos limítrofes.

    Returns:
        ``ColorPolicy.COLOR_SWAP_BW`` ou ``ColorPolicy.COLOR``.

    Notes:
        ``COLOR_SWAP_BW`` preserva todas as cores ACI específicas (vermelho,
        verde, azul…). Só preto↔branco são trocados, então labels coloridos
        ficam intactos.
    """
    return (ColorPolicy.COLOR_SWAP_BW
            if info.pct_bright > threshold_pct
            else ColorPolicy.COLOR)


def suggest_region_size(info: DXFInfo, target_windows: int = 10) -> float:
    """Sugere um TAMANHO razoável dado o bbox global.

    Heurística: ``sqrt(dx * dy) / target_windows``. Para um terreno de
    26 × 12 km, com ``target_windows=10``, sugere ~1820 m — escala
    apropriada pra ler texto técnico. Mais janelas = mais zoom in.

    Args:
        info: Resultado de :func:`analyze_dxf`.
        target_windows: Quantos "lados de janela" cabem na diagonal
            característica do desenho. ~6–10 funciona bem para a maioria
            dos casos. Para uma vista geral do desenho inteiro use 1.

    Returns:
        Tamanho sugerido em unidades DXF (float). Retorna 1000.0 se não
        houver extents válidos.

    Notes:
        Para **clusters de texto**, prefira usar ``Cluster.render_bounds()``,
        que dimensiona cada janela pelo bbox real dos seus membros — mais
        robusto do que um TAMANHO fixo global.
    """
    if info.extents is None:
        return 1000.0
    dx = info.extents[2] - info.extents[0]
    dy = info.extents[3] - info.extents[1]
    return (dx * dy) ** 0.5 / target_windows


def suggest_lineweight(side: float, dpi: int) -> float:
    """Sugere ``min_lineweight`` (em pt) pra garantir linhas visíveis.

    Em rendering técnico, queremos linhas com >= 0.7 px no PNG final.
    O cálculo: pixels_per_pt = dpi / 72. Então 1 pt → ``dpi/72`` px.
    Para >= 0.7 px, ``min_lw_pt = 0.7 * 72 / dpi``.

    Args:
        side: Lado da região em unidades DXF (não usado diretamente,
            mantido para futuras extensões dependentes de escala).
        dpi: Resolução de saída.

    Returns:
        Espessura mínima em pontos tipográficos (input de
        ``Configuration.min_lineweight``).
    """
    return max(0.15, 0.7 * 72.0 / dpi)


# ═════════════════════════════════════════════════════════════════════════════
# Renderização
# ═════════════════════════════════════════════════════════════════════════════


def build_config(
    color_policy: ColorPolicy = ColorPolicy.COLOR_SWAP_BW,
    bg_color: str = "#ffffff",
    min_lineweight: float = 0.25,
    lineweight_scaling: float = 1.0,
) -> Configuration:
    """Monta a ``Configuration`` do renderizador ezdxf.

    Args:
        color_policy: Política de cor — use
            :func:`auto_detect_color_policy` para escolher automaticamente.
        bg_color: Cor de fundo em hex (``"#ffffff"`` default).
        min_lineweight: Espessura mínima em pt — use
            :func:`suggest_lineweight` para valor automático.
        lineweight_scaling: Multiplicador global de espessura.

    Returns:
        :class:`Configuration` pronta para passar ao ``Frontend``.

    Notes:
        HATCH é ignorado (``HatchPolicy.IGNORE``). Hachuras são preenchimento
        que não carrega informação útil para PSCIP e ainda cobre o conteúdo —
        o código já as exclui em ``_no_fill_filter`` e ``_EXCLUDE_TYPES_DEFAULT``.
        Mas esses filtros só pegam HATCH no topo do modelspace; hachuras
        aninhadas dentro de INSERT (blocos) viram entidades virtuais na hora do
        render e escapam. Cada uma pode estourar o ``hatching_timeout`` de 30s
        do ezdxf e travar a resposta. IGNORE corta isso na raiz, para qualquer
        nível de aninhamento. ``hatching_timeout`` baixo é seguro extra.
    """
    return Configuration(
        background_policy=(BackgroundPolicy.WHITE
                           if bg_color.lower() in ("#ffffff", "white", "#fff")
                           else BackgroundPolicy.CUSTOM),
        custom_bg_color=bg_color,
        color_policy=color_policy,
        custom_fg_color="#000000",
        lineweight_policy=LineweightPolicy.RELATIVE,
        lineweight_scaling=lineweight_scaling,
        min_lineweight=min_lineweight,
        text_policy=TextPolicy.FILLING,
        hatch_policy=HatchPolicy.IGNORE,
        hatching_timeout=5.0,
        # O raster referenciado pela IMAGE nunca acompanha o DWG, então o render já
        # caía no desenho de imagem ausente. Tentar abri-lo só arrisca derrubar o job:
        # nome vazio vira '.' e o IsADirectoryError escapa do ezdxf (500 de 04/12).
        image_policy=ImagePolicy.MISSING,
        circle_approximation_count=128,
        max_flattening_distance=0.01,
    )


def render_region(
    doc,
    cx: float,
    cy: float,
    side: float,
    output_path: str | Path,
    *,
    dpi: int = 200,
    config: Configuration | None = None,
    bg_color: str = "#ffffff",
    layer: str | None = None,
    verbose: bool = True,
    bbox_cache: "bbox.Cache | None" = None,
    exclude_types: frozenset[str] | None = None,
) -> bool:
    """Renderiza uma região quadrada do DXF como PNG em alta qualidade.

    Faz três coisas, na ordem:

      1. Filtra entidades cuja bbox intersecta a região
         (:func:`filter_entities_by_bbox`).
      2. Renderiza com ``Frontend.draw_entities`` (NÃO ``draw_layout``,
         pra evitar autoscale).
      3. Aplica ``set_xlim``/``set_ylim`` DEPOIS, garantindo que o
         viewport seja exatamente a região pedida.

    Args:
        doc: Documento DXF (``ezdxf.recover.readfile(...)[0]``).
        cx: Coordenada X do centro da região.
        cy: Coordenada Y do centro da região.
        side: Lado do quadrado (em unidades DXF).
        output_path: Caminho do PNG de saída.
        dpi: Resolução de saída. Pixel size = ``side / 72 * dpi``.
            Default 200 dá ~5500 × 5500 px para uma região de 2000 unidades.
        config: ``Configuration`` customizada. Se None, usa
            :func:`build_config` com defaults razoáveis.
        bg_color: Cor de fundo (usada se ``config`` é None).
        verbose: Imprime progresso/timing se True.

    Returns:
        True se renderizou e salvou; False se a região estava vazia.

    Example:
        >>> doc, _ = ezdxf.recover.readfile("plant.dxf")
        >>> render_region(doc, 346451.4, 7697478.9, 2000, "out.png", dpi=300)
        True
    """
    output_path = Path(output_path)
    half = side / 2.0
    region = (cx - half, cy - half, cx + half, cy + half)

    if verbose:
        print(f"    filtrando…", end=" ", flush=True)
    t0 = time.time()
    entidades = filter_entities_by_bbox(doc.modelspace(), region, layer=layer,
                                        cache=bbox_cache, exclude_types=exclude_types)
    if verbose:
        print(f"{len(entidades)} entidades ({time.time()-t0:.1f}s)")

    if not entidades:
        if verbose:
            print(f"    ⚠️  região vazia")
        return False

    if config is None:
        config = build_config(bg_color=bg_color)

    if verbose:
        print(f"    renderizando…", end=" ", flush=True)
    t0 = time.time()

    # figsize em polegadas: 1 unidade DXF = 1 pt = 1/72 polegada.
    # px_total = side/72 * dpi
    fig_in = side / 72.0
    # Usar Figure() diretamente (não plt.subplots) para ser thread-safe:
    # plt.subplots registra na figura global do pyplot; Figure() é isolada.
    fig = _MplFigure(figsize=(fig_in, fig_in))
    ax = fig.add_subplot(1, 1, 1)

    ctx = RenderContext(doc)
    backend = MatplotlibBackend(ax)
    Frontend(ctx, backend, config=config).draw_entities(entidades,
                                                        filter_func=_no_fill_filter)

    # CRÍTICO: limites DEPOIS de draw_entities (não draw_layout!)
    ax.set_xlim(region[0], region[2])
    ax.set_ylim(region[1], region[3])
    ax.set_aspect("equal", adjustable="box")
    ax.set_axis_off()
    fig.subplots_adjust(left=0, right=1, top=1, bottom=0)
    fig.patch.set_facecolor(bg_color)

    fig.savefig(output_path, dpi=dpi, bbox_inches=None, pad_inches=0,
                facecolor=bg_color)
    fig.clf()

    if verbose:
        size_kb = output_path.stat().st_size / 1024
        print(f"{size_kb:.0f} KB ({time.time()-t0:.1f}s)")
    return True


def _tocam(a, b) -> bool:
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def _bounded_render_dpi(width: float, height: float, dpi: int, max_px: int) -> float:
    """Mantém o comportamento normal sem deixar o piso de DPI furar o teto."""
    import math

    if not all(math.isfinite(value) and value > 0 for value in (width, height, dpi, max_px)):
        raise ValueError("Dimensões, DPI e teto de pixels precisam ser positivos e finitos.")
    limit = max_px * 72 / max(width, height)
    if limit < 20:
        # O piso antigo de 20 DPI produzia imagens de centenas de megapixels.
        return min(float(dpi), math.nextafter(limit, 0))
    return max(min(dpi, int(limit)), 20)


def render_regions_grouped(
    doc,
    pedidos: list[tuple[tuple[float, float, float, float], int, Configuration]],
    *,
    max_px: int = 4000,
    bg_color: str = "#ffffff",
    bbox_cache: "bbox.Cache | None" = None,
    region_index: RegionEntityIndex | None = None,
) -> list[bytes | None]:
    """Renderiza várias regiões, desenhando uma vez cada grupo de regiões que se tocam.

    Cada pedido é (região, dpi, config) e sai com a janela e a resolução próprias, como
    em :func:`render_overview_with_rects` sem retângulos. O caro é o ezdxf transformar
    as entidades (blocos expandidos) em artistas do matplotlib; regiões de recorte
    vizinhas se sobrepõem muito e repetiam esse trabalho imagem por imagem. Aqui ele é
    feito uma vez por grupo e cada imagem é só uma nova rasterização da mesma figura.
    Medido em 014889: 18 imagens em 3 grupos, 56,9 s para 19,7 s, no máximo 0,01% de
    pixels diferentes. O grupo usa a config do primeiro pedido (a espessura mínima de
    linha muda pouco entre regiões e não apareceu nos pixels).

    Returns:
        Uma entrada por pedido: PNG em bytes, ou None se a região ficou vazia.
    """
    import io

    msp = doc.modelspace()
    select = (region_index.select if region_index is not None
              else lambda region: filter_entities_by_bbox(msp, region, cache=bbox_cache))
    grupos: list[list[int]] = []
    for i, (regiao, _, _) in enumerate(pedidos):
        # A figura compartilhada precisa manter a espessura de cada pedido.
        # Com DPI alto, a normalização por pixel produz configs diferentes.
        juntos = [g for g in grupos
                  if pedidos[g[0]][2] == pedidos[i][2]
                  and any(_tocam(regiao, pedidos[j][0]) for j in g)]
        grupos = [g for g in grupos if all(g is not x for x in juntos)]
        grupos.append([i] + [j for g in juntos for j in g])

    saida: list[bytes | None] = [None] * len(pedidos)
    for grupo in grupos:
        regioes = [pedidos[j][0] for j in grupo]
        uniao = (min(r[0] for r in regioes), min(r[1] for r in regioes),
                 max(r[2] for r in regioes), max(r[3] for r in regioes))
        entidades = select(uniao)
        if not entidades:
            continue
        fig = _MplFigure()
        ax = fig.add_subplot(1, 1, 1, axes_class=_FixedViewportAxes)
        Frontend(RenderContext(doc), MatplotlibBackend(ax), config=pedidos[grupo[0]][2]).draw_entities(
            entidades, filter_func=_no_fill_filter)
        ax.set_aspect("equal", adjustable="box")
        ax.set_axis_off()
        fig.subplots_adjust(left=0, right=1, top=1, bottom=0)
        fig.patch.set_facecolor(bg_color)
        for j in grupo:
            (rx0, ry0, rx1, ry1), dpi, _ = pedidos[j]
            rw, rh = rx1 - rx0, ry1 - ry0
            # Mesma regra do render individual: região sem entidade não vira imagem.
            if rw <= 0 or rh <= 0 or not select(pedidos[j][0]):
                continue
            eff_dpi = _bounded_render_dpi(rw, rh, dpi, max_px)
            fig.set_size_inches(rw / 72.0, rh / 72.0)
            ax.set_xlim(rx0, rx1)
            ax.set_ylim(ry0, ry1)
            buf = io.BytesIO()
            fig.savefig(buf, dpi=eff_dpi, bbox_inches=None, pad_inches=0, facecolor=bg_color, format="png")
            saida[j] = buf.getvalue()
        fig.clf()
    return saida


# Paleta de cores para os retângulos de overlay (ciclada por índice).
_RECT_COLORS = ["#e6194b", "#3cb44b", "#4363d8", "#f58231", "#911eb4",
                "#46f0f0", "#f032e6", "#bcf60c", "#fabebe", "#008080"]


def render_overview_with_rects(
    doc,
    rects: list[tuple[float, float, float, float]],
    output_path: str | Path,
    *,
    labels: list[str] | None = None,
    region: tuple[float, float, float, float] | None = None,
    dpi: int = 150,
    max_px: int = 4000,
    config: Configuration | None = None,
    bg_color: str = "#ffffff",
    bbox_cache: "bbox.Cache | None" = None,
    exclude_types: frozenset[str] | None = None,
    region_index: RegionEntityIndex | None = None,
    verbose: bool = False,
) -> bool:
    """Renderiza uma visão geral do desenho com retângulos sobrepostos.

    Útil para visualizar ONDE os clusters detectados estão no desenho
    completo — cada retângulo marca uma região que seria recortada.

    Args:
        doc: Documento DXF.
        rects: Lista de ``(xmin, ymin, xmax, ymax)`` em unidades DXF.
        output_path: Caminho do PNG de saída.
        labels: Rótulos opcionais para cada retângulo (ex.: "1", "2"…).
        region: Janela a renderizar ``(xmin, ymin, xmax, ymax)``. Se None,
            usa a união de todos os ``rects`` + 8% de folga.
        dpi: Resolução base; o lado em px é limitado a ``max_px``.
        max_px: Lado máximo do PNG em pixels.

    Returns:
        True se renderizou; False se a região ficou vazia.
    """
    output_path = Path(output_path)

    # Define a janela: união dos rects + folga, se não informada.
    if region is None:
        if not rects:
            return False
        xmin = min(r[0] for r in rects)
        ymin = min(r[1] for r in rects)
        xmax = max(r[2] for r in rects)
        ymax = max(r[3] for r in rects)
        pad = max(xmax - xmin, ymax - ymin) * 0.08
        region = (xmin - pad, ymin - pad, xmax + pad, ymax + pad)

    rx0, ry0, rx1, ry1 = region
    rw, rh = rx1 - rx0, ry1 - ry0
    if rw <= 0 or rh <= 0:
        return False

    if region_index is not None:
        if exclude_types not in (None, _EXCLUDE_TYPES_DEFAULT):
            raise ValueError("O índice do render usa os tipos excluídos padrão.")
        entidades = region_index.select(region)
    else:
        entidades = filter_entities_by_bbox(doc.modelspace(), region,
                                            cache=bbox_cache,
                                            exclude_types=exclude_types)
    if not entidades:
        return False

    if config is None:
        config = build_config(bg_color=bg_color)

    # figsize proporcional à região (não força quadrado — overview pode ser
    # retangular). Limita o lado maior a max_px.
    eff_dpi = _bounded_render_dpi(rw, rh, dpi, max_px)
    fig_w = rw / 72.0
    fig_h = rh / 72.0
    fig = _MplFigure(figsize=(fig_w, fig_h))
    ax = fig.add_subplot(1, 1, 1)

    ctx = RenderContext(doc)
    backend = MatplotlibBackend(ax)
    Frontend(ctx, backend, config=config).draw_entities(
        entidades, filter_func=_no_fill_filter)

    # Overlay: retângulos coloridos + rótulos
    from matplotlib.patches import Rectangle
    for i, (x0, y0, x1, y1) in enumerate(rects):
        color = _RECT_COLORS[i % len(_RECT_COLORS)]
        ax.add_patch(Rectangle(
            (x0, y0), x1 - x0, y1 - y0,
            fill=False, edgecolor=color, linewidth=2.0, zorder=1000))
        lbl = labels[i] if labels and i < len(labels) else str(i + 1)
        ax.text(x0, y1, f" {lbl} ", color="white", fontsize=9,
                fontweight="bold", va="bottom", ha="left", zorder=1001,
                bbox=dict(boxstyle="square,pad=0.1", facecolor=color,
                          edgecolor="none"))

    ax.set_xlim(rx0, rx1)
    ax.set_ylim(ry0, ry1)
    ax.set_aspect("equal", adjustable="box")
    ax.set_axis_off()
    fig.subplots_adjust(left=0, right=1, top=1, bottom=0)
    fig.patch.set_facecolor(bg_color)

    fig.savefig(output_path, dpi=eff_dpi, bbox_inches=None, pad_inches=0,
                facecolor=bg_color)
    fig.clf()
    return True
