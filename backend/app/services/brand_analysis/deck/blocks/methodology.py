"""Methodology & provenance appendix.

Turns the "missing data" story into a feature: lists which sections rendered,
which were skipped and why, and the provenance quality of key metrics. Always
renders, reads ``ctx.skipped_blocks`` populated by the composer.
"""
from __future__ import annotations

from app.services.brand_analysis.deck import format as fmt
from app.services.brand_analysis.deck.block import BaseBlock, BlockResult, Section
from app.services.brand_analysis.deck.theme import DeckTheme

_PROVENANCE_KEYS = (
    "total_revenue_2025", "total_revenue_2024", "yoy_percent",
    "weighted_average_rating", "market_revenue_share",
)

def _first_sentence(text: str) -> str:
    """Skip reasons can run several sentences; the appendix bullet keeps the
    first one whole instead of cutting mid-word with an ellipsis."""
    text = str(text or "").strip()
    head, _, _ = text.partition(". ")
    return head.rstrip(".") + "." if head else text


_PROVENANCE_LABEL_KEYS = {
    "total_revenue_2025": "prov_total_revenue_2025",
    "total_revenue_2024": "prov_total_revenue_2024",
    "yoy_percent": "prov_yoy_percent",
    "weighted_average_rating": "prov_weighted_average_rating",
    "market_revenue_share": "prov_market_revenue_share",
}


class MethodologyAppendixBlock(BaseBlock):
    id = "methodology"
    section = Section.APPENDIX
    always = True

    def is_available(self, ctx) -> bool:
        return True

    def render(self, ctx, deck, page: int) -> BlockResult:
        slide = deck.blank_slide()
        deck.chrome(slide, page)
        deck.heading(slide, ctx.t("methodology_title"), ctx.t("methodology_subtitle"))

        shown = list(ctx.section_titles.values())
        deck.callout(slide, DeckTheme.MARGIN, 1.7, 6.15, 2.3, ctx.t("method_what_we_show"),
                     shown or [ctx.t("no_sections")], accent=DeckTheme.POSITIVE)

        # Avoid repeating a long list of identical explanations on sparse
        # accounts. Keep the source-specific reasons and group shared gaps.
        by_reason: dict[str, list[str]] = {}
        for name, reason in ctx.skipped_blocks:
            by_reason.setdefault(_first_sentence(reason), []).append(name)
        skipped = []
        for reason, names in by_reason.items():
            if len(names) > 3:
                label = f"{len(names)} sezioni" if ctx.language == "it" else f"{len(names)} sections"
            else:
                label = ", ".join(names)
            skipped.append(f"{label} — {reason}")
        deck.callout(slide, DeckTheme.MARGIN + 6.45, 1.7, 6.15, 2.3, ctx.t("method_skipped"),
                     skipped or [ctx.t("value_none")],
                     accent=DeckTheme.MUTED)

        registry = ctx.metrics.get("metric_source_registry") or {}
        rows = []
        for key in _PROVENANCE_KEYS:
            entry = registry.get(key)
            if not entry:
                continue
            label_key = _PROVENANCE_LABEL_KEYS.get(key)
            quality = str(entry.get("quality") or "").strip().lower()
            rows.append([ctx.t(label_key) if label_key else key.replace("_", " ").capitalize(),
                         ctx.t(f"quality_{quality}") if quality else fmt.EMPTY,
                         fmt.truncate(str(entry.get("source") or fmt.EMPTY), 48)])
        if rows and all(row[2] == fmt.EMPTY for row in rows):
            rows = [row[:2] for row in rows]
            headers = [ctx.t("method_metric"), ctx.t("method_quality")]
            widths = [8.61, 4.0]
        else:
            headers = [ctx.t("method_metric"), ctx.t("method_quality"), ctx.t("method_source")]
            widths = [3.5, 2.0, 7.11]
        if rows:
            deck.text(slide, DeckTheme.MARGIN, 4.3, DeckTheme.content_w(), 0.3,
                      ctx.t("method_provenance"), size=13, bold=True, color=DeckTheme.BRAND_PRIMARY)
            deck.table(slide, DeckTheme.MARGIN, 4.65, headers, rows, widths, max_rows=5)
        return BlockResult(rendered=True)
