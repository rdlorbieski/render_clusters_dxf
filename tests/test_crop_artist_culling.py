"""Filtrar formas fora do recorte preserva pixels e a figura compartilhada."""
import io
import unittest
from unittest.mock import patch

import numpy as np
from matplotlib.axes import Axes
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.patches import PathPatch
from matplotlib.path import Path
from matplotlib.transforms import Affine2D

from dxf_render import _FixedViewportAxes


def figure():
    fig = Figure(figsize=(4, 4))
    ax = fig.add_subplot(1, 1, 1, axes_class=_FixedViewportAxes)
    ax.set_aspect('equal', adjustable='box')
    ax.set_axis_off()
    fig.subplots_adjust(left=0, right=1, top=1, bottom=0)
    return fig, ax


def filled_box(ax, x, y):
    artist = PathPatch(Path([(x, y), (x + 4, y), (x + 4, y + 4), (x, y + 4), (x, y)]),
                       linewidth=0, facecolor='black')
    ax.add_patch(artist)
    return artist


class CropArtistCullingTest(unittest.TestCase):
    def test_preserves_pixels_at_borders_across_windows_and_dpi(self):
        def render():
            fig, ax = figure()
            for x in range(-40, 200, 10):
                filled_box(ax, x, 30)
                ax.plot([x, x + 6], [12, 88], color='black', linewidth=3)
            ax.plot([-0.5, -0.5], [0, 100], color='black', linewidth=18,
                    solid_capstyle='projecting')
            ax.plot([-3, -3], [20, 40], marker='o', markersize=30, linewidth=0)
            ax.add_patch(PathPatch(Path([(-10, 30), (-20, 160), (120, -30), (110, 30)],
                                        [Path.MOVETO, Path.CURVE4, Path.CURVE4, Path.CURVE4]),
                                   linewidth=0, facecolor='black'))
            transformed = filled_box(ax, 0, 45)
            transformed.set_transform(Affine2D().translate(80, 0) + ax.transData)
            images = []
            for region, dpi in [((0, 0, 100, 100), 100), ((80, 0, 180, 100), 200),
                                ((0, 0, 100, 100), 150), ((0, 0, 200, 100), 100)]:
                x0, y0, x1, y1 = region
                fig.set_size_inches((x1 - x0) / 25, (y1 - y0) / 25)
                ax.set_xlim(x0, x1)
                ax.set_ylim(y0, y1)
                output = io.BytesIO()
                fig.savefig(output, format='png', dpi=dpi, facecolor='white')
                images.append(output.getvalue())
            return images

        with patch.object(_FixedViewportAxes, '_children_in_crop', lambda self, renderer: self._children):
            previous = render()
        self.assertEqual(render(), previous)

    def test_skips_only_safe_shapes_outside_crop(self):
        fig, ax = figure()
        ax.set_xlim(0, 10)
        ax.set_ylim(0, 10)
        outside_fill = filled_box(ax, 100, 100)
        outside_line, = ax.plot([100, 101], [100, 101], color='black')
        marker, = ax.plot([100, 101], [100, 101], marker='o')
        unbounded, = ax.plot([100, 101], [100, 101], clip_on=False)
        children = ax._children
        with patch.object(outside_fill, 'draw', wraps=outside_fill.draw) as fill_draw:
            with patch.object(outside_line, 'draw', wraps=outside_line.draw) as line_draw:
                with patch.object(marker, 'draw', wraps=marker.draw) as marker_draw:
                    with patch.object(unbounded, 'draw', wraps=unbounded.draw) as unbounded_draw:
                        fig.savefig(io.BytesIO(), format='png')
        fill_draw.assert_not_called()
        line_draw.assert_not_called()
        marker_draw.assert_called_once()
        unbounded_draw.assert_called_once()
        self.assertIs(ax._children, children)

    def test_restores_original_children_after_draw_failure(self):
        fig, ax = figure()
        ax.set_xlim(0, 10)
        ax.set_ylim(0, 10)
        filled_box(ax, 100, 100)
        children = ax._children
        renderer = FigureCanvasAgg(fig).get_renderer()
        with patch.object(Axes, 'draw', side_effect=RuntimeError('falha do backend no ensaio')):
            with self.assertRaisesRegex(RuntimeError, 'falha do backend'):
                ax.draw(renderer)
        self.assertIs(ax._children, children)
        self.assertEqual(len(children), 1)

    def test_keeps_unknown_transforms_styles_and_nonfinite_bounds(self):
        fig, ax = figure()
        ax.set_xlim(0, 10)
        ax.set_ylim(0, 10)
        transformed = filled_box(ax, 100, 100)
        transformed.set_transform(Affine2D().translate(-100, -100) + ax.transData)
        unknown = PathPatch(Path([(float('nan'), 100), (101, 101)]), linewidth=0)
        ax.add_patch(unknown)
        marker, = ax.plot([100, 101], [100, 101], marker=np.array([[0, 0], [1, 1], [0, 1]]))
        polyline, = ax.plot([100, 101, 102], [100, 101, 100])
        renderer = FigureCanvasAgg(fig).get_renderer()
        selected = ax._children_in_crop(renderer)
        for artist in [transformed, unknown, marker, polyline]:
            self.assertIn(artist, selected)
