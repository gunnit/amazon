"""A limited MT360 export can support product observations, never a market total."""
from __future__ import annotations

from .format import Formatter, truncate
from .primitives import DeckBuilder, fit_size
from .theme import DeckTheme as T

YEARS = ("2024", "2025")
MAX_PRODUCTS = 8
M, W = T.MARGIN, T.content_w()


def _label(value, limit):
    return truncate(" ".join(str(value or "").split()), limit)


def build_partial_market_deck(metrics: dict, language: str = "en") -> bytes:
    """Render only the returned ASINs, keeping the two observation sets separate."""
    source = metrics["prospect"]["source"]
    years = metrics["partial_market"]
    fmt = Formatter(language, source.get("currency"))
    it = fmt.italian
    filtered = source["scope"] == "brand"
    market = _label(source.get("market_name"), 64) or "Helium 10 Market Tracker 360"
    brand = _label(metrics.get("brand_name"), 48)
    if filtered:
        scope = ("Filtro per marchio" if it else "Brand filter") + f"  ·  {brand}"
    else:
        scope = "Tutti i marchi nei dati ricevuti" if it else "All brands in the returned data"
    provider = "Helium 10 Market Tracker 360"
    if source.get("marketplace"):
        provider += f"   ·   Amazon {_label(source['marketplace'], 12)}"
    deck = DeckBuilder("Copertura parziale" if it else "Partial coverage")

    def page(number):
        slide = deck.blank_slide()
        deck.chrome(slide, number)
        deck.text(slide, 5.55, 0.21, W + M - 5.55, 0.27, provider, size=11,
                  bold=True, color=T.NAVY, align="right")
        return slide

    slide = page(1)
    deck.text(slide, M, 1.05, W, 0.34,
              "MERCATO OSSERVATO" if it else "OBSERVED MARKET", size=14, bold=True, color=T.BRAND_PRIMARY)
    deck.text(slide, M, 1.45, W, 0.91, market, size=fit_size(market, W, 48), bold=True)
    deck.text(slide, M, 2.45, W, 0.4, scope, size=17, color=T.SUBTLE_INK)
    tile_w = (W - 0.25) / 2
    for i, year in enumerate(YEARS):
        data = years[year]
        counts = f"{fmt.integer(data['received'])} / {fmt.integer(data['expected'])}"
        label = "prodotti ricevuti / dichiarati" if it else "products returned / reported"
        deck.kpi(slide, M + i * (tile_w + 0.25), 3.28, tile_w, 1.65,
                 f"{year}   ·   {label}", counts, fill=(T.NAVY, T.STEEL_BLUE)[i])
    deck.text(slide, M, 5.45, W, 0.85, (
        "Helium 10 ha restituito solo una parte dei prodotti dichiarati. Gli ASIN mancanti potrebbero cambiare "
        "l’ordine dei prodotti per ricavi stimati." if it else
        "Helium 10 returned only part of the reported product list. Missing ASINs could change the order "
        "of products by estimated revenue."
    ), size=17, color=T.NAVY)
    deck.text(slide, M, 6.92, W - 1, 0.28, "Inthezon   ·   Libera Brand Building Group", size=10, color=T.SUBTLE_INK)

    coverage = []
    for index, year in enumerate(YEARS, start=2):
        slide = page(index)
        data = years[year]
        products = data["products"][:MAX_PRODUCTS]
        coverage.append([year, *(fmt.integer(data[k]) for k in ("expected", "received", "matched")),
                         fmt.integer(len(products))])
        title = "Prodotti osservati" if it else "Observed products"
        deck.heading(slide, f"{year}   ·   {title}", scope)
        if products:
            caption = ("ASIN ordinati per ricavi stimati, dal più alto al più basso." if it else
                       "ASINs in descending order of estimated revenue.")
            deck.text(slide, M, 1.96, W, 0.35, caption, size=14, bold=True, color=T.NAVY)
            headers = (["ASIN", "Prodotto", "Ricavi stimati", "Unità stimate"] if it else
                       ["ASIN", "Product", "Est. revenue", "Est. units"])
            rows = [
                [p["asin"], _label(p.get("product_name"), 44) or fmt.EMPTY,
                 fmt.currency(p.get("revenue")), fmt.integer(p.get("units"))]
                for p in products
            ]
            deck.table(slide, M, 2.41, headers, rows, [1.68, W - 5.68, 2.15, 1.85])
        else:
            if filtered:
                empty = ("Nessun ASIN ricevuto corrisponde al marchio selezionato." if it else
                         "No returned ASIN matched the selected brand.")
            else:
                empty = "Nessun ASIN disponibile per questo anno." if it else "No ASIN was available for this year."
            deck.callout(slide, M, 2.8, W, 1.64, empty,
                         "L’assenza di dati non indica vendite pari a zero." if it else
                         "Missing observations do not imply zero sales.")
        note = ("Prodotti ricevuti" if it else "Products returned") + (
            f"   {fmt.integer(data['received'])} / {fmt.integer(data['expected'])}"
        )
        selection = "ASIN mostrati" if it else "ASINs shown"
        deck.rect(slide, M, 6.19, W, 0.02, T.HAIRLINE)
        deck.text(slide, M, 6.39, W, 0.37,
                  f"{note}      ·      {selection}   {len(products)} / {fmt.integer(data['matched'])}",
                  size=13, bold=True, color=T.NAVY)

    slide = page(4)
    deck.heading(slide, "Metodo e copertura" if it else "Method and coverage", market)
    headers = (["Anno", "Dichiarati", "Ricevuti", "Selezionati", "In tabella"] if it else
               ["Year", "Reported", "Returned", "Selected", "Shown"])
    deck.table(slide, M, 1.86, headers, coverage, [1.45] + [(W - 1.45) / 4] * 4)
    if filtered:
        selection = ("Tra gli ASIN ricevuti, abbiamo selezionato solo quelli del marchio indicato." if it else
                     "We selected only ASINs matching the brand filter from the returned products.")
    else:
        selection = ("Abbiamo incluso tutti i marchi presenti nei dati ricevuti." if it else
                     "We included all brands represented in the returned data.")
    steps = [
        ("Fonte" if it else "Source",
         "Helium 10 indica quanti prodotti comprende il mercato. Il conteggio dei ricevuti considera solo "
         "i prodotti presenti nei dati restituiti." if it else
         "Helium 10 reports a product count for the market. The returned count includes only products "
         "present in the data we received."),
        ("Selezione" if it else "Selection", selection + (
            " Ogni tabella mostra fino a otto ASIN." if it else " Each table shows up to eight ASINs."
        )),
        ("Limiti" if it else "Limitations",
         "Helium 10 stima ricavi e unità per singolo ASIN. I prodotti disponibili possono cambiare da un "
         "anno all’altro, quindi i due elenchi vanno letti separatamente." if it else
         "Helium 10 estimates revenue and units for each ASIN. Available products can differ between "
         "years, so read each list independently."),
    ]
    for i, (title, body) in enumerate(steps):
        y = 3.54 + i * 1.07
        deck.text(slide, M, y, 2.3, 0.46, title, size=16, bold=True, color=T.NAVY)
        deck.text(slide, M + 2.5, y, W - 2.5, 0.92, body, size=14, color=T.SUBTLE_INK)
    return deck.to_bytes()
