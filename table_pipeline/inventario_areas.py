"""Candidatos espaciais de títulos, quadros e áreas no texto lido do Model.

Molduras explícitas podem identificar a folha. Cobertura, Layout, OLE e relações
entre vistas continuam desconhecidos, portanto nenhuma relação decide conformidade.
"""

from __future__ import annotations

import os

import re
import unicodedata
import math
from dataclasses import replace

from .parsed_dwg import ParsedDWG
from .folhas import sheet_for_point
from .fontes_inventario import (
    direct_layout_text, expanded_layout_text, expanded_model_text, inventory_sources,
)
from .inventario_vistas import view_candidates
from .inventario_conteudos import (
    calculation_candidates, link_calculation_views, recalque_candidates,
)


_DECIMAL = re.compile(r"(?<!\d)(?:\d{1,3}(?:\.\d{3})+|\d+),\d{1,2}(?!\d)")
_NUMBER_ONLY = re.compile(r"^(?:\d{1,3}(?:\.\d{3})+|\d+),\d{1,2}(?:\s*M2)?$")
_BOARD = re.compile(r"\bQUADRO\s+(?:DE|DAS?|RESUMO\s+DE)\s+AREAS?\b")
_COMPARTMENT_BOARD = re.compile(r"\bCOMPARTIMENTAD[AO]S?\b")
_TITLE = re.compile(r"^PLANTA\b.*\b(BAIXA|PAVIMENTO|COBERTURA|TERREO|SUBSOLO|MEZANINO|GALPAO|SEDE)\b")
_AREA_LABEL = re.compile(
    r"\b(?:AREA\s*[:=\-]?\s*\.*|A\.?C\.?\s*[:=]\s*)"
    r"((?:\d{1,3}(?:\.\d{3})+|\d+),\d{1,2})\s*M2\b"
)
_ROW_NUMBER = re.compile(r"^((?:\d{1,3}(?:\.\d{3})+|\d+),\d{1,2})\s*(M2)?$")
_TITLE_PREFIX = re.compile(r"^PLANTA\s+(?:(?:BAIXA|DO|DA|DE)\s*)*")
_TRAILING_META = re.compile(r"\b(?:ESCALA|ESC\.?|AREA|A\.?C\.?)\b.*$")
_STOPWORDS = frozenset({"DO", "DA", "DE", "DOS", "DAS"})


def normalize_cad_text(raw: str) -> str:
    """Retira formatação MTEXT preservando números, separadores e palavras."""
    # \p inicia propriedades de parágrafo terminadas em ';'. Remover só o
    # marcador antes deixava códigos como xsm1; no início do título.
    text = re.sub(r"\\p[^;]*;", " ", raw)
    text = text.replace("\\P", " ")
    # Um comando inline pode interromper uma palavra: P\H1.156x;lanta.
    # Preservar as letras dos dois lados; só \P separa parágrafos.
    text = re.sub(r"\\[A-Za-z][^;]*;", "", text)
    text = text.replace("{", " ").replace("}", " ")
    text = "".join(
        char for char in unicodedata.normalize("NFKD", text)
        if not unicodedata.combining(char)
    )
    return re.sub(r"\s+", " ", text.upper()).strip()


def _to_decimal(text: str) -> float:
    return float(text.replace(".", "").replace(",", "."))


def _identity(text: str, *, title: bool = False) -> str:
    if title:
        text = _TITLE_PREFIX.sub("", text)
        text = _TRAILING_META.sub("", text)
    return " ".join(word for word in re.findall(r"[A-Z0-9]+", text) if word not in _STOPWORDS)


def _area_in_title(box, boxes) -> tuple[float | None, list[float] | None, str | None]:
    normalized = normalize_cad_text(box.text)
    match = _AREA_LABEL.search(normalized)
    if match:
        return _to_decimal(match.group(1)), [box.x_min, box.y_min, box.x_max, box.y_max], box.source_handle
    # Alguns títulos têm a área como outro TEXT logo abaixo. A palavra AREA
    # precisa estar na mesma coluna, para não capturar uma linha do quadro.
    nearby = []
    for other in boxes:
        if other is box:
            continue
        if other.space != box.space or (box.sheet_id and other.sheet_id != box.sheet_id):
            continue
        text = normalize_cad_text(other.text)
        if not (match := _AREA_LABEL.search(text)):
            continue
        if (abs(other.x_min - box.x_min) <= 10 * box.height
                and 0 <= box.y_min - other.y_min <= 8 * box.height):
            nearby.append((_to_decimal(match.group(1)), other))
    if len(nearby) != 1:
        # Em algumas pranchas, "AREA" e o número são duas entidades TEXT na
        # mesma linha sob o título. Exige ambos alinhados para não pegar a
        # primeira área numérica de outro quadro.
        labels = [other for other in boxes
                  if normalize_cad_text(other.text) == "AREA"
                  and other.space == box.space
                  and (not box.sheet_id or other.sheet_id == box.sheet_id)
                  and abs(other.x_min - box.x_min) <= 20 * box.height
                  and 0 <= box.y_min - other.y_min <= 8 * box.height]
        if len(labels) != 1:
            return None, None, None
        label = labels[0]
        values = []
        for other in boxes:
            if other.space != box.space or (box.sheet_id and other.sheet_id != box.sheet_id):
                continue
            text = normalize_cad_text(other.text)
            if not (match := _ROW_NUMBER.fullmatch(text)):
                continue
            if (label.x_min < other.x_min <= label.x_min + 20 * box.height
                    and abs(other.y_min - label.y_min) <= box.height):
                values.append((_to_decimal(match.group(1)), other))
        if len(values) != 1:
            return None, None, None
        value, other = values[0]
        return value, [other.x_min, other.y_min, other.x_max, other.y_max], other.source_handle
    value, other = nearby[0]
    return value, [other.x_min, other.y_min, other.x_max, other.y_max], other.source_handle


def _board_rows(boxes) -> list[dict]:
    """Lê linhas explícitas sob cada cabeçalho, sem inferir folha ou vista."""
    rows = []
    headings = [box for box in boxes if _BOARD.search(normalize_cad_text(box.text))]
    for heading in headings:
        heading_text = normalize_cad_text(heading.text)
        if not _BOARD.search(heading_text):
            continue
        board_type = ("COMPARTMENTED_AREAS" if _COMPARTMENT_BOARD.search(heading_text)
                      else "PSCIP_AREAS")
        h = heading.height
        other_headings = [other for other in headings if other is not heading
                          and other.space == heading.space
                          and other.sheet_id == heading.sheet_id]
        right_limit = min(
            [heading.x_min + 60*h] + [other.x_min for other in other_headings
                                       if other.x_min > heading.x_min
                                       and abs(other.cy - heading.cy) <= 25*h]
        )
        local = [box for box in boxes
                 if box.space == heading.space
                 and (not heading.sheet_id or box.sheet_id == heading.sheet_id)
                 and heading.x_min - 25*h <= box.x_min < right_limit
                 and heading.y_min - 25*h <= box.y_min <= heading.y_min + 5*h]
        unit_header = any(
            (text := normalize_cad_text(box.text)) in {"M2", "(M2)"}
            or "AREA (M2)" in text
            for box in local if box.y_min >= heading.y_min - 5*h
        )
        values = []
        labels = []
        for box in local:
            text = normalize_cad_text(box.text)
            if match := _ROW_NUMBER.fullmatch(text):
                values.append((box, _to_decimal(match.group(1)), bool(match.group(2))))
            elif (box is not heading and 0 < len(text) <= 80
                  and not _BOARD.search(text) and not _DECIMAL.search(text)
                  and not text.startswith(("AREA", "M2", "(M2)"))
                  and all(
                      math.hypot(box.cx - heading.cx, box.cy - heading.cy)
                      < math.hypot(box.cx - other.cx, box.cy - other.cy)
                      for other in other_headings)):
                labels.append((box, text))
        for label, text in labels:
            cells = [(box, value, explicit) for box, value, explicit in values
                     if box.x_min > label.x_min
                     and abs(box.y_min - label.y_min) <= h * 0.75]
            if not cells or not (unit_header or all(explicit for _, _, explicit in cells)):
                continue
            cells.sort(key=lambda cell: cell[0].x_min)
            numbers = [value for _, value, _ in cells]
            if len(numbers) > 1 and abs(sum(numbers[:-1]) - numbers[-1]) <= 0.01:
                total = numbers[-1]
                aggregation = "EXPLICIT_TOTAL"
            else:
                total = sum(numbers)
                aggregation = "SUM_COMPONENTS"
            # A soma é válida só para as células alinhadas desta linha, nunca
            # para a primeira ocorrência numérica do quadro. Quando a última
            # coluna já é o total das anteriores, não a somamos duas vezes.
            rows.append({
                "label": text,
                "identity": _identity(text),
                "values_m2": numbers,
                "total_m2": round(total, 2),
                "aggregation": aggregation,
                "label_bbox_dxf": [label.x_min, label.y_min, label.x_max, label.y_max],
                "label_source_handle": label.source_handle,
                "label_source_path": label.source_path,
                "cell_bboxes_dxf": [[box.x_min, box.y_min, box.x_max, box.y_max]
                                    for box, _, _ in cells],
                "cell_source_handles": [box.source_handle for box, _, _ in cells],
                "cell_source_paths": [box.source_path for box, _, _ in cells],
                "board_heading_bbox_dxf": [heading.x_min, heading.y_min,
                                           heading.x_max, heading.y_max],
                "board_heading_source_handle": heading.source_handle,
                "board_heading_source_path": heading.source_path,
                "board_type": board_type,
                "space": heading.space,
                "sheet_id": label.sheet_id if label.sheet_id
                and heading.sheet_id == label.sheet_id
                and all(box.sheet_id == label.sheet_id for box, _, _ in cells)
                else None,
            })
    return rows


def inventory_area_candidates(parsed: ParsedDWG, max_candidates: int = 3000,
                              *, extra_boxes=None, source_inventory=None) -> dict:
    """Extrai candidatos do texto já preparado, sem nova leitura do DXF."""
    if max_candidates <= 0:
        raise ValueError("max_candidates deve ser positivo")
    boxes = [box for box in [*parsed.text_boxes, *(extra_boxes or [])]
             if box.layer not in parsed.hidden_layers]
    candidates = []
    truncated = False
    for box in boxes:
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
            "source": "Model" if box.space == "Model" else "Layout",
            "source_handle": box.source_handle,
            "source_path": box.source_path,
            "layer": box.layer,
            "sheet_id": box.sheet_id,
            "space": box.space,
        })
    rows = _board_rows(boxes)
    relations = []
    for candidate in candidates:
        if candidate["kind"] != "TITLE":
            continue
        title_box = next((box for box in boxes
                          if box.space == candidate["space"]
                          and box.source_path == candidate["source_path"]
                          and [box.x_min, box.y_min, box.x_max, box.y_max]
                          == candidate["bbox_dxf"] and box.text == candidate["raw_text"]), None)
        if title_box is None:
            continue
        identity = _identity(candidate["normalized_text"], title=True)
        value, value_bbox, value_handle = _area_in_title(title_box, boxes)
        same_name = [row for row in rows if row["identity"] == identity and identity
                     and row["board_type"] == "PSCIP_AREAS"
                     and row["space"] == candidate["space"]]
        compartmented = [row for row in rows if row["identity"] == identity and identity
                         and row["board_type"] == "COMPARTMENTED_AREAS"
                         and row["space"] == candidate["space"]]
        same_sheet = [row for row in same_name if candidate["sheet_id"]
                      and row["sheet_id"] == candidate["sheet_id"]]
        if not same_name or not candidate["sheet_id"] or any(
            row["sheet_id"] is None for row in same_name
        ):
            sheet_relation = "UNKNOWN"
        elif len(same_sheet) == len(same_name):
            sheet_relation = "SAME_SHEET"
        elif same_sheet:
            sheet_relation = "MIXED_SHEETS"
        else:
            sheet_relation = "OTHER_SHEET"
        if value is None or not same_name:
            status = "UNRESOLVED"
        elif len({row["total_m2"] for row in same_name}) != 1:
            status = ("ALL_OBSERVED_ROWS_DIVERGE" if all(
                abs(value - row["total_m2"]) > 0.01 for row in same_name
            ) else "AMBIGUOUS")
        elif abs(value - same_name[0]["total_m2"]) <= 0.01:
            status = "OBSERVED_MATCH"
        else:
            status = "OBSERVED_DIVERGENCE"
        relations.append({
            "title": candidate["normalized_text"],
            "title_bbox_dxf": candidate["bbox_dxf"],
            "identity": identity,
            "title_area_m2": value,
            "title_area_bbox_dxf": value_bbox,
            "title_source_handle": title_box.source_handle,
            "title_source_path": title_box.source_path,
            "title_area_source_handle": value_handle,
            "matching_board_rows": same_name,
            "compartmented_board_rows": compartmented,
            "sheet_relation": sheet_relation,
            "status": status,
            "sheet_id": candidate["sheet_id"],
            "space": candidate["space"],
        })
    result = {
        "coverage": "UNKNOWN",
        "sheets": parsed.sheets,
        "truncated": truncated,
        "candidates": candidates,
        "board_rows": rows,
        "observed_relations": relations,
    }
    if source_inventory is not None:
        result["source_inventory"] = source_inventory
    return result


def build_inventory(doc, parsed: ParsedDWG, max_candidates: int = 3000) -> dict:
    """Monta o inventário a partir do mesmo DXF guardado para o job."""
    hidden = set(parsed.hidden_layers)
    # A busca legada pode anexar textos de blocos ao snapshot sem handle.
    # A expansão abaixo lê esses blocos com posição e origem; mantê-los nos
    # dois caminhos duplicaria títulos e relações.
    direct_boxes = [box for box in parsed.text_boxes if box.source_handle]
    parsed_direct = replace(parsed, text_boxes=direct_boxes)
    block_boxes, block_scan = expanded_model_text(doc, hidden)
    for box in block_boxes:
        box.sheet_id = sheet_for_point(box.x_min, box.y_min, parsed.sheets)
    layout_boxes = direct_layout_text(doc, hidden)
    layout_block_boxes, layout_block_scans = expanded_layout_text(doc, hidden)
    sources = inventory_sources(doc, hidden, block_scan, parsed.sheets,
                                layout_block_scans)
    result = inventory_area_candidates(
        parsed_direct, max_candidates=max_candidates,
        extra_boxes=[*block_boxes, *layout_boxes, *layout_block_boxes],
        source_inventory=sources,
    )
    boxes = [box for box in [*direct_boxes, *block_boxes, *layout_boxes,
                             *layout_block_boxes]
             if box.layer not in hidden]
    result["view_candidates"] = view_candidates(boxes, normalize_cad_text)
    result["content_candidates"], content_truncated = calculation_candidates(
        boxes, normalize_cad_text, max_candidates=max_candidates,
    )
    result["content_candidates_truncated"] = content_truncated
    link_calculation_views(result["content_candidates"], result["view_candidates"])
    result["recalque_candidates"], result["recalque_candidates_truncated"] = (
        recalque_candidates(boxes, normalize_cad_text, max_candidates=max_candidates)
    )
    by_title = {(view["space"], view["title_source_handle"],
                 tuple(view["title_bbox_dxf"])): view["view_id"]
                for view in result["view_candidates"]}
    for relation in result["observed_relations"]:
        relation["view_id"] = by_title.get((
            relation["space"], relation["title_source_handle"],
            tuple(relation["title_bbox_dxf"])))
    result["text_counts"] = {
        "model_direct": len(direct_boxes),
        "model_blocks": len(block_boxes),
        "layout_direct": len(layout_boxes),
        "layout_blocks": len(layout_block_boxes),
    }
    if os.getenv("VISAO_INVENTARIO_DETALHES", "0") == "1":
        from .inventario_detalhes import detail_inventory

        result["detail_inventory"] = detail_inventory(
            boxes, normalize_cad_text, max_candidates=max_candidates,
        )
    return result
