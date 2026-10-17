"""Índice conservador de títulos de vistas e escalas próximas no desenho."""

from __future__ import annotations

import re
from collections import Counter


_VIEW = re.compile(r"^(PLANTA|CORTE|FACHADA|DETALHE|ISOMETRICO)\b")
_SCALE = re.compile(r"\bESC(?:ALA)?\.?\s*[:=]?\s*(1\s*[:/]\s*\d{1,4})\b")


def _kind(text: str) -> str:
    if text.startswith("PLANTA DE SITUACAO") or text.startswith("PLANTA SITUACAO"):
        return "SITUATION"
    if text.startswith("PLANTA"):
        return "PLAN"
    if text.startswith("CORTE"):
        return "SECTION"
    if text.startswith("FACHADA"):
        return "ELEVATION"
    if text.startswith("ISOMETRICO"):
        return "ISOMETRIC"
    return "DETAIL"


def view_candidates(boxes, normalize) -> list[dict]:
    """Cada título é candidato; repetição na folha fica visível, sem fusão cega."""
    normalized = [(box, normalize(box.text)) for box in boxes]
    titles = [(box, text) for box, text in normalized
              if len(text) <= 140 and _VIEW.search(text)]
    counts = Counter((box.space, box.sheet_id, text.split(" ESC")[0])
                     for box, text in titles if box.sheet_id)
    result = []
    for box, text in titles:
        nearby = []
        for other, other_text in normalized:
            if other.space != box.space or other is box:
                continue
            if box.sheet_id and other.sheet_id != box.sheet_id:
                continue
            if (abs(other.x_min - box.x_min) > 12 * box.height
                    or not 0 <= box.y_min - other.y_min <= 7 * box.height):
                continue
            if match := _SCALE.search(other_text):
                nearby.append({"value": match.group(1).replace(" ", ""),
                               "source_handle": other.source_handle,
                               "source_path": other.source_path,
                               "bbox_dxf": [other.x_min, other.y_min,
                                             other.x_max, other.y_max]})
        if match := _SCALE.search(text):
            nearby.append({"value": match.group(1).replace(" ", ""),
                           "source_handle": box.source_handle,
                           "source_path": box.source_path,
                           "bbox_dxf": [box.x_min, box.y_min, box.x_max, box.y_max]})
        values = {candidate["value"] for candidate in nearby}
        origin = "/".join(box.source_path) or box.source_handle or (
            f"{box.space}:{box.x_min:.2f}:{box.y_min:.2f}")
        result.append({
            "view_id": f"VIEW:{origin}",
            "kind": _kind(text),
            "title": text,
            "title_bbox_dxf": [box.x_min, box.y_min, box.x_max, box.y_max],
            "title_source_handle": box.source_handle,
            "title_source_path": box.source_path,
            "sheet_id": box.sheet_id,
            "space": box.space,
            "scale_candidates": nearby,
            "scale_state": "OBSERVED" if len(values) == 1 else (
                "AMBIGUOUS" if values else "UNKNOWN"),
            "duplicate_title_on_sheet": bool(box.sheet_id and counts[
                (box.space, box.sheet_id, text.split(" ESC")[0])] > 1),
            "view_bounds_state": "UNKNOWN",
            "coverage": "UNKNOWN",
        })
    return result
