"""Market Research must keep product metrics tied to their ASIN and source."""
from types import SimpleNamespace

import pytest

from app.core.amazon.sp_api_client import SPAPIClient
from app.services.market_research_service import _fetch_product_data, _seed_market_search_snapshots


ASIN = "B0EXAMPLE1"
OTHER = "B0EXAMPLE2"
IT = "APJ6JRA9NG5V4"
FR = "A13V1IB3VIYZZH"


def _snapshot(catalog, *, pricing=None, offers=None):
    client = SPAPIClient.__new__(SPAPIClient)
    client.marketplace = SimpleNamespace(marketplace_id=IT)
    client.account_type = "seller"
    client._catalog_api = lambda: SimpleNamespace(
        get_catalog_item=lambda **kwargs: SimpleNamespace(payload=catalog)
    )
    client._products_api = lambda: SimpleNamespace(
        get_competitive_pricing_for_asins=lambda asins: SimpleNamespace(payload=pricing),
        get_item_offers=lambda **kwargs: SimpleNamespace(payload=offers),
    )
    return _fetch_product_data(client, ASIN, enrich_third_party=False)


def test_reviews_match_the_marketplace_in_catalog_arrays():
    snapshot = _snapshot({"asin": ASIN, "attributes": {"customer_reviews": [
        {"marketplace_id": FR, "average_rating": 1, "review_count": 92},
        {"marketplace_id": IT, "rating": [{"value": "4,7"}], "review_count": {"value": "123"}},
    ]}})
    assert (snapshot.get("rating"), snapshot.get("review_count")) == (4.7, 123)


def test_explicit_zero_reviews_and_zero_offers_are_not_missing():
    snapshot = _snapshot(
        {"attributes": {"customer_reviews": {"average_rating": 0, "review_count": 0}}},
        offers={"ASIN": ASIN, "Summary": {"TotalOfferCount": 0}},
    )
    assert snapshot.get("review_count") == 0
    assert snapshot.get("rating") is None
    assert snapshot.get("offer_count") == 0
    assert snapshot["status"] == "inactive"


def test_a_featured_offer_supplies_a_price_but_seller_feedback_is_not_a_product_rating():
    snapshot = _snapshot(
        {"attributes": {"customerReviews": {"marketplaceId": IT, "reviewCount": 0}}},
        offers={"Identifier": {"ASIN": ASIN, "MarketplaceId": IT},
                "Offers": [{"IsBuyBoxWinner": True, "ListingPrice": {"Amount": 19.9},
                            "SellerFeedbackRating": {"FeedbackCount": 7, "SellerPositiveFeedbackRating": 100}}]},
    )
    assert snapshot["price"] == 19.9
    assert snapshot.get("review_count") == 0
    assert snapshot.get("rating") is None


def test_invalid_offers_payload_does_not_discard_valid_catalog_and_pricing():
    snapshot = _snapshot(
        {"attributes": {"customerReviews": {"averageRating": {"average": "4.3"}, "reviewCount": 44}}},
        pricing=[{"ASIN": ASIN, "Product": {"CompetitivePricing": {
            "CompetitivePrices": [{"Price": {"LandedPrice": {"Amount": 15}}}],
        }}}],
        offers=[{"ASIN": OTHER}],
    )
    assert (snapshot["price"], snapshot["rating"], snapshot["review_count"]) == (15, 4.3, 44)


@pytest.mark.parametrize("reviews", [
    {"marketplaceId": FR, "averageRating": 4, "reviewCount": 9},
    {"averageRating": True, "reviewCount": 1.5},
    {"averageRating": 6, "reviewCount": -1},
    {"averageRating": "inf", "reviewCount": "NaN"},
    {"asin": OTHER, "averageRating": 4, "reviewCount": 99},
])
def test_reviews_reject_ambiguous_or_invalid_values(reviews):
    snapshot = _snapshot({"attributes": {"customerReviews": reviews}})
    assert snapshot.get("rating") is None
    assert snapshot.get("review_count") is None


def test_another_product_or_market_cannot_supply_reviews_or_an_offer():
    snapshot = _snapshot(
        {"asin": OTHER, "attributes": {"customerReviews": {"averageRating": 4.5, "reviewCount": 4}}},
        pricing=[{"ASIN": OTHER, "Product": {"CompetitivePricing": {
            "CompetitivePrices": [{"Price": {"LandedPrice": {"Amount": 50}}}],
        }}}],
        offers={"Identifier": {"ASIN": ASIN, "MarketplaceId": FR},
                "Offers": [{"IsBuyBoxWinner": True, "ListingPrice": {"Amount": 33}}]},
    )
    assert snapshot.get("price") is None
    assert snapshot.get("review_count") is None
    assert snapshot.get("rating") is None
    assert snapshot.get("offer_count") is None


def test_report_seeds_only_missing_metrics_with_their_own_source_and_date():
    reference = {"asin": ASIN, "price": 18.9, "metric_sources": {"price": "amazon"}}
    competitor = {"asin": OTHER, "review_count": 0, "helium10_fields": ["estimated_revenue"]}
    unseen = {"asin": "B0EXAMPLE3"}
    _seed_market_search_snapshots([reference, competitor, unseen], [
        {"asin": OTHER.lower(), "price": 22, "rating": 4.1, "review_count": 100,
         "helium10_fields": ["price", "review_count"],
         "metric_sources": {"price": "helium10", "rating": "tracked", "review_count": "helium10"},
         "metric_dates": {"rating": "2026-12-20", "review_count": "2026-12-19"}},
        {"asin": ASIN, "price": 50, "rating": 4.8, "review_count": 10,
         "helium10_fields": ["price", "rating", "review_count"],
         "metric_sources": {"price": "helium10", "rating": "helium10", "review_count": "helium10"},
         "metric_dates": {"price": "2026-12-19", "review_count": "2026-12-20"}},
    ])
    assert reference["price"] == 18.9 and reference["rating"] == 4.8 and reference["review_count"] == 10
    assert reference["helium10_fields"] == ["rating", "review_count"]
    assert reference["metric_sources"] == {"price": "amazon", "rating": "helium10", "review_count": "helium10"}
    assert reference["metric_dates"] == {"review_count": "2026-12-20"}
    assert competitor["price"] == 22 and competitor["rating"] == 4.1 and competitor["review_count"] == 0
    assert competitor["helium10_fields"] == ["estimated_revenue", "price"]
    assert competitor["metric_sources"] == {"price": "helium10", "rating": "tracked"}
    assert competitor["metric_dates"] == {"rating": "2026-12-20"}
    assert unseen == {"asin": "B0EXAMPLE3"}


def test_report_discards_conflicting_and_unusable_seeds():
    reference = {"asin": ASIN}
    competitor = {"asin": OTHER}
    _seed_market_search_snapshots([reference, competitor], [
        {"asin": ASIN, "price": float("inf"), "rating": 8, "review_count": -1,
         "helium10_fields": ["price"], "metric_sources": {"rating": "helium10"}},
        {"asin": OTHER, "price": 34},
        {"asin": OTHER.lower(), "price": 49},
    ])
    assert reference == {"asin": ASIN}
    assert competitor == {"asin": OTHER}
