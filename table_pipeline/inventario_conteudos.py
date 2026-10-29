"""Blocos de cálculo candidatos, sem inferir a vista aplicável pela distância."""

from __future__ import annotations

import re


_CALCULATION = re.compile(
    r"^(?:(?:MEMORIA|MEMORIAL|QUADRO)\s+(?:DE\s+)?)?"
    r"(?:CALCULOS?|DIMENSIONAMENTO)\s+"
    r"(?:(?:DE|DA|DAS|DO|DOS)\s+)?(?:POPULACAO|LOTACAO|SAIDAS?)\b"
)
_OTHER_EXIT = re.compile(r"\bSAIDAS?\s+DE\s+(?:FUMACA|AR|CALOR|AGUA)\b")


def calculation_candidates(boxes, normalize, *, max_candidates: int = 3000,
                           max_excerpt_chars: int = 1200) -> tuple[list[dict], bool]:
    """Preserva fonte e folha; um título não prova conteúdo nem localização correta."""
    if max_candidates < 1 or max_excerpt_chars < 1:
        raise ValueError("Limites de candidatos e de texto devem ser positivos")
    result = []
    truncated = False
    for box in boxes:
        text = normalize(box.text)
        if not _CALCULATION.match(text) or _OTHER_EXIT.search(text[:100]):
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
        })
    return result, truncated
