"""Inventário das fontes CAD lidas e das fontes que ainda exigem conferência."""

from __future__ import annotations

import os
from collections import Counter

from .geometry import TextBox, _caixa, collect_text_boxes
from .folhas import sheet_for_point


OPAQUE_TYPES = frozenset({
    "OLE2FRAME", "ACAD_TABLE", "ACAD_PROXY_ENTITY", "IMAGE",
    "PDFUNDERLAY", "DWFUNDERLAY", "DGNUNDERLAY", "MULTILEADER",
    "DIMENSION",
})


def _visible(entity, hidden: set[str]) -> bool:
    return entity.dxf.get("layer", "0") not in hidden


def _text_box(entity, *, space: str, path: list[str]) -> TextBox | None:
    kind = entity.dxftype()
    if kind not in ("TEXT", "MTEXT", "ATTRIB"):
        return None
    try:
        if kind == "MTEXT":
            raw = entity.dxf.get("text", "")
            height = float(entity.dxf.get("char_height", 0)) or 1.0
        else:
            raw = entity.dxf.get("text", "")
            height = float(entity.dxf.get("height", 0)) or 1.0
        point = entity.dxf.insert
        box = _caixa(raw, point.x, point.y, height, 0.62)
        if box is None:
            return None
        box.layer = entity.dxf.get("layer", "0")
        box.space = space
        box.source_handle = path[0] if path else entity.dxf.get("handle")
        box.source_path = path
        return box
    except (AttributeError, TypeError, ValueError):
        return None


def _expanded_insert_text(layout, hidden: set[str], space: str) -> tuple[list[TextBox], dict]:
    """Lê TEXT/MTEXT/ATTRIB de INSERTs sem explodir o arquivo original.

    A posição é a transformação efetiva da instância. O caminho de handles
    distingue duas inserções do mesmo bloco. Falhas e tetos ficam explícitos.
    """
    max_depth = int(os.getenv("VISAO_INVENTARIO_MAX_NIVEL_BLOCO", "4"))
    max_boxes = int(os.getenv("VISAO_INVENTARIO_MAX_TEXTOS_BLOCO", "50000"))
    if max_depth < 1 or max_boxes < 1:
        raise ValueError("Limites do inventário de blocos devem ser positivos")
    boxes: list[TextBox] = []
    skipped: Counter[str] = Counter()
    recovered_inserts = []
    failed_text_sources = []
    visited_inserts = 0

    def walk(insert, path: list[str], depth: int) -> None:
        nonlocal visited_inserts
        visited_inserts += 1
        if depth > max_depth:
            skipped["BLOCK_DEPTH_LIMIT"] += 1
            return
        if not _visible(insert, hidden):
            return
        for attr in insert.attribs:
            if attr.dxf.get("flags", 0) & 1 or not _visible(attr, hidden):
                continue
            if len(boxes) >= max_boxes:
                skipped["BLOCK_TEXT_LIMIT"] += 1
                return
            origin = attr.dxf.get("handle")
            box = _text_box(attr, space=space, path=[*path, origin] if origin else path)
            if box:
                boxes.append(box)

        start_virtual = len(boxes)

        def on_skip(entity, reason):
            if entity.dxftype() in ("TEXT", "MTEXT", "ATTRIB", "INSERT"):
                skipped["BLOCK_TRANSFORM_FAILED"] += 1

        try:
            for virtual in insert.virtual_entities(skipped_entity_callback=on_skip):
                if len(boxes) >= max_boxes:
                    skipped["BLOCK_TEXT_LIMIT"] += 1
                    return
                if not _visible(virtual, hidden):
                    continue
                source = virtual.source_of_copy
                origin = source.dxf.get("handle") if source else None
                child_path = [*path, origin] if origin else path
                if virtual.dxftype() == "INSERT":
                    walk(virtual, child_path, depth + 1)
                else:
                    box = _text_box(virtual, space=space, path=child_path)
                    if box:
                        boxes.append(box)
        except (AttributeError, KeyError, TypeError, ValueError, ZeroDivisionError):
            # Uma HATCH/DIMENSION defeituosa pode interromper o gerador antes
            # dos textos seguintes. Repete apenas TEXT/MTEXT/INSERT da definição.
            del boxes[start_virtual:]
            try:
                block = layout.doc.blocks.get(insert.dxf.name)
                matrix = insert.matrix44()
            except (AttributeError, KeyError, TypeError, ValueError, ZeroDivisionError):
                skipped["BLOCK_EXPANSION_FAILED"] += 1
                failed_text_sources.append(path)
                return
            skipped["BLOCK_GEOMETRY_FALLBACK"] += 1
            recovered_inserts.append(path)
            for source in block:
                if source.dxftype() not in ("TEXT", "MTEXT", "INSERT"):
                    continue
                if len(boxes) >= max_boxes:
                    skipped["BLOCK_TEXT_LIMIT"] += 1
                    return
                origin = source.dxf.get("handle")
                child_path = [*path, origin] if origin else path
                try:
                    transformed = source.copy()
                    transformed.transform(matrix)
                    if transformed.dxftype() == "INSERT":
                        walk(transformed, child_path, depth + 1)
                    else:
                        box = _text_box(transformed, space=space, path=child_path)
                        if box and _visible(transformed, hidden):
                            boxes.append(box)
                except (AttributeError, KeyError, TypeError, ValueError, ZeroDivisionError):
                    skipped["BLOCK_TEXT_TRANSFORM_FAILED"] += 1
                    failed_text_sources.append(child_path)

    for insert in layout.query("INSERT"):
        handle = insert.dxf.get("handle")
        instances = insert.multi_insert() if insert.mcount > 1 else (insert,)
        for instance in instances:
            walk(instance, [handle] if handle else [], 1)
    return boxes, {
        "block_text_count": len(boxes),
        "visited_inserts": visited_inserts,
        "skipped": dict(skipped),
        "recovered_inserts": recovered_inserts[:20],
        "failed_text_sources": failed_text_sources[:20],
        "truncated": bool(skipped["BLOCK_TEXT_LIMIT"]),
    }


def expanded_model_text(doc, hidden: set[str]) -> tuple[list[TextBox], dict]:
    """Lê textos de blocos inseridos no Model com origem de cada instância."""
    return _expanded_insert_text(doc.modelspace(), hidden, "Model")


def expanded_layout_text(doc, hidden: set[str]) -> tuple[list[TextBox], dict]:
    """Lê textos de blocos do papel sem misturá-los com coordenadas do Model."""
    boxes = []
    scans = {}
    for layout in doc.layouts:
        if layout.name == "Model":
            continue
        found, scan = _expanded_insert_text(layout, hidden, layout.name)
        for box in found:
            box.sheet_id = f"LAYOUT:{layout.name}"
        boxes.extend(found)
        scans[layout.name] = scan
    return boxes, scans


def inventory_sources(doc, hidden: set[str], block_scan: dict,
                      frames: list[dict] | None = None,
                      layout_block_scans: dict | None = None) -> dict:
    """Conta fontes por espaço e registra conteúdo não interpretado."""
    spaces = []
    opaque = []
    for layout in doc.layouts:
        name = layout.name
        counts = Counter(entity.dxftype() for entity in layout if _visible(entity, hidden))
        viewports = []
        for entity in layout.query("VIEWPORT"):
            if not _visible(entity, hidden) or entity.dxf.get("id", 1) <= 1:
                continue
            center = entity.dxf.get("center")
            width = entity.dxf.get("width")
            height = entity.dxf.get("height")
            model_bounds = None
            try:
                model_bounds = list(entity.get_modelspace_limits())
            except (AttributeError, TypeError, ValueError, ZeroDivisionError):
                pass
            viewports.append({
                "handle": entity.dxf.get("handle"),
                "id": entity.dxf.get("id"),
                "status": entity.dxf.get("status"),
                "paper_bbox_dxf": ([center.x - width / 2, center.y - height / 2,
                                    center.x + width / 2, center.y + height / 2]
                                   if center is not None and width and height else None),
                "model_bbox_dxf": model_bounds,
                "view_twist_degrees": entity.dxf.get("view_twist_angle", 0),
                "top_view": entity.is_top_view,
                "mapping_state": "UNVALIDATED",
            })
        spaces.append({"name": name, "entity_types": dict(counts),
                       "active_viewports": viewports,
                       "text_read_state": "DIRECT_AND_BLOCKS"})
        for entity in layout:
            if not _visible(entity, hidden) or entity.dxftype() not in OPAQUE_TYPES:
                continue
            bounds = None
            try:
                if entity.dxftype() == "OLE2FRAME":
                    extent = entity.bbox()
                    if extent.has_data:
                        bounds = [extent.extmin.x, extent.extmin.y,
                                  extent.extmax.x, extent.extmax.y]
            except (AttributeError, TypeError, ValueError):
                pass
            if name == "Model":
                sheet = (sheet_for_point((bounds[0] + bounds[2]) / 2,
                                         (bounds[1] + bounds[3]) / 2, frames or [])
                         if bounds else None)
            else:
                sheet = f"LAYOUT:{name}"
            opaque.append({"space": name, "type": entity.dxftype(),
                           "handle": entity.dxf.get("handle"), "bbox_dxf": bounds,
                           "sheet_id": sheet, "read_state": "OPAQUE"})
        for insert in layout.query("INSERT"):
            if not _visible(insert, hidden):
                continue
            try:
                block = doc.blocks.get(insert.dxf.name)
                external = block.block_record.is_xref
            except (AttributeError, KeyError):
                external = True
            if external:
                opaque.append({"space": name, "type": "XREF_INSERT",
                               "handle": insert.dxf.get("handle"), "bbox_dxf": None,
                               "sheet_id": f"LAYOUT:{name}" if name != "Model" else None,
                               "read_state": "OPAQUE"})
    return {"spaces": spaces, "opaque_sources": opaque,
            "opaque_count": len(opaque), "block_scan": block_scan,
            "layout_block_scans": layout_block_scans or {}}


def direct_layout_text(doc, hidden: set[str]) -> list[TextBox]:
    boxes = []
    for layout in doc.layouts:
        if layout.name == "Model":
            continue
        for box in collect_text_boxes(layout):
            # A flag legada também expande INSERTs, porém sem origem. Eles
            # entram pelo caminho de blocos com source_path logo depois.
            if not box.source_handle:
                continue
            if box.layer in hidden:
                continue
            box.space = layout.name
            box.sheet_id = f"LAYOUT:{layout.name}"
            if box.source_handle:
                box.source_path = [box.source_handle]
            boxes.append(box)
    return boxes
