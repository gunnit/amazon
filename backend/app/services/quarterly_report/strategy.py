"""Competitive review. Native PowerPoint tables, no generated or external content."""
from __future__ import annotations

import asyncio
import calendar
import io
import zlib
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from zipfile import ZipFile

from pptx.enum.text import PP_ALIGN
from pptx.util import Inches, Pt

from app.services.brand_analysis.deck.format import EMPTY, Formatter, truncate
from app.services.brand_analysis.deck.primitives import DeckBuilder, fit_size
from app.services.brand_analysis.deck.theme import DeckTheme as Theme
from app.services.quarterly_report.data import QuarterScope
from app.services.quarterly_report.strategy_data import Review, collect_strategy

_render_slot = asyncio.Semaphore(1)


def _chunks(values, n):
    for i in range(0, len(values), n):
        yield values[i:i + n]


@dataclass(frozen=True)
class Sample:
    revenue: Decimal | None
    units: int | None
    observed: frozenset[str]


def _sample(items, month, estimated=False):
    points = {p.asin: p.sales[month] for p in items if month in p.sales}
    if not points:
        return Sample(None, None, frozenset())
    # A market estimate is a snapshot. Never sum different observation dates,
    # incomplete fields or multiple snapshots of the same ASIN.
    if estimated and len({p.day for p in points.values()}) != 1:
        return Sample(None, None, frozenset(points))
    revenue = [p.revenue for p in points.values()]
    units = [p.units for p in points.values()]
    return Sample(sum(revenue) if None not in revenue else None,
                  sum(units) if None not in units else None, frozenset(points))


def _growth(review, items, first, last, estimated=False):
    if first == last or (not estimated and not (review.full(first) and review.full(last))):
        return None
    a, b = _sample(items, first, estimated), _sample(items, last, estimated)
    if estimated and a.observed != b.observed:
        return None
    if not a.revenue or a.revenue < 0 or b.revenue is None:
        return None
    return (b.revenue - a.revenue) * 100 / a.revenue


class _Deck:
    def __init__(self, review: Review):
        self.r = review
        self.f = Formatter(review.language, review.currency)
        label = self.t("Analisi competitiva", "Competitive review")
        if review.account and not review.anonymous:
            label += "   /   " + truncate(review.account, 18)
        self.deck = DeckBuilder(label)
        self._tables: dict[str, bytes] = {}
        self.first, self.last = review.months[0], review.months[-1]
        self.period = f"{self.first:%m/%Y} – {self.last:%m/%Y}"
        self.own = sorted(review.products.values(), key=lambda p: (p.category, p.brand, p.asin))
        self.rivals = sorted(review.rivals.values(), key=lambda p: (p.brand, p.asin))
        self.observed = {p.asin for p in self.rivals if p.sales or p.prices}
        self.observed.update(row.rival for row in review.comparisons)
        self.observed.update(review.snapshots)
        self.source = self.t("Spedizioni Vendor", "Vendor shipments") if review.vendor else self.t(
            "Ordini Seller", "Seller orders")
        self.note = self.t("* Mese parziale. Solo giorni verificati. Il trattino indica dati mancanti.",
                           "* Partial month. Verified days only. A dash means unavailable.")
        self.estimate = self.t("Helium 10 • Stime mensili alla data del report. Non sono consuntivi di fine mese.",
                               "Helium 10 • Monthly estimates at report date, separate from calendar sales.")

    def t(self, it, en):
        return it if self.r.language == "it" else en

    def month(self, month, estimated=False):
        return month.strftime("%m/%y") + ("" if estimated or self.r.full(month) else "*")

    def page(self, title, subtitle, note=""):
        deck = self.deck
        slide = deck.blank_slide()
        deck.chrome(slide, len(deck.prs.slides))
        deck.text(slide, 6.0, .21, 6.96, .27,
                  f"Amazon {self.r.country}     /     {self.period}     /     {self.r.currency}",
                  size=11, color=Theme.SUBTLE_INK, bold=True, align="right")
        deck.heading(slide, title)
        deck.text(slide, .36, 1.19, 12.6, .30, subtitle, color=Theme.SUBTLE_INK,
                  size=fit_size(subtitle, 12.5, 14, minimum=11))
        if note:
            deck.text(slide, .36, 6.94, 11.65, .32, note, color=Theme.SUBTLE_INK,
                      size=fit_size(note, 11.6, 11, minimum=9))
        return slide

    def table(self, title, subtitle, headers, rows, widths, note, *, matrix=False, dated=False, change=(),
              omit_empty=False):
        if not rows:
            return
        if omit_empty:
            keep = [i for i in range(len(headers)) if any(row[i] != EMPTY for row in rows)]
            headers = [headers[i] for i in keep]
            widths = [widths[i] for i in keep]
            rows = [[row[i] for i in keep] for row in rows]
            change = [i for i, original in enumerate(keep) if original in change]
        rows_per_page = 7 if dated else 9 if matrix else 12
        scale = Theme.content_w() / sum(widths)
        widths = [w * scale for w in widths]
        for i, chunk in enumerate(_chunks(rows, rows_per_page)):
            page = f"   ·   {i+1}/{(len(rows)+rows_per_page-1)//rows_per_page}" if len(rows) > rows_per_page else ""
            slide = self.page(title, subtitle + page, note)
            self.deck.table(slide, .36, 1.68, headers, chunk, widths, accent_columns=change)
            table = slide.shapes[-1].table
            for r, row in enumerate(table.rows):
                if matrix and r:
                    row.height = Inches(.63 if dated else .48)
                for c, cell in enumerate(row.cells):
                    width = widths[c] - .14
                    cell.text_frame.word_wrap = False
                    for line, p in enumerate(cell.text_frame.paragraphs):
                        p.alignment = PP_ALIGN.LEFT if c == 0 else PP_ALIGN.RIGHT
                        p.space_before = p.space_after = Pt(0)
                        for run in p.runs:
                            run.font.size = Pt(fit_size(run.text, width, 11, minimum=7))
                            if matrix and r and c:
                                run.font.bold = line == 0
                                if line == 2:
                                    run.font.size = Pt(8)
                                    run.font.italic = True
            # Keeping every cell's XML tree live until save is costly for a
            # 20-month review. Tables have no media or chart relationships.
            # Freeze each finished slide, retaining its part in the package.
            name = str(slide.part.partname).lstrip("/")
            self._tables[name] = zlib.compress(slide.part.blob, level=1)
            for shape in slide.shapes:
                shape.element.clear()

    def _serialize(self):
        # Let python-pptx write layout links, metadata and slide order, restoring
        # the frozen XML one slide at a time without materializing the deck.
        output = io.BytesIO()
        with ZipFile(io.BytesIO(self.deck.to_bytes())) as template, ZipFile(output, "w") as archive:
            for part in template.infolist():
                frozen = self._tables.get(part.filename)
                archive.writestr(part, zlib.decompress(frozen) if frozen else template.read(part))
        return output.getvalue()

    def overview(self):
        t, f, review = self.t, self.f, self.r
        series = [_sample(self.own, m) for m in review.months]
        slide = self.page(t("Analisi competitiva", "Competitive review"),
                          t("Portafoglio selezionato e copertura del confronto", "Selected portfolio and comparison coverage"),
                          self.note)
        current = self.month(self.last)
        kpis = [
            (t("Ricavi", "Revenue") + f" · {current}", f.currency(series[-1].revenue, 2), Theme.NAVY),
            (t("Unità", "Units") + f" · {current}", f.integer(series[-1].units), Theme.STEEL_BLUE),
            (t("Mesi completi", "Complete months"),
             f"{sum(review.full(m) for m in review.months)} / {len(review.months)}", Theme.SURFACE),
            (t("ASIN rivali con dati", "Rival ASINs with data"), f"{len(self.observed)} / {len(self.rivals)}",
             Theme.SURFACE) if self.rivals else
            (t("ASIN osservati", "Observed ASINs"), f.integer(len(series[-1].observed)), Theme.SURFACE),
        ]
        for i, (label, value, fill) in enumerate(kpis):
            self.deck.kpi(slide, .36 + i * 3.19, 1.71, 3.03, 1.36, label, value, fill=fill)

        self.deck.text(slide, .36, 3.49, 7.9, .4, f"{self.source}  /  {review.currency}",
                       size=18, bold=True)
        self.deck.text(slide, 8.4, 3.53, 4.5, .34,
                       t("Blu  •  mese completo      Ocra  •  parziale", "Blue  •  complete      Amber  •  partial"),
                       color=Theme.SUBTLE_INK, size=12, align="right")
        maximum = max((abs(s.revenue) for s in series if s.revenue is not None), default=0)
        step = min(1.9, 12.55 / len(series))
        for i, (month, point) in enumerate(zip(review.months, series)):
            x = .38 + i * step
            if point.revenue is not None and point.revenue > 0:
                height = float(point.revenue / maximum) * 1.68
                self.deck.rect(slide, x + step * .16, 6.23 - height, step * .68, height,
                               Theme.STEEL_BLUE if review.full(month) else Theme.GOLD)
            else:
                height = 0
            label = f.integer(point.revenue)
            if len(label) > 7 and point.revenue:
                for scale, suffix in ((10**3, "k"), (10**6, "M"), (10**9, "B"), (10**12, "T")):
                    label = f.number(point.revenue / scale, 1) + suffix
                    if len(label) <= 7:
                        break
            self.deck.text(slide, x, 5.91 - height, step, .29, label, align="center",
                           size=fit_size(label, step - .02, 11, minimum=7), bold=True)
            self.deck.text(slide, x, 6.36, step, .27, month.strftime("%m/%y"),
                           size=10, align="center", color=Theme.SUBTLE_INK)
        self.deck.rect(slide, .36, 6.24, 12.6, .012, Theme.HAIRLINE)
        if not any(p.observed for p in series):
            self.deck.text(slide, .36, 4.68, 12.6, .62,
                           t("Nessuna vendita verificata a livello di ASIN per questa selezione.",
                             "No verified ASIN sales for this selection."), size=18, color=Theme.NAVY)

    def trends(self):
        t, f, review = self.t, self.f, self.r
        rows = []
        for i, month in enumerate(review.months):
            a = _sample(self.own, month)
            days = calendar.monthrange(month.year, month.month)[1]
            def change(n):
                if i < n:
                    return EMPTY
                return f.percent_signed(_growth(review, self.own, review.months[i-n], month))
            observed = (t("Mensile", "Monthly") if month in review.receipts
                        else f"{review.coverage.get(month, 0)} / {days}")
            rows.append([self.month(month), observed,
                         len(a.observed) or EMPTY, f.number(a.revenue, 2), f.integer(a.units),
                         change(1), change(12)])
        self.table(t("Andamento del portafoglio", "Portfolio trends"),
                   self.source + "   /   " + t("Variazione dei ricavi sui soli mesi completi",
                                               "Revenue growth for complete months only"),
                   [t("Mese", "Month"), t("Copertura", "Coverage"), "ASIN", self.r.currency, t("Unità", "Units"),
                    t("Mese prec.", "MoM"), t("Anno prec.", "YoY")], rows, [2, 1.6, 1.2, 2.5, 1.6, 1.8, 1.8], self.note,
                   change=(5, 6))

    def groups(self, items, field, estimated=False):
        t, f = self.t, self.f
        grouped = defaultdict(list)
        for p in items:
            if p.sales:
                grouped[getattr(p, field) or t("Non classificato", "Unclassified")].append(p)
        if not grouped:
            return
        first = self.month(self.first, estimated)
        last = self.month(self.last, estimated)
        rows = []
        for key, products in sorted(grouped.items()):
            start = _sample(products, self.first, estimated)
            end = _sample(products, self.last, estimated)
            growth = _growth(self.r, products, self.first, self.last, estimated)
            rows.append([truncate(key, 34), len(start.observed) or EMPTY, len(end.observed) or EMPTY,
                         f.number(start.revenue, 2), f.number(end.revenue, 2), f.percent_signed(growth),
                         f.integer(end.units)])
        title = t("Marche concorrenti", "Competitor brands") if estimated else (
            t("Linee di prodotto", "Product lines") if field == "category" else t("Marche in portafoglio", "Portfolio brands"))
        group_label = t("Linea", "Line") if field == "category" else t("Marca", "Brand")
        if self.first == self.last:
            self.table(title, self.estimate if estimated else self.source,
                       [group_label, "ASIN", self.r.currency, t("Unità", "Units")],
                       [[r[0], r[2], r[4], r[6]] for r in rows], [5, 2, 3, 2],
                       self.estimate if estimated else self.note)
            return
        self.table(title, self.estimate if estimated else self.source + "   /   " +
                   t("Assortimento osservato e ricavi a inizio e fine periodo",
                     "Observed assortment and revenue at the start and end of the period"),
                   [group_label,
                    f"ASIN {first}", f"ASIN {last}", f"{self.r.currency} {first}", f"{self.r.currency} {last}",
                    t("Var. ricavi", "Growth"), t("Unità ", "Units ") + last],
                   rows, [3.35, 1.32, 1.32, 1.75, 1.75, 1.35, 1.6],
                   t("Somme solo per stime dello stesso giorno. Crescita solo a parità di ASIN osservati.",
                     "Totals require estimates on the same day. Growth requires the same observed ASINs.")
                   if estimated else self.note, change=(5,))
        # Endpoints alone can hide a short-lived line or sparse observations.
        if len(self.r.months) > 2:
            for window in _chunks(self.r.months, 8):
                def metrics(group, month):
                    sample = _sample(group, month, estimated)
                    if not sample.observed:
                        return EMPTY
                    return f"{f.number(sample.revenue, 2)}\n{f.integer(sample.units)}"
                monthly = [[truncate(name, 25)] + [metrics(group, m) for m in window]
                           for name, group in sorted(grouped.items())]
                subtitle = (t("Stime Helium 10", "Helium 10 estimates") if estimated else self.source)
                subtitle += t("   /   Ricavi sopra e unità sotto", "   /   Revenue above units")
                self.table(title, subtitle, [group_label] + [self.month(m, estimated) for m in window],
                           monthly, [2.45] + [10.1 / len(window)] * len(window),
                           self.estimate if estimated else self.note, matrix=True)

    def matrix(self, items, title, estimated=False):
        t, f = self.t, self.f
        labels = sorted((p for p in items if p.sales), key=lambda p: (p.brand, p.asin))
        if not labels:
            return
        for window in _chunks(self.r.months, 8):
            def cell(item, month):
                point = item.sales.get(month)
                if not point:
                    return EMPTY
                figures = f"{f.number(point.revenue, 2)}\n{f.integer(point.units)}"
                return figures + (f"\n{point.day:%d/%m/%y}" if estimated else "")

            rows = [[f"{p.asin}\n{truncate(p.brand, 20) or EMPTY}"] + [cell(p, m) for m in window] for p in labels]
            subtitle = (t("Stime di ricavi, unità e data del report", "Revenue estimate, units and report date")
                        if estimated else t("Ogni cella mostra i ricavi sopra e le unità sotto",
                                            "Each cell shows revenue above units"))
            self.table(title, subtitle,
                       [t("ASIN / Marca", "ASIN / Brand")] + [self.month(m, estimated) for m in window],
                       rows, [1.92] + [10.65 / len(window)] * len(window),
                       self.estimate if estimated else self.note, matrix=True, dated=estimated)

    def assortment(self):
        t = self.t
        rows = []
        for kind, products in ((t("Portafoglio", "Portfolio"), self.own),
                               (t("Concorrente", "Competitor"), self.rivals)):
            for item in products:
                if not item.sales and item.asin not in self.observed:
                    continue
                rows.append([item.asin, kind, truncate(item.brand, 19) or EMPTY,
                             truncate(item.category, 26) or EMPTY, truncate(item.title, 44) or EMPTY])
        self.table(t("Assortimento osservato", "Observed assortment"),
                   t("Prodotti con vendite, stime o rilevazioni nel periodo",
                     "Products with sales, estimates or tracking observations in the period"),
                   ["ASIN", t("Gruppo", "Group"), t("Marca", "Brand"), t("Linea", "Line"),
                    t("Prodotto", "Product")], rows, [1.37, 1.51, 1.98, 2.9, 4.84],
                   t("Le classificazioni riflettono i metadati disponibili per ciascun prodotto.",
                     "Product groupings reflect available listing metadata."))

    def search_comparisons(self):
        if not self.r.comparisons:
            return
        t, f = self.t, self.f
        first = self.r.comparisons[0]
        period = f"{first.start:%d/%m/%Y} – {first.end:%d/%m/%Y}"
        title = t("Concorrenza nelle ricerche", "Competition in search")
        source = f"Amazon Brand Analytics   /   {period}   /   "
        if self.r.anonymous:
            # Presentation mode permits aggregate KPIs only. No comparisons
            # at individual query or product level, even with masked names.
            totals = []
            for label, key in [(t("Clic", "Clicks"), "clicks"), (t("Conversioni", "Conversions"), "conversions")]:
                pairs = [(getattr(p, "own_" + key), getattr(p, "rival_" + key)) for p in self.r.comparisons]
                valid = [(a, b) for a, b in pairs if a is not None and b is not None]
                if valid:
                    totals.append([label, len(valid), sum(a > b for a, b in valid),
                                   sum(a == b for a, b in valid), sum(a < b for a, b in valid)])
            self.table(title, source + t("Confronti tra prodotti per singola ricerca", "Product comparisons by search query"),
                       [t("Quota", "Share"), t("Confronti", "Comparisons"), t("In vantaggio", "Ahead"),
                        t("Alla pari", "Tied"), t("In svantaggio", "Behind")],
                       totals, [3, 2, 2, 2, 2],
                       t("Ogni confronto riguarda due prodotti per la stessa ricerca. Si contano solo le coppie con entrambe le quote disponibili.",
                         "Each comparison covers two products on the same query. Counts include only pairs with both shares available."))
            return
        rows = []
        for point in self.r.comparisons:
            product = self.r.products[point.own]
            labels = [
                truncate(point.term, 24) + "\n" + truncate(point.department, 24),
                point.own + "\n" + truncate(product.category or product.brand, 20),
                point.rival + "\n" + truncate(self.r.rivals[point.rival].brand, 19),
            ]
            rows.append(labels + [f.fraction(point.own_clicks), f.fraction(point.rival_clicks),
                                  f.fraction(point.own_conversions), f.fraction(point.rival_conversions)])
        headers = [t("Ricerca", "Query"), t("Prodotto", "Our ASIN"), t("Concorrente", "Rival ASIN")]
        headers += [t("Clic propri", "Our clicks"), t("Clic rivale", "Rival clicks"),
                    t("Conv. proprie", "Our conversions"), t("Conv. rivale", "Rival conversions")]
        self.table(title, source +
                   t("Quote di clic e conversioni per la stessa ricerca", "Click and conversion shares on the same query"),
                   headers, rows, [2.78, 2.10, 2.04, 1.26, 1.26, 1.54, 1.56],
                   t("Ogni riga confronta due ASIN fra i tre più cliccati. Le percentuali si riferiscono alla singola ricerca.",
                     "Each row compares two of the three most clicked ASINs. Percentages apply to that query only."),
                   matrix=True, omit_empty=True)

    def market_snapshots(self):
        if not self.r.snapshots:
            return
        t, f = self.t, self.f
        points = sorted(self.r.snapshots.items(), key=lambda pair: (pair[1].reference, pair[0]))
        if self.r.anonymous:
            metrics = [(t("Prezzo", "Price"), "price"), ("BSR", "bsr"),
                       (t("Voto", "Rating"), "rating"), (t("Recensioni", "Reviews"), "reviews")]
            totals = []
            for label, key in metrics:
                observed = [p for _, p in points if getattr(p, key) is not None]
                if observed:
                    days = [p.day for p in observed]
                    totals.append([label, len(observed), min(days).strftime("%d/%m/%y"), max(days).strftime("%d/%m/%y")])
            self.table(t("Copertura delle ricerche di mercato", "Market research coverage"),
                       t("Concorrenti con dati per indicatore", "Competitors with data by metric"),
                       [t("Indicatore", "Metric"), t("Concorrenti", "Competitors"),
                        t("Prima data", "Earliest date"), t("Ultima data", "Latest date")],
                       totals, [3, 2, 2, 2],
                       t("Ogni concorrente conta una volta per indicatore in base alla rilevazione più recente nel periodo.",
                         "Each competitor counts once per metric, using the latest observation in the period."))
            return
        rows = []
        for asin, point in points:
            product = self.r.products[point.reference]
            def value(key, number):
                return number + "*" if key in point.modeled and number != EMPTY else number
            rows.append([
                point.reference + "\n" + truncate(product.category or product.brand, 20),
                asin + "\n" + truncate(self.r.rivals[asin].brand, 20),
                point.day.strftime("%d/%m/%y"), f.number(point.reference_price, 2), value("price", f.number(point.price, 2)),
                value("bsr", f.integer(point.bsr)) + ("\n" + truncate(point.department, 22) if point.bsr else ""),
                value("rating", f.number(point.rating, 1)), value("review_count", f.integer(point.reviews)),
            ])
        note = t("I prezzi si riferiscono ai singoli ASIN. Confronta il BSR solo all’interno della stessa categoria.",
                 "Prices are per listing. Compare BSR positions only within the same category.")
        if any(point.modeled for _, point in points):
            note = t("* Dato Helium 10. ", "* Helium 10 data. ") + note
        self.table(t("Concorrenti per prodotto", "Competitors by product"),
                   t("Ricerche di mercato   /   Ultima rilevazione disponibile per concorrente nel periodo",
                     "Market Research   /   Latest available observation per competitor in the period"),
                   [t("Prodotto", "Our ASIN"), t("Concorrente", "Rival ASIN"), t("Data", "Date"),
                    t("Prezzo proprio", "Our price"), t("Prezzo rivale", "Rival price"), t("BSR e categoria", "BSR and category"),
                    t("Voto", "Rating"), t("Recensioni", "Reviews")], rows,
                   [2.20, 2.20, 1.42, 1.55, 1.55, 2.40, 1.16, 1.54], note,
                   matrix=True, omit_empty=True)

    def competitors(self):
        t, f = self.t, self.f
        tracked = []
        for item in self.rivals:
            if not item.prices:
                continue
            a, b = (item.prices[0] if len(item.prices) > 1 else None), item.prices[-1]
            change = ((b.price - a.price) * 100 / a.price if a and a != b and a.price and b.price is not None
                      else None)
            tracked.append([item.asin, truncate(item.brand, 17) or EMPTY, a.date.strftime("%d/%m/%y") if a else EMPTY,
                            f.number(a.price, 2) if a else EMPTY, b.date.strftime("%d/%m/%y") if b else EMPTY,
                            f.number(b.price, 2) if b else EMPTY, f.percent_signed(change),
                            f.integer(b.bsr) if b else EMPTY, f.number(b.rating, 1) if b else EMPTY])
        self.table(t("Prezzi e posizionamento", "Pricing and rank"),
                   t("Prima e ultima osservazione nel periodo. Classifica e valutazione all’ultima data.",
                     "First and last observations in the period. Latest rank and rating."),
                   ["ASIN", t("Marca", "Brand"), t("Inizio", "First"), self.r.currency, t("Fine", "Last"),
                    self.r.currency, t("Variaz.", "Change"), "BSR", t("Voto", "Rating")], tracked,
                   [1.5, 2.12, 1.24, 1.36, 1.24, 1.36, 1.34, 1.35, 1.02],
                   t("Storico concorrenti. La classifica BSR non misura il fatturato.",
                     "Competitor history. BSR does not measure sales."), change=(6,), omit_empty=True)
        self.groups(self.rivals, "brand", estimated=True)
        self.matrix(self.rivals, t("Stime per ASIN concorrente", "Competitor ASIN estimates"), estimated=True)

    def notes(self):
        t = self.t
        slide = self.page(t("Come leggere i dati", "Reading the figures"),
                          t("Fonti e criteri di confronto", "Sources and comparison rules"))
        estimates = sum(bool(item.sales) for item in self.rivals)
        missing = [p.asin for p in self.rivals if p.asin not in self.observed]
        scope_note = t("ASIN indicati o collegati ai prodotti tramite Ricerche di mercato e Brand Analytics. Il campione non rappresenta l’intero mercato.",
                       "ASINs selected directly or linked via Market Research and Brand Analytics. The sample covers only part of the market.")
        if not self.observed:
            scope_note = t("Nessun confronto verificabile. Seleziona ASIN monitorati con rilevazioni nel periodo o un mese con ricerche sui prodotti scelti.",
                           "No verified comparison. Choose tracked ASINs with dated observations or a month with research on the selected products.")
        if missing and not self.r.anonymous:
            scope_note += t(" Senza dati nel periodo", " Missing data for") + " • " + ", ".join(missing[:3])
            if len(missing) > 3:
                scope_note += f" (+{len(missing)-3})"
        cards = [
            (self.source,
             t("La dicitura Mensile indica un report Amazon per ASIN sull’intero mese. Negli altri mesi la copertura conta i giorni verificati.",
               "Monthly denotes a full-month Amazon ASIN report. Other months show the number of verified days.") if self.r.receipts else
             t("Solo dettagli giornalieri Amazon verificati per prodotto. Gli ASIN con dati mancanti restano senza valore.",
               "Only verified Amazon daily product detail is used. Missing ASIN observations stay blank.")),
            (t("Assortimento e crescita", "Assortment and growth"),
             t("Il conteggio include gli ASIN osservati nel mese. Le variazioni richiedono mesi completi e ricavi iniziali positivi.",
               "Counts include observed ASINs in a month. Growth needs complete months and positive starting revenue.")),
            (t("Confronto competitivo", "Competitor selection"), scope_note),
            (f"Helium 10    /    {estimates} ASIN",
             t("Ultima stima mensile disponibile per ASIN nel mese. Le stime annuali MT360 restano separate.",
               "Latest monthly estimate available per ASIN within each month. Annual MT360 estimates stay separate.") if estimates else
             t("Nessuna stima mensile verificabile per il campione. Le stime annuali MT360 non permettono di ricostruire i singoli mesi.",
               "No verified monthly estimates for this sample. Annual MT360 estimates cannot reconstruct individual months.")),
        ]
        for i, (title, body) in enumerate(cards):
            self.deck.callout(slide, .36 + (i % 2) * 6.45, 1.8 + (i // 2) * 2.42, 6.15, 2.13,
                              title, body, accent=Theme.accent(i))

    def build(self):
        self.overview()
        self.trends()
        self.search_comparisons()
        self.market_snapshots()
        if not self.r.anonymous:
            self.groups(self.own, "category")
            self.groups(self.own, "brand")
            self.competitors()
            self.assortment()
            self.matrix(self.own, self.t("Ricavi e unità per ASIN", "Revenue and units by ASIN"))
        self.notes()
        return self._serialize()


async def generate_strategy_deck(db, scope: QuarterScope) -> bytes:
    async with _render_slot:
        review = await collect_strategy(db, scope)
        return await asyncio.to_thread(_Deck(review).build)
