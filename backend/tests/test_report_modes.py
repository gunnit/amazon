from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.api.v1.reports import generate_quarterly_report
from app.schemas.report import QuarterlyReportRequest
from app.services.quarterly_report import monthly, strategy, service


def request(**options):
    values = dict(account_ids=[uuid4()], year=2025, quarter=4, start_date=date(2024, 2, 1),
                  end_date=date(2024, 2, 29), report_mode="monthly")
    return QuarterlyReportRequest(**{**values, **options})


@pytest.mark.parametrize("invalid", [
    {"start_date": None, "end_date": None}, {"end_date": date(2024, 2, 28)},
    {"account_ids": [uuid4(), uuid4()]}, {"start_date": date(2024, 1, 1)}, {"category": "item"},
    {"report_mode": "strategy", "start_date": date(2022, 6, 1)}, {"report_mode": "other"},
    {"start_date": date(2099, 1, 1), "end_date": date(2099, 1, 31)},
])
def test_reject_mismatched_modes(invalid):
    with pytest.raises(ValidationError):
        request(**invalid)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,module", [("monthly", monthly), ("strategy", strategy)])
async def test_mode_routing_and_ownership(mode, module, monkeypatch):
    payload = request(report_mode=mode, presentation_mode=True)
    db, result = AsyncMock(), MagicMock()
    db.execute.return_value = result
    org = SimpleNamespace(id=uuid4())
    generator = AsyncMock(return_value=b"deck")
    monkeypatch.setattr(module, "generate_" + mode + "_deck", generator)
    result.scalars.return_value.all.return_value = []
    with pytest.raises(HTTPException) as error:
        await generate_quarterly_report(payload, None, org, db)
    assert error.value.status_code == 404
    generator.assert_not_called()
    result.scalars.return_value.all.return_value = payload.account_ids
    response = await generate_quarterly_report(payload, None, org, db)
    assert response.body == b"deck" and response.media_type == service.PPTX_CONTENT_TYPE
    assert f'report-{mode}-2024-02-01-2024-02-29-presentation.pptx' in response.headers["Content-Disposition"]
    scope = generator.await_args.args[1]
    assert scope.organization_id == org.id and scope.presentation_mode and scope.year == 2024 and scope.quarter == 1
