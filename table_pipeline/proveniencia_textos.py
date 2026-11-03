"""Textos de origem associados à janela realmente renderizada, sem inferir conformidade."""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass

from ezdxf import bbox
from ezdxf.lldxf.const import DXFError

from .inventario_areas import normalize_cad_text


def _intersects(a, b):
    return a[0] <= b[2] and a[2] >= b[0] and a[1] <= b[3] and a[3] >= b[1]


def _contained(a, b):
    return b[0] <= a[0] <= a[2] <= b[2] and b[1] <= a[1] <= a[3] <= b[3]


@dataclass
class TextEvidenceIndex:
    texts: list[dict]
    issues: list[dict]
    truncated: bool

    @classmethod
    def build(cls, doc, *, max_depth=6, max_texts=100000, max_instances=100000):
        if max_depth < 1 or max_texts < 1 or max_instances < 1:
            raise ValueError("Limites da proveniência devem ser positivos")
        hidden = {layer.dxf.name for layer in doc.layers if layer.is_off() or layer.is_frozen()}
        texts, issues = [], []
        truncated = False
        instances_read = 0
        cache = bbox.Cache()

        def visible(entity, inherited_layer):
            layer = entity.dxf.get('layer', '0')
            effective = inherited_layer if layer == '0' and inherited_layer else layer
            return effective not in hidden and not entity.dxf.get('invisible', 0), effective

        def add(entity, path, layer):
            nonlocal truncated
            if len(texts) >= max_texts:
                truncated = True
                return
            if entity.dxftype() == 'ATTRIB' and entity.dxf.get('flags', 0) & 1:
                return
            try:
                raw = entity.plain_text() if entity.dxftype() == 'MTEXT' else entity.dxf.text
                if not raw.strip():
                    return
                extent = bbox.extents([entity], fast=True, cache=cache)
                if not extent.has_data:
                    issues.append(dict(code='TEXT_BBOX_UNAVAILABLE', source_path=path))
                    return
                bounds = [extent.extmin.x, extent.extmin.y, extent.extmax.x, extent.extmax.y]
                if not all(math.isfinite(v) for v in bounds):
                    raise ValueError('Coordenada de texto não finita')
                point = entity.dxf.insert
                if entity.dxftype() != 'MTEXT':
                    point = entity.ocs().to_wcs(point)
                texts.append(dict(text=raw, normalized_text=normalize_cad_text(raw),
                    source_type=entity.dxftype(), source_handle=path[-1] if path else None,
                    source_path=path, layer=layer, space='Model', bbox_wcs=bounds,
                    insert_wcs=[point.x, point.y, point.z]))
            except (DXFError, AttributeError, TypeError, ValueError, ZeroDivisionError) as exc:
                issues.append(dict(code='TEXT_READ_FAILED', source_path=path, error_type=type(exc).__name__))

        def walk_insert(insert, path, depth, inherited_layer):
            nonlocal instances_read, truncated
            if truncated:
                return
            if instances_read >= max_instances:
                issues.append(dict(code='BLOCK_INSTANCE_LIMIT', source_path=path))
                truncated = True
                return
            instances_read += 1
            if depth > max_depth:
                issues.append(dict(code='BLOCK_DEPTH_LIMIT', source_path=path))
                return
            allowed, layer = visible(insert, inherited_layer)
            if not allowed:
                return
            try:
                block = doc.blocks.get(insert.dxf.name)
                if block.block_record.is_xref:
                    issues.append(dict(code='XREF_UNREAD', source_path=path))
                    return
                matrix = insert.matrix44()
                for attr in insert.attribs:
                    allowed, attr_layer = visible(attr, layer)
                    if allowed:
                        source = attr.source_of_copy or attr
                        add(attr, path + [source.dxf.get('handle') or 'ATTRIB'], attr_layer)
                for source in block:
                    if truncated:
                        return
                    if source.dxftype() not in {'TEXT', 'MTEXT', 'INSERT'}:
                        continue
                    allowed, child_layer = visible(source, layer)
                    if not allowed:
                        continue
                    child_path = path + [source.dxf.get('handle') or source.dxftype()]
                    try:
                        transformed = source.copy()
                        transformed.transform(matrix)
                        if transformed.dxftype() == 'INSERT':
                            walk_insert(transformed, child_path, depth + 1, child_layer)
                        else:
                            add(transformed, child_path, child_layer)
                    except (DXFError, AttributeError, TypeError, ValueError, ZeroDivisionError) as exc:
                        issues.append(dict(code='TEXT_TRANSFORM_FAILED', source_path=child_path,
                                           error_type=type(exc).__name__))
            except (DXFError, AttributeError, KeyError, TypeError, ValueError, ZeroDivisionError) as exc:
                issues.append(dict(code='BLOCK_READ_FAILED', source_path=path, error_type=type(exc).__name__))

        for entity in doc.modelspace():
            if truncated:
                break
            allowed, layer = visible(entity, None)
            if not allowed:
                continue
            path = [entity.dxf.get('handle') or entity.dxftype()]
            if entity.dxftype() == 'INSERT':
                instances = entity.multi_insert() if entity.mcount > 1 else [entity]
                for i, instance in enumerate(instances):
                    if truncated:
                        break
                    instance_path = path + [f'INSTANCE:{i}'] if entity.mcount > 1 else path
                    walk_insert(instance, instance_path, 1, layer)
            elif entity.dxftype() in {'TEXT', 'MTEXT', 'ATTRIB'}:
                add(entity, path, layer)
        return cls(texts, issues, truncated)

    def region(self, bounds, *, max_texts=1500):
        if len(bounds) != 4 or not all(math.isfinite(v) for v in bounds):
            raise ValueError('Janela de renderização inválida')
        if bounds[0] >= bounds[2] or bounds[1] >= bounds[3] or max_texts < 1:
            raise ValueError('Janela ou limite de textos inválido')
        found = [t for t in self.texts if _intersects(t['bbox_wcs'], bounds)]
        return dict(version=1, coordinate_system='WCS', space='Model',
            rendered_bbox_dxf=list(bounds), extraction='DXF_TEXT_NOT_OCR',
            coverage='UNKNOWN', source_scan_truncated=self.truncated,
            region_texts_truncated=len(found) > max_texts,
            source_issue_count=len(self.issues), source_issues=self.issues[:20],
            texts=[dict(t, clip_state='FULL' if _contained(t['bbox_wcs'], bounds) else 'PARTIAL')
                   for t in found[:max_texts]],
            text_count=len(found), visual_legibility='NOT_VERIFIED')


def render_provenance(index, region, png, component_bounds, *, max_texts=1500):
    result=index.region(region, max_texts=max_texts)
    result.update(kind='RENDER_TEXT_SOURCE', image_sha256=hashlib.sha256(png).hexdigest(),
                  component_bbox_dxf=list(component_bounds))
    return result
