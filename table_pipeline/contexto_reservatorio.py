"""Contexto de corte para recortes de volume sem título de vista visível."""
import re
import hashlib
import os
import math

from .contexto_titulos import expand_title_context, title_candidates, visible_titles

_RESERVOIR = re.compile(r"RESERV(?:A|ATORIO)|\bR\.?\s*T\.?\s*I\b")
_VOLUME = re.compile(r"\d(?:[.,]\d+)?\s*M[³3]\b")
_SECTION = re.compile(r"^CORTE\s+[A-Z0-9]+\s*[-/]\s*[A-Z0-9]+$")


def reservoir_section_region(index, region, count_entities, **limits):
    """Seleciona por conteúdo e geometria, sem código de projeto ou golden."""
    titles = title_candidates(index.texts)
    if visible_titles(titles, region)["titles"]:
        return tuple(region), {"status": "EXISTING_TITLE"}
    source = index.region(region)
    if source["source_scan_truncated"] or source["region_texts_truncated"] or source["source_issue_count"]:
        return tuple(region), {"status": "UNVERIFIED_TEXT_SOURCE"}
    texts = " ".join(n["normalized_text"] for n in source["texts"] if n["clip_state"] == "FULL")
    if not _RESERVOIR.search(texts) or not _VOLUME.search(texts):
        return tuple(region), {"status": "NO_RESERVOIR_VOLUME"}
    sections = [t for t in titles if _SECTION.fullmatch(t["normalized_text"])]
    limits = {**limits, "max_extra_titles": 1}
    expanded, audit = expand_title_context(region, sections, count_entities, **limits)
    audit["status"] = "CONTEXT_RECOVERED" if expanded != tuple(region) else "NO_SAFE_EXTENSION"
    return expanded, audit


def render_reservoir_sections(doc, rendered, source_names, index):
    """Emite complementos exclusivos de hidrantes e mantém todos os PNGs originais."""
    from ezdxf import bbox
    from ezdxf.addons.drawing.config import ColorPolicy
    from dxf_render import filter_entities_by_bbox, build_config, suggest_lineweight
    from .pipeline import _render_um, legible_dpi, _medir_escala_texto
    from .proveniencia_textos import render_provenance

    limits = dict(max_distance_heights=float(os.getenv("VISAO_CORTE_RESERVATORIO_DISTANCIA_TH", "20")),
                  max_area_ratio=float(os.getenv("VISAO_CORTE_RESERVATORIO_AREA_MAX", "2")),
                  max_entities=int(os.getenv("VISAO_CORTE_RESERVATORIO_ENTIDADES_MAX", "8000")),
                  max_candidates=int(os.getenv("VISAO_CORTE_RESERVATORIO_CANDIDATOS_MAX", "8")))
    max_images = int(os.getenv("VISAO_CORTE_RESERVATORIO_IMAGENS_MAX", "1"))
    if max_images < 1 or any(not math.isfinite(v) or v <= 0 for v in limits.values()) or limits["max_area_ratio"] < 1:
        raise ValueError("Limites dos complementos do reservatório devem ser positivos e finitos")
    cache = bbox.Cache()
    fallback = _medir_escala_texto(doc.modelspace())
    outputs, attempts = [], []
    for source in rendered:
        if source["name"] not in source_names:
            continue
        p = source.get("provenance") or {}
        if p.get("kind") != "RENDER_TEXT_SOURCE":
            continue
        original = tuple(p["rendered_bbox_dxf"])
        def count(region):
            return len(list(filter_entities_by_bbox(doc.modelspace(), region, cache=cache)))
        region, audit = reservoir_section_region(index, original, count, **limits)
        attempts.append({"source_file": source["name"], **audit})
        if region == original:
            continue
        component = source["bbox"]
        heights = sorted(n["bbox_wcs"][3] - n["bbox_wcs"][1] for n in index.texts
                         if component[0] <= n["bbox_wcs"][0] <= component[2]
                         and component[1] <= n["bbox_wcs"][1] <= component[3])
        height = heights[int(len(heights)*.25)] if heights else fallback
        config = build_config(color_policy=ColorPolicy.BLACK,
            min_lineweight=suggest_lineweight(max(component[2]-component[0], component[3]-component[1], fallback), 200),
            lineweight_scaling=1)
        png = _render_um(doc, region, legible_dpi(height), config, cache)
        if png is None:
            attempts[-1]["status"] = "RENDER_FAILED"
            continue
        provenance = render_provenance(index, region, png, component)
        provenance["view_titles"] = visible_titles(title_candidates(index.texts), region)
        provenance["reservoir_section_context"] = {
            **audit, "source_file": source["name"],
            "source_image_sha256": hashlib.sha256(source["png"]).hexdigest(),
        }
        outputs.append({**source, "name": f"reservatorio_contexto_{len(outputs)+1:02}.png",
                        "png": png, "provenance": provenance})
        if len(outputs) >= max_images:
            break
    return outputs, {"version": 1, "status": "COMPLETED", "attempts": attempts,
                     "limits": {**limits, "max_images": max_images}, "coverage": "UNKNOWN"}
