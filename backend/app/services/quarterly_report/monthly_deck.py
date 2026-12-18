"""Editable monthly report. Render from a bounded snapshot without network or database access."""
from __future__ import annotations

import re

from pptx.dml.color import RGBColor
from pptx.enum.text import PP_ALIGN
from pptx.util import Inches, Pt

from app.services.brand_analysis.deck.format import EMPTY, Formatter
from app.services.brand_analysis.deck.primitives import DeckBuilder, fit_size
from app.services.brand_analysis.deck.theme import DeckTheme as T
from app.services.quarterly_report.data import ratio
from app.services.quarterly_report.monthly import Review, TOP

MONTHS = {
    "it": "Gennaio Febbraio Marzo Aprile Maggio Giugno Luglio Agosto Settembre Ottobre Novembre Dicembre",
    "en": "January February March April May June July August September October November December",
}
LEFT, WIDTH = T.MARGIN, T.content_w()


def _short(text, limit):
    """Leave space for suffixes that distinguish long campaign names."""
    clean = " ".join(str(text or "").split())
    if len(clean) <= limit:
        return clean or EMPTY
    return clean[:limit - 7].rstrip() + "…" + clean[-6:]


def _table(deck, slide, widths, headers, rows, *, numeric=1, y=1.78):
    # Keep numbers editable and right-aligned, with breathing room for large amounts.
    widths = [WIDTH * w / sum(widths) for w in widths]
    deck.table(slide, LEFT, y, headers, rows, widths)
    table = slide.shapes[-1].table
    for i, row in enumerate(table.rows):
        row.height = Inches(.52 if len(rows) <= 7 else .48)
        for j, cell in enumerate(row.cells):
            p = cell.text_frame.paragraphs[0]
            if j >= numeric:
                p.alignment = PP_ALIGN.RIGHT
            cell.margin_left = cell.margin_right = Inches(.12)
            # Leave two lines for exceptionally wide names, including CJK product titles.
            size = 11 if i and j < numeric and len(cell.text) > 20 else (13 if i else 12)
            for run in p.runs:
                run.font.size = Pt(fit_size(cell.text, widths[j] - .26, size, minimum=8))
                run.font.color.rgb = RGBColor(*(T.INK if i else T.WHITE))
            if not i:
                cell.fill.fore_color.rgb = RGBColor(*T.NAVY)


def _priorities(deck, slide, current, previous, fmt, tr):
    """Compare like-for-like ratios without assuming a client's margin or target."""
    indicators = (
        ("revenue", "units", tr("Ricavo per unità", "Revenue per unit"),
         tr("Verifica come sono cambiati il peso dei prodotti di fascia alta e gli sconti.",
            "Check whether premium items or promotions changed the mix."),
         tr("Confronta prezzi, sconti e peso dei prodotti di fascia economica.",
            "Review prices, discounts and the share of lower-priced products.")),
        ("spend", "orders", tr("Costo per ordine Ads", "Cost per ad order"),
         tr("Verifica se sono aumentati il costo per clic o i clic necessari per ottenere un ordine.",
            "Check whether clicks cost more or each order required more clicks."),
         tr("Individua le campagne che hanno generato più ordini a parità di spesa.",
            "Look for campaigns that generated more orders at similar spend.")),
        ("spend", "revenue", tr("Spesa Ads sul retail", "Ad spend vs retail"),
         tr("Confronta la crescita della spesa con l’andamento delle vendite e dei margini.",
            "Compare the change in spend with sales and margin trends."),
         tr("Controlla se la visibilità dei prodotti principali si è mantenuta.",
            "Check whether the leading products retained their visibility.")),
    )

    def metric(totals, numerator, denominator):
        base = totals[denominator]
        return ratio(totals[numerator], base) if base and base > 0 else None

    for i, (numerator, denominator, label, up, down) in enumerate(indicators):
        a, b = (metric(period, numerator, denominator) for period in (current, previous))
        amount = fmt.fraction(a) if denominator == "revenue" else fmt.currency(a, 2)
        if a is None or not b:
            trend = tr("Confronto non disponibile", "Comparison unavailable")
            action = tr("Controlla la copertura dei due mesi e la disponibilità di una base di confronto positiva.",
                        "Check coverage for both months and confirm that the comparison has a positive baseline.")
        else:
            trend = fmt.percent_signed((a - b) * 100 / abs(b))
            action = up if a > b else down if a < b else tr("Il valore è invariato.", "The value is unchanged.")
        y = 1.82 + i * 1.53
        deck.rect(slide, LEFT, y, .055, 1.17, T.TEAL)
        deck.text(slide, LEFT + .23, y, 4.2, .33, label, size=14, bold=True, color=T.NAVY)
        deck.text(slide, LEFT + .23, y + .36, 4.2, .65, amount, size=fit_size(amount, 4.2, 28), bold=True)
        deck.text(slide, LEFT + 4.75, y, 7.7, .35, trend, size=16, bold=True, color=T.NAVY)
        deck.text(slide, LEFT + 4.75, y + .41, 7.7, .75, action, size=15, color=T.SUBTLE_INK)


def render(review: Review) -> bytes:
    it = review.language == "it"

    def tr(italian, english):
        return italian if it else english

    def month(period):
        d = period.first
        return f"{MONTHS[review.language].split()[d.month - 1]} {d.year}"

    fmt = Formatter(review.language, review.currency)
    now, prev = review.current, review.previous
    current, previous = now.totals(), prev.totals()
    labels = {
        "revenue": tr("Vendite retail", "Retail sales"), "units": tr("Unità", "Units"),
        "spend": tr("Spesa pubblicitaria", "Ad spend"), "orders": tr("Ordini attribuiti", "Attributed orders"),
        "sales": tr("Vendite attribuite", "Attributed sales"), "roas": "ROAS",
        "clicks": tr("Clic", "Clicks"), "cpc": tr("Costo per clic", "Cost per click"),
        "organic": tr("Organico stimato", "Est. organic sales"),
    }

    def value(key, n):
        if n is None:
            return EMPTY
        if key in {"units", "clicks", "orders"}:
            return fmt.integer(n)
        if key == "roas":
            return fmt.number(n, 2) + "×"
        return fmt.currency(n, 2)

    def change(key):
        a, b = current[key], previous[key]
        return fmt.percent_signed((a - b) * 100 / abs(b)) if a is not None and b else EMPTY

    def comparison(keys):
        return [[labels[k], value(k, previous[k]), value(k, current[k]), change(k)] for k in keys]

    title = tr("Report mensile", "Monthly report")
    subtitle = f"{month(now)}   /   {review.country}   /   {review.currency}"
    deck = DeckBuilder(title + "   /   " + month(now))

    def page(heading, sub):
        slide = deck.blank_slide()
        deck.chrome(slide, len(deck.prs.slides))
        deck.heading(slide, heading, sub)
        return slide

    def note(slide, body, y=6.3):
        deck.rect(slide, LEFT, y, .045, .54, T.TEAL)
        deck.text(slide, LEFT + .18, y - .04, WIDTH - .35, .62, body, size=13,
                  color=T.NAVY, anchor="middle")

    # Executive dashboard, also used as the cover.
    slide = deck.blank_slide()
    deck.rect(slide, 0, 0, T.SLIDE_W, T.SLIDE_H, T.NAVY)
    deck.footer_strip(slide)
    deck.rect(slide, .7, .7, .6, .08, T.TEAL)
    deck.text(slide, .7, 1.03, 6.1, .32, title.upper() + "    /    AMAZON", size=14, bold=True, color=T.WHITE)
    deck.text(slide, .7, 1.67, 6.2, .87, month(now), size=40, bold=True, color=T.WHITE)
    account = _short(review.name, 30) + "   /   " if review.name else ""
    scope = f"{account}{'Vendor' if review.vendor else 'Seller'}   /   {review.country}"
    deck.text(slide, .7, 2.68, 6.25, .5, scope, size=fit_size(scope, 6.25, 18), color=T.WHITE)
    deck.text(slide, .7, 4.44, 6.0, .4, tr("Obiettivi dell’analisi", "Review objectives"),
              size=16, bold=True, color=T.WHITE)
    deck.text(slide, .7, 4.99, 5.87, 1.55, tr(
        "Confrontare le vendite con il mese precedente, misurare il rendimento della pubblicità e individuare le priorità operative.",
        "Compare sales with last month, measure advertising returns and identify what to review next."),
        size=17, color=T.WHITE)
    for i, key in enumerate(("revenue", "spend", "sales", "roas")):
        y = .66 + i * 1.55
        deck.text(slide, 7.54, y, 4.8, .35, labels[key], size=15, color=T.WHITE)
        amount = value(key, current[key])
        deck.text(slide, 7.54, y + .35, 5.12, .78, amount, size=fit_size(amount, 5.1, 34), bold=True, color=T.WHITE)
        deck.rect(slide, 7.54, y + 1.2, 5.06, .018, T.TEAL)
    deck.text(slide, 7.54, 6.99, 5.2, .22, tr("—   Dato non disponibile o parziale",
                                               "—   Unavailable or partial data"), size=11, color=T.WHITE)

    slide = page(tr("Sintesi e priorità", "Highlights and priorities"),
                 tr("Valori del mese e variazioni relative rispetto a ", "Current values and relative changes versus ") + month(prev))
    _priorities(deck, slide, current, previous, fmt, tr)
    note(slide, tr("Il costo per ordine considera solo gli ordini attribuiti. L’incidenza della spesa Ads sulle vendite retail è il TACoS.",
                   "Cost per ad order uses attributed orders. Ad spend as a share of retail sales is also known as TACoS."))

    slide = page(tr("Risultati della pubblicità", "Advertising performance"),
                 tr("Confronto tra mesi di calendario", "Calendar month comparison") + "    /    Amazon Ads")
    headers = [tr("Indicatore", "Metric"), month(prev), month(now), tr("Variazione", "Change")]
    _table(deck, slide, [3.9, 3.2, 3.2, 2.25], headers,
           comparison(("spend", "orders", "sales", "roas", "clicks", "cpc")))
    if current["roas"] is not None and previous["roas"]:
        note(slide, tr(f"Il ROAS passa da {value('roas', previous['roas'])} a {value('roas', current['roas'])}. Confronta il rendimento delle campagne con i margini dei prodotti.",
                       f"ROAS went from {value('roas', previous['roas'])} to {value('roas', current['roas'])}. Compare campaign returns with product margins."))
    else:
        note(slide, tr("Il confronto del ROAS richiede due mesi completi, spesa positiva e vendite attribuite disponibili.",
                       "Comparing ROAS requires two complete months, positive spend and reported attributed sales."))

    if review.name is not None:
        for targets, records in ((False, review.campaigns), (True, review.targets)):
            heading = (tr("Parole chiave sponsorizzate", "Sponsored keywords") if targets else
                       tr("Campagne principali", "Leading campaigns"))
            sub = tr("Classifica per vendite attribuite nei report disponibili",
                     "Ranked by attributed sales in available reports")
            slide = page(heading, subtitle + "    /    " + sub)
            data = []
            for row in records[:TOP]:
                kind = _short(row.kind, 10)
                if not targets:
                    kind = {"sponsoredproducts": "SP", "sponsoredbrands": "SB",
                            "sponsoreddisplay": "SD"}.get(re.sub(r"[-_ ]", "", (row.kind or "").lower()), kind)
                data.append([_short(row.name, 29), kind, fmt.integer(row.clicks), fmt.currency(row.spend, 2),
                             fmt.integer(row.orders), fmt.currency(row.sales, 2), value("roas", ratio(row.sales, row.spend))])
            if data:
                _table(deck, slide, [4.05, 1.2, 1.05, 1.84, 1.12, 2.06, 1.23],
                       [tr("Parola chiave", "Keyword") if targets else tr("Campagna", "Campaign"),
                        tr("Tipo", "Match") if targets else tr("Formato", "Format"), labels["clicks"],
                        tr("Spesa", "Spend"), tr("Ordini", "Orders"), tr("Vendite", "Sales"), "ROAS"], data, numeric=2)
            else:
                deck.callout(slide, LEFT, 2.2, WIDTH, 1.7, tr("Dettaglio non disponibile", "No detail available"),
                             tr("Controlla il report Amazon Ads di questo mese per l’account selezionato.",
                                "Check this month’s Amazon Ads report for the selected account."), accent=T.TEAL)
            note(slide, tr("Il report raggruppa i target per parola chiave e tipo di corrispondenza. Le ricerche effettive degli utenti non sono disponibili.",
                           "Targets are grouped by keyword and match type. Actual customer search queries are unavailable.") if targets else
                 tr("SP indica Sponsored Products, SB Sponsored Brands e SD Sponsored Display. I dati delle parole chiave sono un dettaglio delle campagne.",
                    "SP means Sponsored Products, SB Sponsored Brands and SD Sponsored Display. Keyword figures are a breakdown of campaign activity."))

    source = (tr("Vendite e unità spedite da Amazon", "Amazon shipped revenue and units") + "    /    Vendor Central · SOURCING"
              if review.vendor else tr("Ricavi e unità ordinati dai clienti", "Customer orders by revenue and units") + "    /    Seller Central")
    slide = page(tr("Vendite e volumi", "Sales and volume"), source)
    retail = comparison(("revenue", "units"))
    if review.vendor:
        retail[0][0] = "Sell-out"
        retail.append(["Sell-in", EMPTY, EMPTY, EMPTY])
    _table(deck, slide, [3.9, 3.2, 3.2, 2.25], headers, retail)
    if change("revenue") != EMPTY:
        message = tr(f"Variazione delle vendite rispetto a {month(prev).lower()}    {change('revenue')}",
                     f"Sales change compared with {month(prev)}    {change('revenue')}")
    else:
        message = tr("Il confronto richiede due mesi completi e vendite precedenti diverse da zero.",
                     "Sales comparisons require two complete months and a nonzero baseline.")
    deck.text(slide, LEFT, 4.48, WIDTH, .86, message, size=21, bold=True, color=T.NAVY)
    note(slide, tr("Per il sell-in servono le fatture del fornitore verso Amazon. I report disponibili misurano le spedizioni ai clienti.",
                   "Sell-in requires supplier invoices to Amazon. The available reports measure shipments to customers.") if review.vendor else
         tr("Le unità contano i singoli articoli acquistati. Un ordine può includere più unità.",
            "Units count individual items purchased. One order can contain multiple units."))

    slide = page(tr("Pubblicità e organico", "Advertising and organic sales"),
                 tr("Quota delle vendite retail attribuita alla pubblicità e residuo stimato",
                    "Share of retail sales attributed to ads and estimated remainder"))
    for i, (period, metrics) in enumerate(((prev, previous), (now, current))):
        y = 1.87 + i * 2.13
        deck.text(slide, LEFT, y, 4.4, .42, month(period), size=18, bold=True, color=T.NAVY)
        share = metrics["share"]
        if share is None:
            reason = tr("Dati insufficienti per la ripartizione.", "Insufficient data to estimate the split.")
            if (metrics["revenue"] is not None and metrics["sales"] is not None
                    and metrics["sales"] > metrics["revenue"]):
                reason = tr("Le vendite attribuite superano il totale retail. Verifica le date e le finestre di attribuzione.",
                            "Attributed sales exceed retail revenue. Check dates and attribution windows.")
            deck.text(slide, LEFT, y + .62, WIDTH, .72, reason, size=16, color=T.SUBTLE_INK)
            continue
        paid_width = WIDTH * float(share)
        if paid_width:
            deck.rect(slide, LEFT, y + .59, paid_width, .37, T.NAVY)
        if paid_width < WIDTH:
            deck.rect(slide, LEFT + paid_width, y + .59, WIDTH - paid_width, .37, T.TEAL)
        for j, (key, part) in enumerate((("sales", share), ("organic", 1 - share))):
            line = f"{labels[key]}    {fmt.fraction(part)}    /    {fmt.currency(metrics[key], 2)}"
            deck.text(slide, LEFT + j * (WIDTH / 2), y + 1.13, WIDTH / 2, .54, line,
                      size=fit_size(line, WIDTH / 2, 15), bold=True, color=T.NAVY, align="right" if j else "left")
    note(slide, tr("L’organico stimato è la differenza tra vendite retail e vendite attribuite. Le due fonti possono registrare l’acquisto in giorni diversi.",
                   "Estimated organic sales equal retail sales less attributed sales. The two sources may record a purchase on different days."))

    if review.name is not None:
        slide = page(tr("Prodotti principali", "Leading products"), subtitle + "    /    " +
                     tr("Ricavi per ASIN nei report disponibili", "Revenue by ASIN in available reports"))
        if review.products:
            rows = [[_short(r.asin, 12), _short(r.title, 48), fmt.integer(r.units), fmt.currency(r.revenue, 2)]
                    for r in review.products[:TOP]]
            _table(deck, slide, [1.8, 6.7, 1.66, 2.38],
                   ["ASIN", tr("Prodotto", "Product"), labels["units"], labels["revenue"]], rows, numeric=2)
            note(slide, tr("Verifica le scorte e la disponibilità dei prodotti con i ricavi più alti. Il dettaglio per ASIN può coprire solo parte del mese.",
                           "Check stock levels and availability for the leading products. ASIN reports may cover only part of the month."))
        else:
            deck.callout(slide, LEFT, 2.2, WIDTH, 1.7, tr("Nessun ASIN con ricavi positivi", "No ASIN with positive sales"),
                         tr("Verifica la disponibilità del report per prodotto. I totali giornalieri da soli non indicano quali ASIN sono stati venduti.",
                            "Check product report availability. Daily totals alone do not identify the items sold."), accent=T.TEAL)

    slide = page(tr("Copertura dei dati", "Data coverage"),
                 tr("Importi osservati nei report disponibili, anche in caso di copertura parziale",
                    "Observed amounts in available reports, including partially covered months"))
    states = {"full": tr("Completa", "Complete"), "partial": tr("Parziale", "Partial"), "none": tr("Assente", "Missing")}
    rows = [
        [month(m), f"{m.retail_days} / {m.days}", fmt.currency(m.revenue, 2),
         states[m.ads_coverage], fmt.currency(m.spend, 2), fmt.currency(m.sales, 2)]
        for m in (prev, now)
    ]
    _table(deck, slide, [2.3, 1.7, 2.2, 1.85, 2.12, 2.4], [
        tr("Mese", "Month"), tr("Giorni retail", "Retail days"), labels["revenue"],
        tr("Copertura Ads", "Ads coverage"), tr("Spesa Ads", "Ad spend"), labels["sales"]], rows)
    window = 14 if review.vendor else 7
    deck.callout(slide, LEFT, 3.86, WIDTH, 1.8, tr("Come leggere i risultati", "How to read the results"), [
        tr("La copertura Ads è completa quando Amazon ha fornito tutti e tre i report di campagna per ogni giorno del mese.",
           "Complete Ads coverage requires all three campaign reports for every day of the month."),
        tr(f"Sponsored Products usa una finestra di {window} giorni. Sponsored Brands e Display seguono le finestre dei rispettivi report.",
           f"Sponsored Products uses a {window}-day window. Sponsored Brands and Display use their respective report windows."),
        tr("I dati per campagna, parola chiave e prodotto possono sovrapporsi. Sommarli causerebbe doppi conteggi.",
           "Campaign, keyword and product reports overlap. Adding them together would double count results."),
    ], accent=T.NAVY)
    note(slide, tr("Il trattino segnala dati assenti, incompleti o non confrontabili. Con una base pari a zero non si calcola la variazione percentuale.",
                   "A dash indicates missing, incomplete or incomparable data. Percentage changes require a nonzero baseline."))
    return deck.to_bytes()
