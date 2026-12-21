from types import SimpleNamespace
import os
from uuid import uuid4

import pytest

from app.core.amazon.sp_api_client import SPAPIClient
from app.services.market_research_service import _fetch_product_data


MP = "ATVPDKIKX0DER"
OTHER = "OTHER"


def catalog_item():
    return {
        "asin": "B0EXAMPLE1",
        "summaries": [
            {"marketplaceId": OTHER, "itemName": "Other title"},
            {"marketplaceId": MP, "itemName": "Example", "websiteDisplayGroup": "home",
             "websiteDisplayGroupName": "Home", "browseClassification": {"displayName": "Vases"}},
        ],
        "classifications": [{"marketplaceId": MP, "classifications": [
            {"displayName": "Vases", "parent": {"displayName": "Home"}}]}],
        "salesRanks": [
            {"marketplaceId": OTHER, "displayGroupRanks": [{"rank": 4, "websiteDisplayGroup": "home"}]},
            {"marketplaceId": MP, "classificationRanks": [{"rank": 3, "title": "Vases"}],
             "displayGroupRanks": [{"rank": 19, "websiteDisplayGroup": "other", "title": "Other"},
                                   {"rank": 811, "websiteDisplayGroup": "home", "title": "Home"}]},
        ],
        "attributes": {"list_price": [{"marketplace_id": MP, "value_with_tax": 90, "currency": "USD"}]},
    }


def client_for(item):
    client = SPAPIClient.__new__(SPAPIClient)
    client.marketplace = SimpleNamespace(marketplace_id=MP)
    client.account_type = "vendor"
    client._catalog_api = lambda: SimpleNamespace(
        get_catalog_item=lambda **kwargs: SimpleNamespace(payload=item),
        search_catalog_items=lambda **kwargs: SimpleNamespace(payload={"items": [item]}),
    )
    return client


def test_search_and_research_use_the_requested_market_and_department_bsr():
    item = catalog_item()
    client = client_for(item)
    product = _fetch_product_data(client, item["asin"], enrich_third_party=False)
    search, = client.search_catalog_by_keyword("example")
    competitor, = client.search_competitor_asins("example", source_asin="B0EXAMPLE2")
    for row in (product, search, competitor):
        assert row["title"] == "Example"
        assert row["bsr"] == 811
        assert row["bsr_category"] == "Home"


def test_rank_uses_its_published_department_when_the_item_is_merchandised_elsewhere():
    from app.core.amazon.catalog_metrics import catalog_fields
    item = catalog_item()
    item["salesRanks"][1]["displayGroupRanks"] = [{"rank": 32, "websiteDisplayGroup": "appliances", "title": "Appliances"}]
    fields = catalog_fields(item, MP)
    assert (fields["bsr"], fields["bsr_category"]) == (32, "Appliances")
    item["salesRanks"][1]["displayGroupRanks"].append({"rank": 9, "websiteDisplayGroup": "tools", "title": "Tools"})
    assert catalog_fields(item, MP)["bsr"] is None


def test_a_subcategory_rank_and_reference_price_are_not_a_department_rank_or_live_offer():
    item = catalog_item()
    item["salesRanks"][1].pop("displayGroupRanks")
    client = client_for(item)
    research = _fetch_product_data(client, item["asin"], enrich_third_party=False)
    search, = client.search_catalog_by_keyword("example")
    for row in (search, research):
        assert row.get("bsr") is None
        assert row.get("price") is None
    assert research["status"] == "unknown"


def test_catalogue_reference_price_requires_the_correct_market_and_price_field():
    from decimal import Decimal

    item = catalog_item()
    item["attributes"]["list_price"].insert(0, {"marketplace_id": OTHER, "value": 55})
    client = client_for(item)
    assert client._extract_catalog_price_amount(item) == Decimal(90)
    item["attributes"]["list_price"] = [{"marketplace_id": MP, "currency": "USD"}]
    item["attributes"]["arbitrary_price_history"] = [{"value": "491"}]
    assert client._extract_catalog_price_amount(item) is None


def test_market_price_prefers_new_customer_featured_offer_and_never_guesses_its_seller():
    client = client_for(catalog_item())
    payload = {"Summary": {
        "LowestPrices": [{"condition": "New", "LandedPrice": {"Amount": 11}}],
        "BuyBoxPrices": [{"condition": "Used", "LandedPrice": {"Amount": 4}},
                         {"condition": "New", "LandedPrice": {"Amount": 15}}],
    }, "Offers": [{"SellerId": "unknown-winner", "ListingPrice": {"Amount": 7}}]}
    assert client._extract_price_amount(payload) == 15
    assert client._extract_offer_snapshot(payload)["buy_box_seller_id"] is None
    offer = payload["Offers"][0]
    offer.update(IsBuyBoxWinner=True, IsFulfilledByAmazon=True, Shipping={"Amount": 2})
    snapshot = client._extract_offer_snapshot(payload)
    assert snapshot["is_fba"] is True
    assert snapshot["buy_box_price"] == 9


def test_comparison_includes_only_competitors_in_the_same_department():
    from app.services.market_research_service import MarketResearchService

    report = SimpleNamespace(product_snapshot={"bsr": 100, "bsr_category": "Home"}, competitor_data=[
        {"bsr": 30, "bsr_category": "Garden"}, {"bsr": 80}, {"bsr": 120, "bsr_category": "Home"},
    ])
    result = MarketResearchService(None).get_comparison_matrix(report)
    rank = next(dim for dim in result["dimensions"] if dim["name"] == "bsr")
    assert rank["competitors_with_data"] == 1
    assert rank["competitor_avg"] == 120
    assert rank["client_rank"] == 1


def test_market_pdf_preserves_common_offer_prices_and_market_currency():
    from app.services.pdf_service import MarketResearchPdfBuilder, _usable_prices

    report = SimpleNamespace(product_snapshot={}, competitor_data=[], ai_analysis={}, title="Example", marketplace="GB")
    assert MarketResearchPdfBuilder(report)._format_price(12) == "GBP 12.00"
    assert _usable_prices([12, 12, 12, 15]) == [12, 12, 12, 15]


@pytest.mark.asyncio
@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="requires PostgreSQL")
async def test_catalogue_reconciliation_preserves_manual_prices_and_upserts_daily_rank(monkeypatch):
    from sqlalchemy import delete, select
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from app.models.amazon_account import AmazonAccount, AccountType
    from app.models.product import BSRHistory, Product
    from app.models.user import Organization
    from scripts import reconcile_catalog_metrics as repair

    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(repair, "AsyncSessionLocal", sessions)
    item = catalog_item()
    manual = {**item, "asin": "B0EXAMPLE2"}
    client = SimpleNamespace(get_catalog_metrics_batch=lambda _: {item["asin"]: item, manual["asin"]: manual})
    monkeypatch.setattr(repair.DataExtractionService, "_create_sp_api_client", lambda *_: client)
    org_id = uuid4()
    try:
        async with sessions() as db:
            db.add(Organization(id=org_id, name=org_id.hex, slug=org_id.hex))
            await db.flush()
            account = AmazonAccount(organization_id=org_id, account_name="Synthetic", account_type=AccountType.VENDOR,
                                    marketplace_id=MP, marketplace_country="US", is_active=True)
            db.add(account)
            await db.flush()
            db.add_all([Product(account_id=account.id, asin=item["asin"], current_price=17),
                        Product(account_id=account.id, asin=manual["asin"], source="manual_import", current_price=18)])
            await db.commit()
        await repair.reconcile(account.id, org_id, False)
        async with sessions() as db:
            assert (await db.scalars(select(Product.current_price).where(Product.account_id == account.id)
                                     .order_by(Product.asin))).all() == [17, 18]
        for _ in range(2):
            await repair.reconcile(account.id, org_id, True)
        async with sessions() as db:
            rows = (await db.execute(select(Product.current_price, Product.current_bsr).where(
                Product.account_id == account.id).order_by(Product.asin))).all()
            assert rows == [(90, 811), (18, 811)]
            history = (await db.execute(select(BSRHistory.category, BSRHistory.bsr)
                       .join(Product, Product.id == BSRHistory.product_id)
                       .where(Product.account_id == account.id))).all()
            assert history == [("Home", 811), ("Home", 811)]
    finally:
        async with sessions() as db:
            await db.execute(delete(Organization).where(Organization.id == org_id))
            await db.commit()
        await engine.dispose()


def _reference_pdf_builder():
    from datetime import datetime
    from app.services.pdf_service import MarketResearchPdfBuilder

    products = [
        {"asin": f"B0DEMO{i:04d}", "title": f"Product {i}", "price": price, "bsr": rank,
         "bsr_category": "Rice" if i < 6 else "Books", "brand": f"Brand {i}"}
        for i, (price, rank) in enumerate([
            (14.30, 531), (None, 1180), (34.06, 2485), (11.80, 23098),
            (7.95, 52125), (7.40, None), (19.50, 5),
        ])
    ]
    report = SimpleNamespace(
        product_snapshot={"title": "A long reference title for a special edition of rice from a fictional mill",
                          "asin": "B0DEMO9999", "price": 11.70, "bsr": 16757, "bsr_category": "Rice"},
        competitor_data=products, ai_analysis={}, title="Market Research: A long reference title for",
        marketplace="IT", language="it", completed_at=datetime(2026, 3, 1),
    )
    return MarketResearchPdfBuilder(report, language="it")


def test_market_pdf_percentages_and_cards_use_same_competitors(monkeypatch):
    import re

    builder = _reference_pdf_builder()
    assert builder.title.endswith("…")
    cards = {}
    render = builder._metric_card

    def capture(label, value, sub=""):
        cards[label] = (value, sub)
        return render(label, value, sub)

    monkeypatch.setattr(builder, "_metric_card", capture)
    data = builder.build()
    assert data.startswith(b"%PDF")
    # Cover, executive summary, competitor table. No empty AI analysis page.
    assert len(re.findall(rb"/Type\s*/Page\b", data)) == 3
    assert cards[builder._t("exec_total_products")][0] == "7"
    assert cards[builder._t("exec_avg_bsr") + " (n=5)"][0] == "15,884"
    assert cards[builder._t("exec_bsr") + " (n=5)"][1].startswith("+5.5%")
    assert cards[builder._t("exec_avg_price") + " (n=6)"][0] == builder._format_price(95.01 / 6)
    assert cards[builder._t("exec_price") + " (n=6)"][1].startswith("-26.1%")
