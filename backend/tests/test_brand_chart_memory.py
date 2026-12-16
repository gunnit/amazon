"""Memory bounds for the PNGs embedded in brand analysis decks."""

import io

import pytest
from PIL import Image

from app.services.brand_analysis.deck import charts


def test_slide_chart_is_readable_without_print_resolution():
    png = charts.hbar(["First", "Second"], [30, 20], w_in=11, h_in=4)
    with Image.open(io.BytesIO(png)) as image:
        assert image.format == "PNG"
        assert image.info["dpi"][0] == pytest.approx(150, abs=1)
        assert 1200 <= image.width <= 1650
        assert 400 <= image.height <= 600
        assert image.getchannel("A").getextrema() == (0, 255)


def test_outlier_annotation_cannot_expand_the_canvas_indefinitely():
    with charts._chart(4, 3) as (fig, ax):
        canvas = fig.canvas
        ax.text(40, 0.5, "Outlier")
        png = charts._render(fig)
    assert canvas.renderer is None
    assert not fig.axes
    with Image.open(io.BytesIO(png)) as image:
        assert image.width <= 900
        assert image.height <= 540


def test_failed_export_releases_buffer_renderer_and_axes(monkeypatch):
    observed = {}

    def fail(fig, buffer, **kwargs):
        observed.update(canvas=fig.canvas, buffer=buffer, figure=fig)
        assert fig.canvas.renderer is not None
        raise OSError("encoding failed")

    monkeypatch.setattr(charts.Figure, "savefig", fail)
    with pytest.raises(OSError, match="encoding failed"):
        charts.columns(["Jan"], [10])
    assert observed["buffer"].closed
    assert observed["canvas"].renderer is None
    assert not observed["figure"].axes
