"""Performance section blocks: revenue, catalog health, active split, top ASINs."""
from __future__ import annotations

from app.services.brand_analysis.deck import charts
from app.services.brand_analysis.deck import format as fmt
from app.services.brand_analysis.deck.block import BaseBlock, BlockResult, Section
from app.services.brand_analysis.deck.theme import DeckTheme


def _insight_strip(ctx, deck, slide, block_id: str, fallback: str, y: float = 6.5, *,
                   use_narrative: bool = True) -> None:
    insight = ctx.block_insight(block_id) if use_narrative else {}
    text = insight.get("insight") or fallback
    rec = insight.get("recommendation")
    deck.rect(slide, DeckTheme.MARGIN, y, DeckTheme.content_w(), 0.5, DeckTheme.SURFACE,
              line=DeckTheme.HAIRLINE)
    line = text if not rec else f"{text}   ·   {ctx.t('recommendation')}: {rec}"
    deck.text(slide, DeckTheme.MARGIN + 0.18, y + 0.13, DeckTheme.content_w() - 0.36, 0.3,
              fmt.truncate(line, 200), size=10, color=DeckTheme.SUBTLE_INK)


class RevenueYoYBlock(BaseBlock):
    id = "revenue_yoy"
    section = Section.PERFORMANCE
    required_keys = ("total_revenue_2025", "total_revenue_2024")

    def is_available(self, ctx) -> bool:
        return float(ctx.m("total_revenue_2025") or 0) > 0 or float(ctx.m("total_revenue_2024") or 0) > 0

    def render(self, ctx, deck, page: int) -> BlockResult:
        slide = deck.blank_slide()
        deck.chrome(slide, page)
        deck.heading(slide, ctx.t("revenue_yoy_title"), ctx.t("revenue_yoy_subtitle"))
        rev24 = float(ctx.m("total_revenue_2024") or 0)
        rev25 = float(ctx.m("total_revenue_2025") or 0)
        png = charts.waterfall("2024", rev24, "2025", rev25,
                               value_fmt=lambda v: ctx.fmt.currency(v))
        deck.picture(slide, png, DeckTheme.MARGIN, 1.85, 7.4, 3.6)
        deck.kpi(slide, 9.57, 2.0, 3.4, 1.45, ctx.t("kpi_yoy"),
                 ctx.fmt.percent_signed(ctx.m("yoy_percent")), chip=ctx.quality_chip("yoy_percent"))
        deck.kpi(slide, 9.57, 3.65, 3.4, 1.45, ctx.t("kpi_revenue_2025"),
                 ctx.fmt.currency(rev25), chip=ctx.quality_chip("total_revenue_2025"))
        fallback = ctx.t("insight_revenue_moved").format(
            a=ctx.fmt.currency(rev24), b=ctx.fmt.currency(rev25),
            pct=ctx.fmt.percent_signed(ctx.m("yoy_percent")))
        _insight_strip(ctx, deck, slide, self.id, fallback)
        return BlockResult(rendered=True)


class CatalogHealthBlock(BaseBlock):
    id = "catalog_health"
    section = Section.PERFORMANCE
    required_keys = ("total_asins_2025",)

    def is_available(self, ctx) -> bool:
        return int(ctx.m("total_asins_2025") or 0) > 0

    def render(self, ctx, deck, page: int) -> BlockResult:
        slide = deck.blank_slide()
        deck.chrome(slide, page)
        deck.heading(slide, ctx.t("catalog_health_title"), ctx.t("catalog_health_subtitle"))
        kpis = [
            (ctx.t("kpi_asins_2025"), ctx.fmt.integer(ctx.m("total_asins_2025"))),
            (ctx.t("kpi_active_2025"), ctx.fmt.integer(ctx.m("active_asins_2025"))),
            (ctx.t("kpi_inactive_2025"), ctx.fmt.integer(ctx.m("inactive_asins_2025"))),
        ]
        scope = ctx.m("report_scope") or {}
        if scope.get("selection") == "asin_list":
            # A fixed selection is present in both years by construction.
            # Its set difference cannot establish when products were launched.
            label = "kpi_shipped_units_2025" if scope.get("account_type") == "vendor" else "kpi_units_2025"
            kpis.append((ctx.t(label), ctx.fmt.integer(ctx.m("total_units_sold_2025"))))
        else:
            kpis.append((ctx.t("kpi_new_yoy"), ctx.fmt.integer(ctx.m("new_asins_yoy"))))
        kpis = [k for k in kpis if k[1] != fmt.EMPTY]
        gap = 0.24
        card_w = min((DeckTheme.content_w() - gap * (max(len(kpis), 1) - 1)) / max(len(kpis), 1), 4.2)
        for idx, (label, value) in enumerate(kpis):
            deck.kpi(slide, DeckTheme.MARGIN + idx * (card_w + gap), 1.6, card_w, 1.45,
                     label, value, fill=DeckTheme.kpi_fill(idx))

        completeness = ctx.metrics.get("data_completeness") or {}
        missing = completeness.get("missing_optional_fields_2025") or []
        limitations = (ctx.metrics.get("limitations") or {}).get("items") or []
        none_bullet = ctx.t("value_none")
        deck.callout(slide, DeckTheme.MARGIN, 3.35, 6.15, 3.50, ctx.t("missing_optional_fields_2025"),
                     ctx.catalog_labels("field", missing) or [none_bullet])
        deck.callout(slide, DeckTheme.MARGIN + 6.45, 3.35, 6.15, 3.50, ctx.t("source_limitations"),
                     ctx.catalog_labels("limit", (item.get("area") for item in limitations)) or [none_bullet],
                     accent=DeckTheme.MUTED)
        return BlockResult(rendered=True)


class ActiveInactiveBlock(BaseBlock):
    id = "active_inactive"
    section = Section.PERFORMANCE
    required_keys = ("active_asins_2025",)

    def is_available(self, ctx) -> bool:
        active = int(ctx.m("active_asins_2025") or 0)
        inactive = int(ctx.m("inactive_asins_2025") or 0)
        return (active + inactive) > 0

    def render(self, ctx, deck, page: int) -> BlockResult:
        slide = deck.blank_slide()
        deck.chrome(slide, page)
        deck.heading(slide, ctx.t("active_inactive_title"), ctx.t("active_inactive_subtitle"))
        active = int(ctx.m("active_asins_2025") or 0)
        inactive = int(ctx.m("inactive_asins_2025") or 0)
        total = int(ctx.m("total_asins_2025") or active + inactive)
        pct = ctx.fmt.share(100 * inactive / total)
        inactive_color = DeckTheme.NEGATIVE if inactive else DeckTheme.NEUTRAL_BAR
        png = charts.donut(
            [(ctx.t("kpi_active"), active, DeckTheme.POSITIVE),
             (ctx.t("kpi_inactive"), inactive, inactive_color)],
            center=ctx.fmt.integer(total),
        )
        deck.picture(slide, png, DeckTheme.MARGIN, 1.9, 4.0, 3.6)
        deck.kpi(slide, 6.17, 2.0, 3.3, 1.45, ctx.t("kpi_active"), ctx.fmt.integer(active),
                 accent=DeckTheme.POSITIVE)
        deck.kpi(slide, 9.67, 2.0, 3.3, 1.45, ctx.t("kpi_inactive"), ctx.fmt.integer(inactive),
                 accent=inactive_color)
        deck.kpi(slide, 6.17, 3.65, 6.8, 1.45, ctx.t("kpi_pct_inactive"), pct)
        key = "insight_all_active" if active == total else "insight_inactive_asins"
        fallback = ctx.t(key).format(n=ctx.fmt.integer(inactive), total=ctx.fmt.integer(total), pct=pct)
        _insight_strip(ctx, deck, slide, self.id, fallback, use_narrative=inactive > 0)
        return BlockResult(rendered=True)


def _product_bar_label(item, brand: str) -> str:
    """Keep the distinct identifier visible even when names share a long prefix."""
    asin = str(item.get("asin") or "").strip()
    name = fmt.product_label(item.get("product_name"), brand, 21 if asin else 34)
    return f"{asin}  {name}".strip() if name != asin else asin


class TopPerformersBlock(BaseBlock):
    id = "top_performers"
    section = Section.PERFORMANCE
    required_keys = ("top_5_asins",)

    def is_available(self, ctx) -> bool:
        items = ctx.m("top_5_asins") or []
        # A chart of five zero bars plus a "0,0% of revenue" caption is not an
        # analysis; let the composer render the honest skip instead.
        return len(items) >= 3 and any(float(i.get("revenue_2025") or 0) > 0 for i in items)

    def render(self, ctx, deck, page: int) -> BlockResult:
        slide = deck.blank_slide()
        deck.chrome(slide, page)
        deck.heading(slide, ctx.t("top_performers_title"), ctx.t("top_performers_subtitle"))
        items = (ctx.m("top_5_asins") or [])[:5]
        labels = [_product_bar_label(item, ctx.brand) for item in items]
        values = [float(item.get("revenue_2025") or 0) for item in items]
        png = charts.hbar(labels, values, value_fmt=lambda v: ctx.fmt.currency(v), w_in=11.0, h_in=3.6)
        deck.picture(slide, png, DeckTheme.MARGIN, 1.95, 11.4, 3.8)
        fallback = ctx.t("insight_top_share").format(
            n=len(items), share=ctx.fmt.share(ctx.m("top_5_revenue_share")))
        _insight_strip(ctx, deck, slide, self.id, fallback)
        return BlockResult(rendered=True)
