"""Molduras candidatas do Model com borda completa e carimbo identificável."""

from __future__ import annotations

import math
import re


_FOLIO = re.compile(
    r"^(?:FOLHA(?:\s*:\s*|\s+\d{1,3}(?:/\d{1,3})?\s*|\s*)|"
    r"PRANCHA\s*:\s*|TAMANHO\s+FOLHA\s*)$",
    re.IGNORECASE,
)


def _markers(model, hidden: set[str]) -> tuple[list[dict], list[tuple[float, float]]]:
    markers = []
    text_points = []
    seen = set()
    for entity in model:
        if entity.dxf.get("layer", "0") in hidden:
            continue
        candidates = [entity]
        if entity.dxftype() == "INSERT":
            candidates = list(entity.attribs)
        for item in candidates:
            kind = item.dxftype()
            if kind not in ("TEXT", "MTEXT", "ATTRIB"):
                continue
            if item.dxf.get("layer", "0") in hidden:
                continue
            if kind == "ATTRIB" and item.dxf.get("flags", 0) & 1:
                continue
            try:
                point = item.dxf.insert
                text_points.append((point.x, point.y))
                raw = item.plain_text() if kind == "MTEXT" else item.dxf.text
                label = " ".join((raw or "").split())
                if not _FOLIO.fullmatch(label):
                    continue
                key = (round(point.x, 2), round(point.y, 2))
                if key in seen:
                    continue
                seen.add(key)
                markers.append({"x": point.x, "y": point.y, "handle": item.dxf.handle,
                                "label": label})
            except (AttributeError, ValueError, TypeError):
                continue
    return markers, text_points


def _rectangle_from_poly(entity) -> tuple[float, float, float, float] | None:
    kind = entity.dxftype()
    try:
        if kind == "LWPOLYLINE":
            if not entity.closed:
                return None
            points = [(x, y) for x, y in entity.get_points("xy")]
        elif kind == "POLYLINE":
            if not entity.is_closed:
                return None
            points = [(vertex.dxf.location.x, vertex.dxf.location.y)
                      for vertex in entity.vertices]
        else:
            return None
        if len(points) == 5 and points[0] == points[-1]:
            points.pop()
        if len(points) != 4:
            return None
        xs, ys = zip(*points)
        x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
        width, height = x1 - x0, y1 - y0
        if width <= 0 or height <= 0:
            return None
        tolerance = max(width, height) * 1e-5
        if not all(abs(a[0] - b[0]) <= tolerance or abs(a[1] - b[1]) <= tolerance
                   for a, b in zip(points, points[1:] + points[:1])):
            return None
        if not 0.45 <= width / height <= 2.2:
            return None
        return x0, y0, x1, y1
    except (AttributeError, ValueError, TypeError):
        return None


def _inside(marker: dict, bounds: tuple[float, float, float, float]) -> bool:
    x0, y0, x1, y1 = bounds
    return x0 <= marker["x"] <= x1 and y0 <= marker["y"] <= y1


def _minimum_widths(markers: list[dict]) -> list[float]:
    return [0.3 * min(math.hypot(m["x"] - other["x"], m["y"] - other["y"])
                      for j, other in enumerate(markers) if i != j)
            for i, m in enumerate(markers)]


def _line_rectangles(model, hidden: set[str], markers: list[dict], widths: list[float]):
    min_length = min(widths) * 0.45
    horizontal, vertical = [], []
    for entity in model.query("LINE"):
        layer = entity.dxf.get("layer", "0")
        if layer in hidden:
            continue
        start, end = entity.dxf.start, entity.dxf.end
        dx, dy = abs(end.x - start.x), abs(end.y - start.y)
        if dx >= min_length and dy <= max(dx * 1e-5, 1e-6):
            horizontal.append((layer, min(start.x, end.x), max(start.x, end.x),
                               (start.y + end.y) / 2, entity.dxf.handle))
        elif dy >= min_length and dx <= max(dy * 1e-5, 1e-6):
            vertical.append((layer, (start.x + end.x) / 2,
                             min(start.y, end.y), max(start.y, end.y), entity.dxf.handle))
    for marker, minimum in zip(markers, widths):
        mx, my = marker["x"], marker["y"]
        below = sorted((h for h in horizontal if h[1] < mx < h[2]
                        and h[3] < my and h[2] - h[1] >= minimum),
                       key=lambda h: my - h[3])[:100]
        above = sorted((h for h in horizontal if h[1] < mx < h[2]
                        and h[3] > my and h[2] - h[1] >= minimum),
                       key=lambda h: h[3] - my)[:100]
        near_vertical = [v for v in vertical if v[2] < my < v[3]
                         and v[3] - v[2] >= minimum * 0.45]
        for bottom in below:
            for top in above:
                if bottom[0] != top[0]:
                    continue
                x0, x1, y0, y1 = bottom[1], bottom[2], bottom[3], top[3]
                width, height = x1 - x0, y1 - y0
                if height <= 0 or not 0.45 <= width / height <= 2.2:
                    continue
                tolerance = max(width, height) * 1e-5
                if abs(top[1] - x0) > tolerance or abs(top[2] - x1) > tolerance:
                    continue
                edges = []
                for x in (x0, x1):
                    match = next((v for v in near_vertical if v[0] == bottom[0]
                                  and abs(v[1] - x) <= tolerance
                                  and abs(v[2] - y0) <= tolerance
                                  and abs(v[3] - y1) <= tolerance), None)
                    if match is None:
                        break
                    edges.append(match[4])
                if len(edges) == 2:
                    yield (x0, y0, x1, y1), [bottom[4], top[4], *edges]


def _covered_length(intervals: list[tuple[float, float]], start: float, end: float) -> float:
    """Mede a borda coberta sem contar segmentos duplicados duas vezes."""
    ordered = sorted((max(start, a), min(end, b)) for a, b in intervals
                     if b > start and a < end)
    length = 0.0
    current_start = current_end = None
    for a, b in ordered:
        if current_end is None or a > current_end:
            if current_end is not None:
                length += current_end - current_start
            current_start, current_end = a, b
        else:
            current_end = max(current_end, b)
    if current_end is not None:
        length += current_end - current_start
    return length


def _block_border(block, hidden: set[str]):
    """Encontra contorno de prancha, inclusive quando uma lateral tem recorte."""
    groups: dict[str, tuple[list, list]] = {}
    lines = list(block.query("LINE"))
    if not 4 <= len(lines) <= 200:
        return None
    for entity in lines:
        layer = entity.dxf.get("layer", "0")
        if layer in hidden:
            continue
        a, b = entity.dxf.start, entity.dxf.end
        dx, dy = abs(b.x - a.x), abs(b.y - a.y)
        horizontal, vertical = groups.setdefault(layer, ([], []))
        if dx > 0 and dy <= max(dx * 1e-5, 1e-6):
            horizontal.append((min(a.x, b.x), max(a.x, b.x), (a.y + b.y) / 2,
                               entity.dxf.handle))
        elif dy > 0 and dx <= max(dy * 1e-5, 1e-6):
            vertical.append(((a.x + b.x) / 2, min(a.y, b.y), max(a.y, b.y),
                             entity.dxf.handle))
    options = []
    for horizontal, vertical in groups.values():
        for bottom in sorted(horizontal, key=lambda line: line[1] - line[0], reverse=True)[:16]:
            for top in horizontal:
                x0, x1, y0 = bottom[:3]
                y1 = top[2]
                width, height = x1 - x0, y1 - y0
                if height <= 0 or not 0.45 <= width / height <= 2.2:
                    continue
                tolerance = width * 0.02
                if abs(top[0] - x0) > tolerance or abs(top[1] - x1) > tolerance:
                    continue
                left = [v for v in vertical if abs(v[0] - x0) <= tolerance]
                right = [v for v in vertical if abs(v[0] - x1) <= tolerance]
                if (_covered_length([(v[1], v[2]) for v in left], y0, y1) < height * 0.7
                        or _covered_length([(v[1], v[2]) for v in right], y0, y1) < height * 0.7):
                    continue
                sources = [bottom[3], top[3], *[v[3] for v in left + right]]
                options.append((width * height, (min(x0, top[0]), y0,
                                               max(x1, top[1]), y1), sources))
    if not options:
        return None
    _, bounds, sources = max(options, key=lambda value: value[0])
    return bounds, list(dict.fromkeys(sources))


def _block_rectangles(doc, hidden: set[str]):
    """Aplica o contorno do bloco ao INSERT real no Model."""
    definitions = {}
    for insert in doc.modelspace().query("INSERT"):
        if insert.dxf.get("layer", "0") in hidden:
            continue
        name = insert.dxf.name
        if name not in definitions:
            try:
                definitions[name] = _block_border(doc.blocks.get(name), hidden)
            except KeyError:
                definitions[name] = None
        definition = definitions[name]
        if definition is None:
            continue
        local_bounds, sources = definition
        x0, y0, x1, y1 = local_bounds
        try:
            transform = insert.matrix44()
            corners = [transform.transform((x, y, 0))
                       for x, y in ((x0, y0), (x0, y1), (x1, y0), (x1, y1))]
        except (ValueError, ZeroDivisionError):
            continue
        xs, ys = [p.x for p in corners], [p.y for p in corners]
        bounds = min(xs), min(ys), max(xs), max(ys)
        yield bounds, [insert.dxf.handle, *sources]


def geometric_model_frames(doc) -> list[dict]:
    """Exige borda retangular completa e um único identificador dentro dela.

    Usa a distância entre carimbos para rejeitar apenas a célula do carimbo.
    Não afirma cobertura do desenho nem classifica as vistas internas.
    """
    model = doc.modelspace()
    hidden = {layer.dxf.name for layer in doc.layers if layer.is_off() or layer.is_frozen()}
    markers, text_points = _markers(model, hidden)
    if len(markers) < 2:
        return []
    widths = _minimum_widths(markers)
    candidates: list[tuple[tuple[float, float, float, float], list[str], str]] = []
    for entity in model:
        if entity.dxf.get("layer", "0") in hidden:
            continue
        bounds = _rectangle_from_poly(entity)
        if bounds:
            candidates.append((bounds, [entity.dxf.handle], "direct"))
    candidates.extend((bounds, handles, "direct")
                      for bounds, handles in _line_rectangles(model, hidden, markers, widths))
    candidates.extend((bounds, handles, "block_border")
                      for bounds, handles in _block_rectangles(doc, hidden))
    by_marker: dict[str, list[tuple[tuple[float, float, float, float], list[str], str]]] = {}
    for bounds, handles, kind in candidates:
        matched = [i for i, marker in enumerate(markers) if _inside(marker, bounds)]
        if len(matched) != 1:
            continue
        index = matched[0]
        x0, y0, x1, y1 = bounds
        if x1 - x0 < widths[index] or y1 - y0 < widths[index] * 0.45:
            continue
        by_marker.setdefault(markers[index]["handle"], []).append((bounds, handles, kind))
    frames = []
    for handle, options in by_marker.items():
        bounds, sources, kind = max(options, key=lambda pair: (pair[0][2] - pair[0][0])
                                    * (pair[0][3] - pair[0][1]))
        x0, y0, x1, y1 = bounds
        # Uma célula do carimbo também pode ser retangular. Folha com pouco
        # conteúdo só passa quando o bloco comprova o contorno extenso.
        minimum_texts = 10 if kind == "block_border" else 30
        if sum(x0 <= x <= x1 and y0 <= y <= y1 for x, y in text_points) < minimum_texts:
            continue
        frames.append({
            "sheet_id": f"MODEL_GEOMETRY:{handle}",
            "source_handle": handle,
            "source_handles": sources,
            "name": next(marker["label"] for marker in markers if marker["handle"] == handle),
            "bbox_dxf": list(bounds),
            "source": "Model",
        })
    return frames
