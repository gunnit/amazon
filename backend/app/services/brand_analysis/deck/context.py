"""Per-deck context shared by every block.

Wraps the metrics + narrative dicts, the language, and the i18n lookup. Blocks
read everything they need from here so they stay stateless and testable.
"""
from __future__ import annotations

from typing import Any

# Extra deck-only strings layered on top of the service's PPTX_STATIC_STRINGS.
_DECK_STRINGS = {
    "en": {
        "exec_summary_title": "Executive Summary",
        "exec_summary_subtitle": "The whole story on one slide",
        "agenda_title": "Agenda",
        "agenda_subtitle": "Sections covered in this analysis",
        "methodology_title": "Methodology & Data Provenance",
        "methodology_subtitle": "What is measured, what is estimated, and what was skipped",
        "method_what_we_show": "What this deck shows",
        "method_skipped": "Sections not shown (insufficient source data)",
        "method_provenance": "Metric provenance",
        "method_quality": "Quality",
        "method_metric": "Metric",
        "skip_no_data": "Source data did not support this section.",
        "so_what": "So what",
        "recommendation": "Recommendation",
        "of_revenue": "of revenue",
        "no_sections": "No data-backed sections were available for this brand.",
        "insight_revenue_moved": "Revenue moved {a} → {b} ({pct}).",
        "insight_all_active": "Every ASIN analyzed generated revenue in 2025 ({total} of {total}).",
        "insight_inactive_asins": "In 2025, {n} of {total} ASINs generated no revenue ({pct}). Check stock and listing availability.",
        "insight_top_share": "Top {n} ASINs drive {share} of revenue.",
        "insight_content_images": "Fewer than five images were recorded for {n} of {total} ASINs. Review the highest-revenue listings first.",
        "insight_content_generic": "Check titles, images and descriptions on the highest-revenue listings first.",
        "catalog_health_subtitle": "Catalog activity in 2025 and data coverage",
        "kpi_new_yoy": "New since 2024",
        "kpi_shipped_units_2025": "Units shipped in 2025",
        "kpi_units_2025": "Units in 2025",
        "field_price": "Price",
        "field_rating": "Average rating",
        "field_reviews": "Review count",
        "field_images": "Image count",
        "field_sellers": "Seller count",
        "field_offer_count": "Offer count",
        "field_buy_box_owner": "Buy Box winner",
        "field_other": "Other optional fields",
        "limit_market_revenue_share": "Market share by revenue",
        "limit_search_share_proxy": "Estimated share of searches",
        "limit_fba_fees": "Fulfillment by Amazon fees",
        "limit_aplus_content": "A+ content",
        "limit_buy_box_owner_history": "Buy Box winner history",
        "limit_buy_box_percentage": "Buy Box win rate",
        "limit_sales_data_2024": "2024 sales coverage",
        "limit_sales_data_2025": "2025 sales coverage",
        "limit_missing_permission": "Missing access permissions",
        "limit_optional_catalog_fields": "Optional catalog fields",
        "limit_other": "Other data limitations",
        "content_examples": "Sample totals and examples from the ten highest-revenue ASINs in 2025",
        "issue_missing_title": "Missing title",
        "issue_short_title": "Title under 60 characters",
        "issue_thin_bullets": "Fewer than 3 bullet points",
        "issue_missing_description": "Missing description",
        "issue_low_image_count": "Fewer than 5 images",
        "issue_low_reviews": "Fewer than 15 reviews",
        "issue_low_rating": "Rating below 4",
        "issue_other": "Check listing",
        "kpi_missing_titles": "Missing titles",
        "kpi_missing_aplus": "Missing A+ content",
        "subcategory_subtitle": "2025 revenue by subcategory",
        "subcategory_change": "Subcategories ranked by revenue change, lowest first",
        "other_subcategory": "Other or unclassified",
        "operational_gap_title": "Revenue changes",
        "operational_gap_subtitle": "Comparable ASINs generated revenue in both 2024 and 2025.",
        "kpi_comparable": "Comparable ASINs",
        "kpi_pct_declining_asins": "Comparable ASINs in decline",
        "kpi_largest_subcat_decline": "Largest subcategory decline",
        "table_change": "Change",
        "decline_counts": "Revenue fell for {n} of {comparable} comparable ASINs ({pct}).",
        "active_count": "In 2025, {active} ASINs generated revenue.",
        "no_comparable": "No ASIN generated revenue in both years.",
        "method_source": "Source",
        "prov_total_revenue_2025": "Total revenue 2025",
        "prov_total_revenue_2024": "Total revenue 2024",
        "prov_yoy_percent": "YoY %",
        "prov_weighted_average_rating": "Weighted average rating",
        "prov_market_revenue_share": "Market revenue share",
        "quality_exact": "EXACT",
        "quality_estimated": "ESTIMATED",
        "quality_unavailable": "UNAVAILABLE",
        "quality_partial": "PARTIAL",
    },
    "it": {
        "exec_summary_title": "Sintesi esecutiva",
        "exec_summary_subtitle": "L'intera storia in una slide",
        "agenda_title": "Agenda",
        "agenda_subtitle": "Sezioni trattate in questa analisi",
        "methodology_title": "Metodologia e provenienza dei dati",
        "methodology_subtitle": "Cosa è misurato, cosa è stimato e cosa è stato omesso",
        "method_what_we_show": "Cosa mostra questo deck",
        "method_skipped": "Sezioni non mostrate (dati di origine insufficienti)",
        "method_provenance": "Provenienza delle metriche",
        "method_quality": "Qualità",
        "method_metric": "Metrica",
        "skip_no_data": "I dati di origine non supportavano questa sezione.",
        "so_what": "Implicazione",
        "recommendation": "Raccomandazione",
        "of_revenue": "del fatturato",
        "no_sections": "Nessuna sezione supportata dai dati era disponibile per questa marca.",
        "insight_revenue_moved": "Il fatturato è passato da {a} a {b} ({pct}).",
        "insight_all_active": "Nel 2025 tutti gli ASIN analizzati hanno generato fatturato ({total} su {total}).",
        "insight_inactive_asins": "Nel 2025 il fatturato è stato nullo per {n} ASIN su {total} ({pct}). Verificare scorte e disponibilità delle offerte.",
        "insight_top_share": "La quota di fatturato dei primi {n} ASIN è pari a {share}.",
        "insight_content_images": "Per {n} ASIN su {total} risultano meno di cinque immagini. Verificare prima le schede con il fatturato più alto.",
        "insight_content_generic": "Verificare titoli, immagini e descrizioni a partire dalle schede con il fatturato più alto.",
        "catalog_health_subtitle": "Attività degli ASIN nel 2025 e copertura dei dati",
        "kpi_new_yoy": "Nuovi rispetto al 2024",
        "kpi_shipped_units_2025": "Unità spedite nel 2025",
        "kpi_units_2025": "Unità nel 2025",
        "field_price": "Prezzo",
        "field_rating": "Valutazione media",
        "field_reviews": "Numero di recensioni",
        "field_images": "Numero di immagini",
        "field_sellers": "Numero di venditori",
        "field_offer_count": "Numero di offerte",
        "field_buy_box_owner": "Venditore che detiene la Buy Box",
        "field_other": "Altri campi facoltativi",
        "limit_market_revenue_share": "Quota di mercato per fatturato",
        "limit_search_share_proxy": "Quota stimata delle ricerche",
        "limit_fba_fees": "Tariffe di Logistica di Amazon",
        "limit_aplus_content": "Contenuti A+",
        "limit_buy_box_owner_history": "Storico dei venditori che detengono la Buy Box",
        "limit_buy_box_percentage": "Percentuale di assegnazione della Buy Box",
        "limit_sales_data_2024": "Copertura delle vendite 2024",
        "limit_sales_data_2025": "Copertura delle vendite 2025",
        "limit_missing_permission": "Autorizzazioni di accesso mancanti",
        "limit_optional_catalog_fields": "Campi facoltativi del catalogo",
        "limit_other": "Altri limiti dei dati",
        "top_performers_subtitle": "I prodotti con il fatturato più alto nel 2025",
        "content_examples": "Dati del campione ed esempi tra i primi dieci ASIN per fatturato nel 2025",
        "issue_missing_title": "Titolo mancante",
        "issue_short_title": "Titolo sotto i 60 caratteri",
        "issue_thin_bullets": "Meno di 3 punti elenco",
        "issue_missing_description": "Descrizione mancante",
        "issue_low_image_count": "Meno di 5 immagini",
        "issue_low_reviews": "Meno di 15 recensioni",
        "issue_low_rating": "Valutazione sotto 4",
        "issue_other": "Verificare la scheda",
        "kpi_missing_titles": "Titoli mancanti",
        "kpi_missing_aplus": "Contenuti A+ mancanti",
        "kpi_missing_bullets": "Punti elenco mancanti",
        "kpi_rating_below_4": "Valutazione sotto 4",
        "subcategory_subtitle": "Fatturato 2025 per sottocategoria",
        "subcategory_change": "Sottocategorie in ordine crescente di variazione del fatturato",
        "other_subcategory": "Altro o senza categoria",
        "operational_gap_title": "Variazioni del fatturato",
        "operational_gap_subtitle": "Gli ASIN comparabili hanno generato fatturato sia nel 2024 sia nel 2025.",
        "kpi_comparable": "ASIN comparabili",
        "kpi_pct_declining_asins": "ASIN comparabili in calo",
        "kpi_largest_subcat_decline": "Calo massimo per sottocategoria",
        "table_change": "Variazione",
        "decline_counts": "Il fatturato è diminuito per {n} su {comparable} ASIN comparabili ({pct}).",
        "active_count": "Gli ASIN attivi nel 2025 sono {active}.",
        "no_comparable": "Nessun ASIN ha generato fatturato in entrambi gli anni.",
        "method_source": "Fonte",
        "prov_total_revenue_2025": "Fatturato totale 2025",
        "prov_total_revenue_2024": "Fatturato totale 2024",
        "prov_yoy_percent": "Variazione YoY %",
        "prov_weighted_average_rating": "Valutazione media ponderata",
        "prov_market_revenue_share": "Quota di mercato a fatturato",
        "quality_exact": "ESATTO",
        "quality_estimated": "STIMATO",
        "quality_unavailable": "NON DISPONIBILE",
        "quality_partial": "PARZIALE",
    },
}


class DeckContext:
    def __init__(self, metrics: dict[str, Any], narrative: dict[str, Any], language: str = "en") -> None:
        from app.services.brand_analysis_service import PPTX_STATIC_STRINGS
        from app.services.brand_analysis.deck.format import Formatter

        self.metrics = metrics or {}
        self.narrative = narrative or {}
        self.language = "it" if str(language or "").lower().startswith("it") else "en"
        source = (self.metrics.get("prospect") or {}).get("source") or {}
        self.fmt = Formatter(self.language, source.get("currency") if source.get("kind") == "helium10_mt360" else "EUR")
        self.brand = str(self.metrics.get("brand_name") or "Brand").upper()
        self._base_strings = PPTX_STATIC_STRINGS
        self.rendered_block_ids: list[str] = []
        self.skipped_blocks: list[tuple[str, str]] = []
        self.section_titles: dict[str, str] = {}

    def t(self, key: str) -> str:
        lang = self.language
        for table in (_DECK_STRINGS.get(lang, {}), self._base_strings.get(lang, {})):
            if key in table:
                return table[key]
        for table in (_DECK_STRINGS.get("en", {}), self._base_strings.get("en", {})):
            if key in table:
                return table[key]
        return key

    def m(self, key: str, default: Any = None) -> Any:
        return self.metrics.get(key, default)

    def catalog_labels(self, kind: str, codes) -> list[str]:
        """Localize distinct source codes without exposing internal identifiers."""
        labels = _DECK_STRINGS[self.language]
        return list(dict.fromkeys(
            labels.get(f"{kind}_{code}", labels[f"{kind}_other"]) for code in codes
        ))

    def block_insight(self, block_id: str) -> dict[str, Any]:
        """Structured insight for a block, if the narrative carries one.

        Tolerates the current flat narrative shape (no per-block dict) by
        returning an empty mapping, so blocks fall back to metric-grounded text.
        """
        blocks = self.narrative.get("blocks")
        if isinstance(blocks, dict) and isinstance(blocks.get(block_id), dict):
            return blocks[block_id]
        return {}

    def quality(self, metric_key: str) -> str:
        registry = self.metrics.get("metric_source_registry") or {}
        return str((registry.get(metric_key) or {}).get("quality") or "").upper()

    def quality_chip(self, metric_key: str) -> str:
        """Chip shown next to a KPI label on client tiles. Exact values are the
        norm and stay unflagged (the reference deck carries no chips); only
        estimated/partial provenance is surfaced. Full detail stays in the
        methodology appendix."""
        quality = self.quality(metric_key)
        return self.t(f"quality_{quality.lower()}") if quality in ("ESTIMATED", "PARTIAL", "UNAVAILABLE") else ""

    def priority_actions(self) -> list[str]:
        from app.services.brand_analysis_service import build_priority_actions

        return build_priority_actions(self.metrics, self.language)
