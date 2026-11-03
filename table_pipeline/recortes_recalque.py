"""Contexto visual de chamadas HR, sem inferir implantação ou cobertura."""

from __future__ import annotations

import math
import hashlib
import io
import os
import re
import tempfile
from pathlib import Path

from ezdxf import bbox
from ezdxf.addons.drawing.config import ColorPolicy
from PIL import Image

from dxf_render import build_config, filter_entities_by_bbox, render_overview_with_rects
from .pipeline import _regiao_capada


def select_sources(inventory: dict, *, max_images: int, max_chars: int) -> list[dict]:
    """Ordem do inventário; o gold e a proximidade de títulos não participam."""
    selected, seen = [], set()
    for source in inventory.get("recalque_candidates", []):
        text = source.get("text_excerpt", "")
        if (source.get("space") != "Model" or source.get("text_truncated")
                or len(text) > max_chars
                or re.match(r"^(DETALHE|LEGENDA|ISOMETRICO)\b", text)
                or not re.search(r"(?<!\w)H\.?\s*R\.?(?!\w)", text)):
            continue
        bounds, height = source.get("bbox_dxf"), source.get("text_height", 0)
        if (not bounds or len(bounds) != 4 or not all(math.isfinite(x) for x in bounds)
                or not math.isfinite(height) or height <= 0):
            continue
        key = (tuple(source.get("source_path", [])), source.get("source_handle"),
               tuple(bounds))
        if key in seen:
            continue
        seen.add(key)
        selected.append(source)
        if len(selected) >= max_images:
            break
    return selected


def image_content_key(png: bytes) -> tuple[tuple[int, int], str] | None:
    """Rejeita apenas pixels uniformes; plantas esparsas continuam válidas.

    A identidade usa pixels, não metadados PNG. Não faz comparação aproximada:
    uma diferença pequena pode ser uma cota ou um equipamento importante.
    """
    with Image.open(io.BytesIO(png)) as image:
        rgba = image.convert("RGBA")
        visible = Image.alpha_composite(
            Image.new("RGBA", rgba.size, "white"), rgba,
        ).convert("RGB")
        if all(low == high for low, high in visible.getextrema()):
            return None
        return visible.size, hashlib.sha256(visible.tobytes()).hexdigest()


def render_recalque_context(doc, inventory: dict) -> tuple[list[dict], dict]:
    """Complementos limitados, com parâmetros e falhas preservados no manifest."""
    limits = {
        "max_images": int(os.getenv("VISAO_RECALQUE_MAX_IMAGENS", "2")),
        "max_chars": int(os.getenv("VISAO_RECALQUE_MAX_CARACTERES", "90")),
        "radius_text_heights": float(os.getenv("VISAO_RECALQUE_RAIO_TH", "45")),
        "max_entities_top_level": int(os.getenv("VISAO_RECALQUE_MAX_ENTIDADES", "8000")),
        "max_px": int(os.getenv("VISAO_RECALQUE_MAX_PX", "2400")),
    }
    # A saída conta imagens úteis, mas o trabalho continua limitado mesmo se
    # todos os candidatos falharem ou repetirem o mesmo desenho.
    limits["max_candidates"] = int(os.getenv(
        "VISAO_RECALQUE_MAX_CANDIDATOS", str(max(4, limits["max_images"])),
    ))
    if any(not math.isfinite(v) or v <= 0 for v in limits.values()):
        raise ValueError("Limites do contexto de recalque devem ser positivos e finitos")
    sources = select_sources(inventory, max_images=limits["max_candidates"],
                             max_chars=limits["max_chars"])
    cache = bbox.Cache()
    rendered, attempts = [], []
    content_files = {}
    for index, source in enumerate(sources, 1):
        x, y = source["bbox_dxf"][:2]
        height = source["text_height"]
        region = _regiao_capada(doc, (x-height, y-height, x+height, y+height),
                               limits["radius_text_heights"] * height,
                               limits["max_entities_top_level"], cache)
        count = len(list(filter_entities_by_bbox(doc.modelspace(), region, cache=cache)))
        provenance = {
            **source, "rendered_bbox_dxf": list(region), "coverage": "UNKNOWN",
            "implantation_state": "UNKNOWN", "entities_top_level": count,
        }
        # O limitador legado devolve a âncora quando nem ela cabe. Não renderizar
        # esse caso evita transformar o teto em uma recomendação sem efeito.
        if count > limits["max_entities_top_level"]:
            attempts.append({**provenance, "status": "ENTITY_LIMIT"})
            continue
        longer = max(region[2] - region[0], region[3] - region[1])
        dpi = max(40, int(1584 / height))
        effective_dpi = max(20, min(dpi, limits["max_px"] * 72 / longer))
        config = build_config(color_policy=ColorPolicy.BLACK,
                              min_lineweight=0.7 * 72 / effective_dpi,
                              lineweight_scaling=200 / effective_dpi)
        with tempfile.TemporaryDirectory(prefix="recalque_") as directory:
            path = Path(directory) / "context.png"
            ok = render_overview_with_rects(
                doc, [], str(path), region=region, dpi=dpi, max_px=limits["max_px"],
                bbox_cache=cache, config=config, verbose=False,
            )
            if not ok:
                attempts.append({**provenance, "status": "RENDER_FAILED"})
                continue
            png = path.read_bytes()
        content_key = image_content_key(png)
        if content_key is None:
            attempts.append({**provenance, "status": "EMPTY_IMAGE"})
            continue
        if content_key in content_files:
            # A origem alternativa permanece auditável, mesmo sem enviar os
            # mesmos pixels novamente à IA.
            attempts.append({**provenance, "status": "DUPLICATE_IMAGE",
                             "duplicate_of": content_files[content_key]})
            continue
        name = f"recalque_contexto_{index:02d}.png"
        content_files[content_key] = name
        provenance.update(effective_dpi=effective_dpi, dpi=dpi)
        attempts.append({**provenance, "status": "RENDERED", "file": name})
        rendered.append({
            "name": name, "png": png, "bbox": region, "score": 0.0,
            "keyword_count": 1, "keywords": [], "provenance": provenance,
        })
        if len(rendered) >= limits["max_images"]:
            break
    return rendered, {
        "version": 1, "status": "COMPLETED", "limits": limits,
        "coverage": "UNKNOWN", "attempts": attempts,
        "candidates_truncated": inventory.get("recalque_candidates_truncated", False),
        "candidate_budget_reached": (len(attempts) == limits["max_candidates"]
                                     and len(rendered) < limits["max_images"]),
        "limit_scope": "Model entities at top level, not recursive primitives",
    }
