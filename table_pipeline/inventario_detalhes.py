"""Índice factual de títulos e chamadas de detalhes de escada."""

from __future__ import annotations

import re
import math
from bisect import bisect_left, bisect_right
from collections import defaultdict

_RULES = {"SE_02": re.compile(r"\bDEGRAUS?\b"),
          "SE_03": re.compile(r"\bCORRIMAOS?\b"),
          "SE_04": re.compile(r"\bGUARDA[ -]*CORPOS?\b")}
_CODE = re.compile(r"\bDETALHE\b\s*[\"']?([A-Z]?\d{1,3}|[A-Z])(?:[\"']|\b)")
_REFERENCE = re.compile(r"\b(?:VER|VIDE|CONFORME)\s+(?:O\s+)?DETALHE\b")


def _source(box):
    return {"source_handle": box.source_handle, "source_path": list(box.source_path),
            "space": box.space, "sheet_id": box.sheet_id,
            "text": box.text[:240], "bbox_dxf": [box.x_min, box.y_min, box.x_max, box.y_max],
            "height": box.height}


def detail_inventory(boxes, normalize, *, max_candidates=1000):
    """Não infere desenho, dimensões ou completude a partir de um título."""
    if max_candidates < 1:
        raise ValueError("Limite de candidatos de detalhe deve ser positivo")
    entries = []
    seen = set()
    local = defaultdict(list)
    for box in boxes:
        if (box.source_handle and len(box.text) <= 100
                and all(math.isfinite(v) for v in (box.cx, box.cy, box.height)) and box.height > 0):
            local[(box.space, tuple(box.source_path[:-1]))].append(box)
    for group in local.values():
        group.sort(key=lambda box: box.cy)
    positions = {key: [box.cy for box in group] for key, group in local.items()}
    for box in boxes:
        if (not box.source_handle or len(box.text) > 240 or box.height <= 0
                or not all(math.isfinite(v) for v in (box.x_min, box.y_min, box.x_max, box.y_max, box.height))):
            continue
        text = normalize(box.text)
        if "DETALHE" not in text:
            continue
        key = (box.space, tuple(box.source_path), box.x_min, box.y_min, text)
        if key in seen:
            continue
        seen.add(key)
        is_reference = bool(_REFERENCE.search(text))
        if not is_reference and not re.match(r"^DETALHES?(?:\s|[:\"'-]|$)", text):
            continue
        targets = {rule for rule, pattern in _RULES.items() if pattern.search(text)}
        explicit_targets = sorted(targets)
        code_match = _CODE.search(text)
        code = code_match.group(1) if code_match else None
        # Um título pode ter legenda do elemento em outra entidade logo acima
        # ou abaixo. A ligação é local e preserva os textos, sem provar o desenho.
        captions = []
        if not is_reference:
            group_key = (box.space, tuple(box.source_path[:-1]))
            group = local.get(group_key, [])
            ys = positions.get(group_key, [])
            radius = max(box.height, .000001) * 9
            lo, hi = bisect_left(ys, box.cy-radius), bisect_right(ys, box.cy+radius)
            for other in group[lo:min(hi, lo+200)]:
                if other is box or other.space != box.space or len(other.text) > 100:
                    continue
                if tuple(other.source_path[:-1]) != tuple(box.source_path[:-1]):
                    continue
                height = max(box.height, other.height, .000001)
                if other.height > max(box.height, .000001) * 3:
                    continue
                if abs(other.cy - box.cy) > 3 * height:
                    continue
                if other.x_max < box.x_min - height or other.x_min > box.x_max + height:
                    continue
                normalized = normalize(other.text)
                if _REFERENCE.search(normalized) or "DETALHE" in normalized:
                    continue
                extra = {rule for rule, pattern in _RULES.items() if pattern.search(normalized)}
                if extra and len(normalized) <= 90:
                    captions.append(_source(other))
                    targets.update(extra)
                if len(captions) >= 2:
                    break
        if not targets and not code:
            continue
        entry = {**_source(box), "candidate_id": f"D{len(entries)+1:04}", "title": text,
                 "kind": "DETAIL_REFERENCE" if is_reference else "DETAIL_TITLE",
                 "code": code, "target_rules": sorted(targets), "explicit_target_rules": explicit_targets,
                 "caption_sources": captions,
                 "bbox_state": "ESTIMATED_TEXT_BOX", "coverage": "UNKNOWN",
                 "drawing_identity": "UNKNOWN", "reference_links": [], "link_state": "UNKNOWN"}
        entries.append(entry)
        if len(entries) >= max_candidates:
            return {"version": 1, "coverage": "UNKNOWN", "truncated": True, "candidates": entries}
    titles = [entry for entry in entries if entry["kind"] == "DETAIL_TITLE"]
    for entry in entries:
        if entry["kind"] != "DETAIL_REFERENCE" or not entry["code"]:
            continue
        matches = [title for title in titles if title["code"] == entry["code"]
                   and title["space"] == entry["space"]
                   and set(title["target_rules"]) & set(entry["target_rules"])]
        entry["reference_links"] = [title["candidate_id"] for title in matches]
        entry["link_state"] = "UNIQUE_CODE_CANDIDATE" if len(matches) == 1 else "AMBIGUOUS" if matches else "UNKNOWN"
    return {"version": 1, "coverage": "UNKNOWN", "truncated": False, "candidates": entries}
