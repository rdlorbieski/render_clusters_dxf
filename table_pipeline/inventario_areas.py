"""Candidatos espaciais de títulos, quadros e áreas no texto lido do Model.

Este primeiro corte informa posição e conteúdo. Não associa folhas nem conclui
conformidade: Layout, OLE e relações entre vistas continuam desconhecidos.
"""

from __future__ import annotations

import re
import unicodedata

from .parsed_dwg import ParsedDWG


_DECIMAL = re.compile(r"(?<!\d)(?:\d{1,3}(?:\.\d{3})+|\d+),\d{1,2}(?!\d)")
_NUMBER_ONLY = re.compile(r"^(?:\d{1,3}(?:\.\d{3})+|\d+),\d{1,2}(?:\s*M2)?$")
_BOARD = re.compile(r"\bQUADRO\s+(?:DE|DAS?|RESUMO\s+DE)\s+AREAS?\b")
_TITLE = re.compile(r"^PLANTA\b.*\b(BAIXA|PAVIMENTO|COBERTURA|TERREO|SUBSOLO|MEZANINO|GALPAO|SEDE)\b")


def normalize_cad_text(raw: str) -> str:
    """Retira formatação MTEXT preservando números, separadores e palavras."""
    text = raw.replace("\\P", " ").replace("\\p", " ")
    text = re.sub(r"\\[A-Za-z][^;]*;", " ", text)
    text = text.replace("{", " ").replace("}", " ")
    text = "".join(
        char for char in unicodedata.normalize("NFKD", text)
        if not unicodedata.combining(char)
    )
    return re.sub(r"\s+", " ", text.upper()).strip()


def _to_decimal(text: str) -> float:
    return float(text.replace(".", "").replace(",", "."))


def inventory_area_candidates(parsed: ParsedDWG, max_candidates: int = 3000) -> dict:
    """Extrai candidatos do texto já preparado, sem nova leitura do DXF."""
    if max_candidates <= 0:
        raise ValueError("max_candidates deve ser positivo")
    candidates = []
    truncated = False
    for box in parsed.text_boxes:
        normalized = normalize_cad_text(box.text)
        if not normalized or len(normalized) > 280:
            continue
        if _BOARD.search(normalized):
            kind = "BOARD_HEADING"
        elif _TITLE.search(normalized):
            kind = "TITLE"
        elif _NUMBER_ONLY.fullmatch(normalized) or (
            "AREA" in normalized and _DECIMAL.search(normalized)
        ):
            kind = "AREA_VALUE"
        else:
            continue
        if len(candidates) >= max_candidates:
            truncated = True
            break
        decimals = [match.group() for match in _DECIMAL.finditer(normalized)]
        # A unidade deve estar junto do número; título ou linha sem unidade
        # continua candidato, mas não vira medida comprovada em metros quadrados.
        area_values = [
            _to_decimal(number)
            for number in decimals
            if re.search(re.escape(number) + r"\s*M2\b", normalized)
        ]
        candidates.append({
            "kind": kind,
            "raw_text": box.text,
            "normalized_text": normalized,
            "numeric_values": [_to_decimal(number) for number in decimals],
            "area_values_m2": area_values,
            "bbox_dxf": [box.x_min, box.y_min, box.x_max, box.y_max],
            "source": "Model",
            "source_handle": None,
            "sheet_id": None,
        })
    return {
        "coverage": "UNKNOWN",
        "truncated": truncated,
        "candidates": candidates,
    }
