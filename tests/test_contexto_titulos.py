"""Títulos recuperados são contexto, nunca propriedade inferida por proximidade."""
import unittest

from table_pipeline.contexto_titulos import expand_title_context, title_candidates, visible_titles


def node(text, bounds, handle="A"):
    return dict(text=text, normalized_text=text, bbox_wcs=bounds, source_handle=handle,
                source_path=[handle], space="Model")


class TitleContextTests(unittest.TestCase):
    def test_expands_to_nearby_title_and_preserves_original_window(self):
        region, audit = expand_title_context([0, 0, 10, 10], [node("CORTE B-B", [1, -2, 4, -1])], lambda _: 10)
        self.assertEqual(region, (0, -3, 10, 10))
        self.assertEqual(audit["attempts"][0]["status"], "INCLUDED")
        self.assertEqual(audit["ownership"], "UNKNOWN")

    def test_existing_title_does_not_change_pixels_or_bounds(self):
        region, audit = expand_title_context([0, 0, 10, 10], [node("PLANTA", [1, 1, 4, 2])], lambda _: 10)
        self.assertEqual(region, (0, 0, 10, 10))
        self.assertEqual(audit["attempts"], [])

    def test_rejects_diagonal_and_distant_titles(self):
        for bounds in [[11, -2, 15, -1], [1, -50, 4, -49]]:
            region, audit = expand_title_context([0, 0, 10, 10], [node("CORTE", bounds)], lambda _: 1)
            self.assertEqual(region, (0, 0, 10, 10))
            self.assertEqual(audit["attempts"], [])

    def test_hard_limits_preserve_original(self):
        titles = [node("CORTE", [1, -8, 4, -7])]
        for kwargs, count, reason in [({"max_area_ratio": 1.1}, 0, "AREA_LIMIT"), ({}, 8001, "ENTITY_LIMIT")]:
            region, audit = expand_title_context([0, 0, 10, 10], titles, lambda _: count, **kwargs)
            self.assertEqual(region, (0, 0, 10, 10))
            self.assertEqual(audit["attempts"][0]["status"], reason)

    def test_title_limit_and_partial_visibility_are_explicit(self):
        titles = [node("CORTE A", [1, 1, 4, 2]), node("PLANTA", [1, 4, 4, 5], "B"),
                  node("ISOMETRICO", [9, 1, 15, 2], "C")]
        result = visible_titles(titles, [0, 0, 10, 10], max_titles=1)
        self.assertEqual([t["source_handle"] for t in result["titles"]], ["A"])
        self.assertTrue(result["truncated"])
        self.assertEqual(result["ownership"], "UNKNOWN")

    def test_source_filter_excludes_layout_body_text_and_invalid_geometry(self):
        layout = node("CORTE", [0, 0, 3, 1]);layout["space"] = "Layout1"
        selected = title_candidates([layout, node("NOTA CORTE B-B", [0, 0, 3, 1]),
                                     node("CORTE", [0, 0, 0, 1]), node("ISOMETRICO DE HIDRANTES", [1, 1, 9, 2])])
        self.assertEqual(len(selected), 1)

    def test_invalid_limits_fail_early(self):
        with self.assertRaises(ValueError):expand_title_context([0, 0, 0, 10], [], lambda _: 0)
        with self.assertRaises(ValueError):expand_title_context([0, 0, 10, 10], [], lambda _: 0, max_area_ratio=.5)
