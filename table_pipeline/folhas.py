"""Identificação conservadora de folhas desenhadas no Model por moldura explícita."""

from __future__ import annotations

import re
import logging

from ezdxf import bbox

from .folhas_geometricas import geometric_model_frames


_FRAME_NAME = re.compile(r"\bFORMATO\s*A[0-4]\b", re.IGNORECASE)
_log = logging.getLogger("table_pipeline")


def model_frames(doc) -> list[dict]:
    """Retorna molduras A0 a A4 visíveis, preservando a entidade que as originou."""
    hidden = {layer.dxf.name for layer in doc.layers if layer.is_off() or layer.is_frozen()}
    frames = []
    cache = bbox.Cache()
    for insert in doc.modelspace().query("INSERT"):
        if insert.dxf.get("layer", "0") in hidden:
            continue
        if not _FRAME_NAME.search(insert.dxf.name):
            continue
        try:
            bounds = bbox.extents([insert], fast=True, cache=cache)
        except (ValueError, ZeroDivisionError, KeyError) as exc:
            _log.warning("Moldura %s não pôde ser delimitada: %s", insert.dxf.handle, exc)
            continue
        if not bounds.has_data:
            continue
        x0, y0 = bounds.extmin.x, bounds.extmin.y
        x1, y1 = bounds.extmax.x, bounds.extmax.y
        width, height = x1 - x0, y1 - y0
        if min(width, height) <= 0:
            continue
        aspect = width / height
        if not (0.6 <= aspect <= 0.8 or 1.25 <= aspect <= 1.6):
            continue
        frames.append({
            "sheet_id": f"MODEL_FRAME:{insert.dxf.handle}",
            "source_handle": insert.dxf.handle,
            "name": insert.dxf.name,
            "bbox_dxf": [x0, y0, x1, y1],
            "source": "Model",
        })
    geometric = geometric_model_frames(doc)
    for candidate in geometric:
        x0, y0, x1, y1 = candidate["bbox_dxf"]
        area = (x1 - x0) * (y1 - y0)
        duplicate = False
        for frame in frames:
            a0, b0, a1, b1 = frame["bbox_dxf"]
            named_area = (a1 - a0) * (b1 - b0)
            intersection = max(0, min(x1, a1) - max(x0, a0)) * max(0, min(y1, b1) - max(y0, b0))
            if (intersection >= 0.8 * min(area, named_area)
                    and max(area, named_area) <= 1.25 * min(area, named_area)):
                duplicate = True
                break
        if not duplicate:
            frames.append(candidate)
    return frames


def sheet_for_point(x: float, y: float, frames: list[dict]) -> str | None:
    """Identifica folha só quando uma única moldura contém a origem do texto."""
    matches = [frame["sheet_id"] for frame in frames
               if frame["bbox_dxf"][0] <= x <= frame["bbox_dxf"][2]
               and frame["bbox_dxf"][1] <= y <= frame["bbox_dxf"][3]]
    return matches[0] if len(matches) == 1 else None
