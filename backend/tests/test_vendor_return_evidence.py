import pytest

from app.services.data_extraction import DAILY_TOTAL_ASIN


@pytest.mark.parametrize(("aggregate", "children", "known", "total"), [
    (0, {}, {}, 0),
    (None, {}, {}, None),
    (6, {"A": 2, "B": None}, {"A": 2}, 6),
    (0, {"A": None}, {}, 0),
    (1, {"A": 2}, {"A": 2}, None),
    (5, {"A": 2}, {"A": 2}, None),
    (1, {"A": 1, "B": 0}, {"A": 1, "B": 0}, 1),
    (None, {"A": 1, "B": 0}, {"A": 1, "B": 0}, None),
    (-1, {"A": -1, "B": False}, {}, None),
])
def test_vendor_return_evidence_preserves_field_level_coverage(aggregate, children, known, total):
    from app.services.data_extraction import _vendor_return_evidence

    rows = {DAILY_TOTAL_ASIN: {"customerReturns": aggregate}}
    rows.update({asin: {"customerReturns": value} if value is not None else {} for asin, value in children.items()})
    assert _vendor_return_evidence(rows) == (known, total)
