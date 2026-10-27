"""Índice conservador de títulos de vistas e escalas próximas no desenho."""

from __future__ import annotations

import re
from collections import Counter


_VIEW = re.compile(r"^(?:\d{1,2}[_\s-]+)?(PLANTA|CORTE|FACHADA|DETALHE|ISOMETRICO)\b")
_SCALE = re.compile(r"\bESC(?:ALA)?[.\s:=]*(1\s*[:/]\s*\d{1,4})\b")
_SCALE_LABEL = re.compile(r"^ESC(?:ALA)?\.?$")
_SCALE_NUMBER = re.compile(r"^1\s*[:/]\s*\d{1,4}$")
_CONTEXT_PLAN = re.compile(
    r"^PLANTA\s*(?:-\s*)?(?:DE\s+)?"
    r"(?:SITUACAO|LOCALIZACAO|LOCACAO|IMPLANTACAO|IMPANTACAO|RISCO)\b"
)


def _kind(text: str) -> str:
    text = re.sub(r"^\d{1,2}[_\s-]+", "", text)
    if _CONTEXT_PLAN.match(text):
        return "CONTEXT_PLAN"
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
    scale_owner = {}
    for source, text in normalized:
        if (_VIEW.search(text) or not (_SCALE.search(text)
                or _SCALE_LABEL.fullmatch(text) or _SCALE_NUMBER.fullmatch(text))):
            continue
        possible = [title for title, _ in titles
                    if title.space == source.space
                    and (not title.sheet_id or title.sheet_id == source.sheet_id)]
        if possible:
            scale_owner[id(source)] = min(
                possible, key=lambda title: (
                    abs(source.x_min - title.x_min) + abs(source.y_min - title.y_min)
                ))
    counts = Counter((box.space, box.sheet_id, text.split(" ESC")[0])
                     for box, text in titles if box.sheet_id)
    result = []
    for box, text in titles:
        nearby = []
        labels = []
        numbers = []
        for other, other_text in normalized:
            if other.space != box.space or other is box:
                continue
            if box.sheet_id and other.sheet_id != box.sheet_id:
                continue
            if (abs(other.x_min - box.x_min) > 25 * box.height
                    or not 0 <= box.y_min - other.y_min <= 7 * box.height):
                continue
            if _VIEW.search(other_text):
                continue
            if scale_owner.get(id(other)) is not box:
                continue
            if match := _SCALE.search(other_text):
                nearby.append({"value": match.group(1).replace(" ", ""),
                               "source_handle": other.source_handle,
                               "source_path": other.source_path,
                               "bbox_dxf": [other.x_min, other.y_min,
                                             other.x_max, other.y_max]})
            elif _SCALE_LABEL.fullmatch(other_text):
                labels.append(other)
            elif _SCALE_NUMBER.fullmatch(other_text):
                numbers.append((other, other_text))
        for label in labels:
            if (abs(label.x_min - box.x_min) > 12 * box.height
                    or box.y_min - label.y_min > 3 * box.height):
                continue
            for number, value in numbers:
                if (0 < number.x_min - label.x_min <= 25 * box.height
                        and abs(number.y_min - label.y_min)
                        <= max(label.height, number.height)):
                    nearby.append({"value": value.replace(" ", ""),
                                   "source_handle": number.source_handle,
                                   "source_path": number.source_path,
                                   "label_source_handle": label.source_handle,
                                   "label_source_path": label.source_path,
                                   "bbox_dxf": [number.x_min, number.y_min,
                                                 number.x_max, number.y_max]})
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
