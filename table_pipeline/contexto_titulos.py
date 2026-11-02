"""Recupera títulos próximos sem atribuir a eles a propriedade de uma vista."""

from __future__ import annotations

import math
import re


_TITLE = re.compile(r"^(?:\d{1,2}[_\s-]+)?(?:PLANTA|CORTE|FACHADA|DETALHE|ISOMETRICO|PERSPECTIVA|DIAGRAMA)\b")


def _valid_bounds(bounds):
    return (len(bounds) == 4 and all(math.isfinite(v) for v in bounds)
            and bounds[0] < bounds[2] and bounds[1] < bounds[3])


def _inside(bounds, region):
    return region[0] <= bounds[0] <= bounds[2] <= region[2] and region[1] <= bounds[1] <= bounds[3] <= region[3]


def title_candidates(texts):
    """Usa apenas textos transformados do Model, sem inferir limites da vista."""
    return [node for node in texts if node.get("space") == "Model"
            and len(node.get("normalized_text", "")) <= 140
            and _TITLE.search(node.get("normalized_text", ""))
            and _valid_bounds(node["bbox_wcs"])]


def visible_titles(titles, region, *, max_titles=8):
    if max_titles < 1 or not _valid_bounds(region):
        raise ValueError("Janela ou limite de títulos inválido")
    visible = [node for node in titles if _inside(node["bbox_wcs"], region)]
    return {"titles": [{key: node[key] for key in (
                "text", "source_handle", "source_path", "bbox_wcs", "space")}
                       for node in visible[:max_titles]],
            "truncated": len(visible) > max_titles, "ownership": "UNKNOWN"}


def expand_title_context(region, titles, count_entities, *, max_distance_heights=20,
                         max_area_ratio=2, max_extra_titles=2, max_entities=8000,
                         max_candidates=8):
    """Amplia só quando o título inteiro cabe nos limites, preservando a origem.

    A distância seleciona candidatos de contexto. Ela nunca decide qual desenho
    contém um equipamento nem transforma o texto em prova normativa.
    """
    limits = (max_distance_heights, max_area_ratio, max_extra_titles, max_entities, max_candidates)
    if not _valid_bounds(region) or any(not math.isfinite(v) or v <= 0 for v in limits) or max_area_ratio < 1:
        raise ValueError("Janela ou limites do contexto inválidos")
    original = tuple(region)
    area = (original[2] - original[0]) * (original[3] - original[1])
    candidates = []
    for node in titles:
        bounds = node["bbox_wcs"]
        if _inside(bounds, original):
            continue
        height = bounds[3] - bounds[1]
        dx = max(original[0] - bounds[2], bounds[0] - original[2], 0)
        dy = max(original[1] - bounds[3], bounds[1] - original[3], 0)
        # O corredor lateral evita trazer títulos em diagonal de outro desenho.
        if dx and dy or max(dx, dy) > max_distance_heights * height:
            continue
        candidates.append((max(dx, dy) / height, tuple(node["source_path"]), node))
    current, attempts, accepted = original, [], 0
    for _, _, node in sorted(candidates, key=lambda row: row[:2]):
        if accepted >= max_extra_titles or len(attempts) >= max_candidates:
            break
        bounds = node["bbox_wcs"]
        if _inside(bounds, current):
            continue
        margin = bounds[3] - bounds[1]
        expanded = (min(current[0], bounds[0] - margin), min(current[1], bounds[1] - margin),
                    max(current[2], bounds[2] + margin), max(current[3], bounds[3] + margin))
        ratio = (expanded[2] - expanded[0]) * (expanded[3] - expanded[1]) / area
        attempt = {"source_handle": node["source_handle"], "source_path": node["source_path"],
                   "text": node["text"], "proposed_bounds": list(expanded), "area_ratio": ratio}
        if ratio > max_area_ratio:
            attempt["status"] = "AREA_LIMIT"
        else:
            count = count_entities(expanded)
            attempt["entities_top_level"] = count
            if count > max_entities:
                attempt["status"] = "ENTITY_LIMIT"
            else:
                current = expanded
                accepted += 1
                attempt["status"] = "INCLUDED"
        attempts.append(attempt)
    return current, {"version": 1, "original_bounds": list(original),
                     "rendered_bounds": list(current), "attempts": attempts,
                     "candidate_budget_reached": len(attempts) >= max_candidates,
                     "ownership": "UNKNOWN", "coverage": "UNKNOWN"}
