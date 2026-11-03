"""Referências CAD explícitas do Model, sem atribuir propriedade de vista."""
import hashlib
import os
import re
import math

from ezdxf import bbox
from ezdxf.lldxf.const import DXFError

from .inventario_areas import normalize_cad_text


def _inside(bounds, region):
    return region[0] <= bounds[0] <= bounds[2] <= region[2] and region[1] <= bounds[1] <= bounds[3] <= region[3]


def named_recalque_references(doc):
    """Somente INSERTs superiores com nome explícito, nunca cobertura de símbolos."""
    max_scan = int(os.getenv("VISAO_RECALQUE_REFERENCIAS_MAX_INSERTS", "100000"))
    max_refs = int(os.getenv("VISAO_RECALQUE_REFERENCIAS_MAX_OBJETOS", "128"))
    if max_scan < 1 or max_refs < 1:
        raise ValueError("Limites das referências de recalque devem ser positivos")
    hidden = {layer.dxf.name for layer in doc.layers if layer.is_off() or layer.is_frozen()}
    refs, issues, truncated = [], [], False
    cache = bbox.Cache()
    for index, entity in enumerate(doc.modelspace().query("INSERT")):
        if index >= max_scan:
            truncated = True
            break
        name = entity.dxf.name
        normalized = normalize_cad_text(name.replace("_", " ").replace("-", " ").replace(".", " "))
        if (not re.search(r"\bRECALQUE\b", normalized)
                or re.match(r"^(?:DET|DETALHE|LEGE|LEGENDA)\b", normalized)
                or entity.dxf.layer in hidden or entity.dxf.get("invisible", 0)):
            continue
        if len(refs) >= max_refs:
            truncated = True
            break
        try:
            if entity.mcount > 1:
                issues.append({"source_handle": entity.dxf.handle, "code": "ARRAY_REFERENCE_UNSUPPORTED"})
                continue
            if doc.blocks.get(name).block_record.is_xref:
                issues.append({"source_handle": entity.dxf.handle, "code": "XREF_UNREAD"})
                continue
            extent = bbox.extents([entity], fast=True, cache=cache)
            if not extent.has_data:
                issues.append({"source_handle": entity.dxf.handle, "code": "OBJECT_BOUNDS_UNKNOWN"})
                continue
            bounds = [extent.extmin.x, extent.extmin.y, extent.extmax.x, extent.extmax.y]
            if not all(math.isfinite(v) for v in bounds) or bounds[0] >= bounds[2] or bounds[1] >= bounds[3]:
                issues.append({"source_handle": entity.dxf.handle, "code": "OBJECT_BOUNDS_UNKNOWN"})
                continue
            refs.append({"name": name, "source_handle": entity.dxf.handle,
                         "source_path": [entity.dxf.handle], "space": "Model",
                         "bbox_wcs": bounds})
        except (DXFError, KeyError, AttributeError, TypeError, ValueError, ZeroDivisionError) as exc:
            issues.append({"source_handle": entity.dxf.handle, "code": "OBJECT_READ_FAILED",
                           "error_type": type(exc).__name__})
    return {"references": refs, "issues": issues, "truncated": truncated,
            "scope": "TOP_LEVEL_MODEL_INSERTS_WITH_EXPLICIT_NAMES", "coverage": "UNKNOWN"}


def annotate_recalque_views(doc, rendered, source_names, text_index):
    references = named_recalque_references(doc)
    report = {"version": 1, "status": "COMPLETED", "eligible_files": [], **references}
    if references["truncated"] or references["issues"] or text_index.truncated or text_index.issues:
        return report
    titles = [n for n in text_index.texts
              if re.match(r"^(?:ISOMETRICO|PERSPECTIVA ISOMETRICA)\b", n["normalized_text"])
              and len(n["normalized_text"]) <= 140]
    for image in rendered:
        if image["name"] not in source_names:
            continue
        p = image.get("provenance") or {}
        region = p.get("rendered_bbox_dxf")
        if not region:
            continue
        objects = [r for r in references["references"] if _inside(r["bbox_wcs"], region)]
        visible = [t for t in titles if _inside(t["bbox_wcs"], region)]
        if not objects or not visible:
            continue
        p["recalque_view_context"] = {
            "version": 1, "image_sha256": hashlib.sha256(image["png"]).hexdigest(),
            "references": objects, "titles": [{k: t[k] for k in (
                "text", "source_handle", "source_path", "bbox_wcs", "space")} for t in visible[:8]],
            "view_ownership": "UNKNOWN", "coverage": "UNKNOWN", "space": "Model",
        }
        image["provenance"] = p
        report["eligible_files"].append(image["name"])
    return report
