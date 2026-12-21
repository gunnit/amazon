"""Read Amazon Brand Analytics terms for catalog products, without fetching reports."""
from decimal import Decimal, InvalidOperation

from sqlalchemy import Integer, and_, case, column, func, literal, select, true
from sqlalchemy.dialects.postgresql import JSONB

from app.models.amazon_account import AmazonAccount
from app.models.brand_search_term import BrandSearchTerm
from app.models.product import Product
from app.schemas.analytics import ProductSearchTerm, ProductSearchTerms


def _percentage(value):
    """Weekly shares are fractions. Keep missing or invalid evidence distinct from zero."""
    try:
        share = Decimal(str(value))
    except InvalidOperation:
        return None
    return float(share * 100) if share.is_finite() and 0 <= share <= 1 else None


async def product_search_terms(db, accounts, start_date, end_date, asin, q, offset, limit, *, include_inactive=True):
    terms = BrandSearchTerm
    entries = case(
        (func.jsonb_typeof(terms.top_clicked) == "array", terms.top_clicked),
        else_=literal([], type_=JSONB),
    )
    clicked = func.jsonb_array_elements(entries).table_valued(
        column("value", JSONB), with_ordinality="ordinality"
    )
    entry = clicked.c.value
    position = entry["rank"].astext
    rank = case((position.regexp_match(r"^[1-9][0-9]{0,8}$"), position.cast(Integer)))

    # The stored list also contains competitors. Ownership of an ASIN by
    # another selected account cannot make it a match for this account.
    matches = (
        select(
            terms.account_id, AmazonAccount.marketplace_country, terms.week_start, terms.week_end,
            terms.department, terms.search_term, terms.search_frequency_rank, Product.asin, Product.is_active,
            rank.label("rank"), entry["click_share"].astext.label("click_share"),
            entry["conversion_share"].astext.label("conversion_share"),
        )
        .select_from(terms)
        .join(AmazonAccount, AmazonAccount.id == terms.account_id)
        .join(clicked, true())
        .join(Product, and_(Product.account_id == terms.account_id, Product.asin == entry["asin"].astext))
        .where(terms.account_id.in_(accounts), terms.week_start >= start_date, terms.week_end <= end_date,
               terms.week_end == terms.week_start + 6)
        # If a product is repeated, keep its best position and the shares from that same entry.
        .distinct(terms.id, Product.asin)
        .order_by(terms.id, Product.asin, rank.asc().nulls_last(), clicked.c.ordinality)
    )
    if not include_inactive:
        matches = matches.where(Product.is_active.is_(True))
    if asin:
        matches = matches.where(Product.asin == asin)
    if q and q.strip():
        matches = matches.where(terms.search_term.icontains(q.strip(), autoescape=True))
    matches = matches.subquery()
    c = matches.c
    page = (
        select(matches, func.count().over().label("total"))
        .order_by(c.week_start.desc(), c.search_frequency_rank.asc().nulls_last(), c.search_term,
                  c.department, c.account_id, c.rank.asc().nulls_last(), c.asin)
        .offset(offset).limit(limit)
    )
    rows = (await db.execute(page)).mappings().all()
    total = rows[0]["total"] if rows else 0
    if offset and not rows:
        total = await db.scalar(select(func.count()).select_from(matches))
    items = []
    for row in rows:
        item = dict(row)
        item.pop("total")
        for field in ("click_share", "conversion_share"):
            item[field] = _percentage(item[field])
        items.append(ProductSearchTerm(**item))
    return ProductSearchTerms(items=items, total=total)
