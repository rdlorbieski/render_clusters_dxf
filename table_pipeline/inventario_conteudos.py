"""Blocos de cálculo candidatos, sem inferir a vista aplicável pela distância."""

from __future__ import annotations

import re
from collections import defaultdict


_CALCULATION = re.compile(
    r"^(?:(?:MEMORIA|MEMORIAL|QUADRO)\s+(?:DE\s+)?)?"
    r"(?:CALCULOS?|DIMENSIONAMENTO)\s+"
    r"(?:(?:DE|DA|DAS|DO|DOS)\s+)?(?:POPULACAO|LOTACAO|SAIDAS?)\b"
)
_OTHER_EXIT = re.compile(r"\bSAIDAS?\s+DE\s+(?:FUMACA|AR|CALOR|AGUA)\b")
_LEVEL = re.compile(r"\b(?:TERREO|SUBSOLO|MEZANINO|SOBRELOJA|COBERTURA)\b")
_BODY = re.compile(r"\b(?:OCUPACAO|POPULACAO|LOTACAO|CAPACIDADE|CONSIDERA\w*)\b|\bP\s*[=:]")


def calculation_candidates(boxes, normalize, *, max_candidates: int = 3000,
                           max_excerpt_chars: int = 1200) -> tuple[list[dict], bool]:
    """Preserva fonte e folha; um título não prova conteúdo nem localização correta."""
    if max_candidates < 1 or max_excerpt_chars < 1:
        raise ValueError("Limites de candidatos e de texto devem ser positivos")
    result = []
    truncated = False
    for box in boxes:
        text = normalize(box.text)
        match = _CALCULATION.match(text)
        if not match or _OTHER_EXIT.search(text[:100]):
            continue
        if len(result) >= max_candidates:
            truncated = True
            break
        origin = "/".join(box.source_path) or box.source_handle or (
            f"{box.space}:{box.x_min:.2f}:{box.y_min:.2f}"
        )
        result.append({
            "content_id": f"CALCULATION:{origin}",
            "kind": "POPULATION_EXIT_CALCULATION",
            "target_rules": ["DP_03"],
            "text_excerpt": text[:max_excerpt_chars],
            "text_truncated": len(text) > max_excerpt_chars,
            "bbox_dxf": [box.x_min, box.y_min, box.x_max, box.y_max],
            "bbox_state": "ESTIMATED_TEXT_BOX",
            "source_handle": box.source_handle,
            "source_path": box.source_path,
            "space": box.space,
            "sheet_id": box.sheet_id,
            "view_id": None,
            "view_relation": "UNKNOWN",
            "coverage": "UNKNOWN",
            "reference_excerpt": (text[:match.end()] + _BODY.split(
                text[match.end():], maxsplit=1,
            )[0])[:max_excerpt_chars],
        })
    return result, truncated


def link_calculation_views(candidates: list[dict], views: list[dict], *,
                           max_view_links: int = 20) -> None:
    """Relaciona menções literais de nível, sem provar identidade ou cobertura."""
    if max_view_links < 1:
        raise ValueError("Limite de vínculos deve ser positivo")
    by_level = defaultdict(list)
    for view in views:
        if view.get("kind") != "PLAN":
            continue
        for level in set(_LEVEL.findall(view.get("title", ""))):
            by_level[(view.get("space"), level)].append(view)
    for candidate in candidates:
        levels = sorted(set(_LEVEL.findall(candidate["reference_excerpt"])))
        matching = {}
        for level in levels:
            for view in by_level[(candidate.get("space"), level)]:
                matching[view["view_id"]] = view
        selected = list(matching.values())[:max_view_links]
        candidate["mentioned_levels"] = levels
        candidate["view_links_truncated"] = len(matching) > max_view_links
        candidate["referenced_view_candidates"] = [{
            "view_id": view["view_id"], "title": view["title"],
            "sheet_id": view.get("sheet_id"), "space": view.get("space"),
            "title_source_handle": view.get("title_source_handle"),
            "title_bbox_dxf": view.get("title_bbox_dxf"),
        } for view in selected]
        # A moldura demonstra apenas folhas distintas, não ausência do cálculo
        # ao lado de outra vista nem equivalência de pavimentos ou setores.
        known_sheets = bool(candidate.get("sheet_id")) and all(
            view.get("sheet_id") for view in selected
        )
        candidate["reference_sheet_relation"] = (
            "CANDIDATE_OTHER_SHEET"
            if len(levels) == 1 and selected and known_sheets
            and not candidate["view_links_truncated"]
            and all(view["sheet_id"] != candidate["sheet_id"] for view in selected)
            else "UNKNOWN"
        )


def recalque_candidates(boxes, normalize, *, max_candidates: int = 3000,
                        max_excerpt_chars: int = 1200) -> tuple[list[dict], bool]:
    """Texto de recalque não comprova símbolo implantado, mesmo dentro da folha."""
    if max_candidates < 1 or max_excerpt_chars < 1:
        raise ValueError("Limites de candidatos e de texto devem ser positivos")
    result = []
    for box in boxes:
        text = normalize(box.text)
        short_label = bool(re.fullmatch(r"H\.?\s*R\.?", text))
        # A chamada pode integrar uma nota de locação ou um nome composto.
        # Recuperá-la como fonte não demonstra que o símbolo esteja implantado.
        has_hr_reference = bool(re.search(r"(?<!\w)H\.?\s*R\.?(?!\w)", text))
        if not re.search(r"\bRECALQUE\b", text) and not has_hr_reference:
            continue
        if len(result) >= max_candidates:
            return result, True
        role = "SHORT_LABEL" if short_label else "UNKNOWN"
        # Só classifica a própria entidade. Proximidade de uma legenda ou de
        # um título não demonstra que o símbolo pertença àquela vista.
        for prefix, explicit_role in (("DETALHE", "EXPLICIT_DETAIL_LABEL"),
                                      ("LEGENDA", "EXPLICIT_LEGEND_LABEL"),
                                      ("ISOMETRICO", "EXPLICIT_ISOMETRIC_LABEL")):
            if re.match(rf"^{prefix}\b", text) and "RECALQUE" in text[:200]:
                role = explicit_role
                break
        result.append({
            "kind": "RECALQUE_TEXT", "target_rules": ["HID_03"],
            "text_height": box.height,
            "text_excerpt": text[:max_excerpt_chars],
            "text_truncated": len(text) > max_excerpt_chars,
            "source_role": role,
            "bbox_dxf": [box.x_min, box.y_min, box.x_max, box.y_max],
            "bbox_state": "ESTIMATED_TEXT_BOX",
            "source_handle": box.source_handle, "source_path": box.source_path,
            "space": box.space, "sheet_id": box.sheet_id,
            "view_id": None, "view_relation": "UNKNOWN",
            "implantation_state": "UNKNOWN", "coverage": "UNKNOWN",
        })
    return result, False
