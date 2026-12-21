from datetime import datetime, timezone
from enum import Enum
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sys
import types
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy.sql import column, table


ROOT = Path(__file__).resolve().parents[1]
ACCOUNTS_PATH = ROOT / "app" / "api" / "v1" / "accounts.py"
SCHEMA_PATH = ROOT / "app" / "schemas" / "account.py"


def _ensure_package(name: str, path: Path) -> None:
    module = types.ModuleType(name)
    module.__path__ = [str(path)]
    sys.modules.setdefault(name, module)


_ensure_package("app", ROOT / "app")
_ensure_package("app.api", ROOT / "app" / "api")
_ensure_package("app.api.v1", ROOT / "app" / "api" / "v1")
_ensure_package("app.schemas", ROOT / "app" / "schemas")
_ensure_package("app.models", ROOT / "app" / "models")
_ensure_package("app.core", ROOT / "app" / "core")
_ensure_package("app.services", ROOT / "app" / "services")

deps_stub = types.ModuleType("app.api.deps")
deps_stub.CurrentUser = object
deps_stub.CurrentOrganization = object
deps_stub.DbSession = object
sys.modules["app.api.deps"] = deps_stub

security_stub = types.ModuleType("app.core.security")
security_stub.encrypt_value = lambda value: value
security_stub.decrypt_value = lambda value: value
security_stub.decode_token = lambda token: None
sys.modules["app.core.security"] = security_stub

exceptions_stub = types.ModuleType("app.core.exceptions")
exceptions_stub.AmazonAPIError = type("AmazonAPIError", (Exception,), {})
sys.modules["app.core.exceptions"] = exceptions_stub

data_extraction_stub = types.ModuleType("app.services.data_extraction")
data_extraction_stub.DAILY_TOTAL_ASIN = "__DAILY_TOTAL__"
data_extraction_stub.DataExtractionService = type("DataExtractionService", (), {})
sys.modules["app.services.data_extraction"] = data_extraction_stub

config_stub = types.ModuleType("app.config")
config_stub.settings = SimpleNamespace(
    AMAZON_ADS_CLIENT_ID=None,
    AMAZON_ADS_CLIENT_SECRET=None,
    AMAZON_ADS_PROFILE_ID=None,
)
sys.modules["app.config"] = config_stub


class StubAccountType(str, Enum):
    SELLER = "seller"
    VENDOR = "vendor"


class StubSyncStatus(str, Enum):
    PENDING = "pending"
    SYNCING = "syncing"
    SUCCESS = "success"
    ERROR = "error"


amazon_account_module = types.ModuleType("app.models.amazon_account")
amazon_account_module.AccountType = StubAccountType
amazon_account_module.SyncStatus = StubSyncStatus
amazon_account_module.AmazonAccount = type("AmazonAccount", (), {})
sys.modules["app.models.amazon_account"] = amazon_account_module

product_module = types.ModuleType("app.models.product")
product_module.Product = type("Product", (), {})
sys.modules["app.models.product"] = product_module

sales_data_module = types.ModuleType("app.models.sales_data")
# A bare marker class here poisoned app.services.sales_metrics for every other
# test module in the same process: it binds SalesData at import time and then
# reads shipped_revenue/shipped_units off it. Give the stub the real columns.
_sales_table = table(
    "sales_data",
    *[
        column(name)
        for name in (
            "account_id", "date", "asin", "sku",
            "units_ordered", "units_ordered_b2b",
            "ordered_product_sales", "ordered_product_sales_b2b",
            "total_order_items", "browser_sessions", "mobile_sessions",
            "page_views", "currency",
            "shipped_revenue", "shipped_units", "shipped_cogs",
        )
    ],
)
sales_data_module.SalesData = type(
    "SalesData", (), {c.name: c for c in _sales_table.c}
)
sys.modules["app.models.sales_data"] = sales_data_module

schema_spec = spec_from_file_location("app.schemas.account", SCHEMA_PATH)
schema_module = module_from_spec(schema_spec)
assert schema_spec is not None and schema_spec.loader is not None
sys.modules["app.schemas.account"] = schema_module
schema_spec.loader.exec_module(schema_module)

accounts_spec = spec_from_file_location("accounts_under_test", ACCOUNTS_PATH)
accounts = module_from_spec(accounts_spec)
assert accounts_spec is not None and accounts_spec.loader is not None
accounts_spec.loader.exec_module(accounts)

# The exec above imported the real app.services.sales_metrics while the
# column-only SalesData stub was in place; evict it so later test files bind
# the real model (a query mixing both reads "FROM sales_data, sales_data").
sys.modules.pop("app.services.sales_metrics", None)


class FakeQuery:
    def where(self, *_args, **_kwargs):
        return self

    def order_by(self, *_args, **_kwargs):
        return self


class FakeScalarResult:
    def __init__(self, values):
        self._values = values

    def all(self):
        return self._values

    def scalar_one_or_none(self):
        return self._values[0] if self._values else None


class FakeResult:
    def __init__(self, values):
        self._values = values

    def scalars(self):
        return FakeScalarResult(self._values)

    def all(self):
        return self._values


class FakeDb:
    def __init__(self, values):
        self._values = values

    async def execute(self, _query):
        return FakeResult(self._values)


def _make_account(account_id, *, name: str, **overrides):
    base = dict(
        id=account_id,
        organization_id=uuid4(),
        account_name=name,
        account_type=StubAccountType.SELLER,
        marketplace_id="A1PA6795UKMFR9",
        marketplace_country="IT",
        is_active=True,
        last_sync_at=None,
        sync_status=StubSyncStatus.SUCCESS,
        sync_error_message=None,
        last_sync_started_at=None,
        last_sync_succeeded_at=None,
        last_sync_failed_at=None,
        last_sync_attempt_at=None,
        last_sync_heartbeat_at=None,
        sync_error_code=None,
        sync_error_kind=None,
        last_backfill_status=None,
        last_backfill_started_at=None,
        last_backfill_completed_at=None,
        last_backfill_records=None,
        last_backfill_windows_skipped=None,
        last_backfill_error=None,
        last_backfill_range_start=None,
        last_backfill_range_end=None,
        sp_api_refresh_token_encrypted="secret",
        advertising_refresh_token_encrypted=None,
        advertising_profile_id=None,
        created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        updated_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    base.update(overrides)
    return SimpleNamespace(**base)


@pytest.mark.parametrize("profile,expected", [
    ({"countryCode": "ZZ", "accountInfo": {"marketplaceStringId": "UNMAPPED"}}, "UNMAPPED"),
    ({"accountInfo": {"marketplaceStringId": "APJ6JRA9NG5V4"}, "marketplaceId": "legacy"}, "APJ6JRA9NG5V4"),
    ({"marketplace_id": "legacy"}, "legacy"),
    ({"countryCode": "IT"}, "APJ6JRA9NG5V4"),
])
def test_ads_profile_uses_amazon_marketplace_before_legacy_or_country_fallback(profile, expected):
    normalized = accounts._normalize_ads_profile({"profileId": 123, **profile})
    assert normalized.marketplace_id == expected
    assert normalized.profile_id == "123"


@pytest.mark.asyncio
@pytest.mark.parametrize("sales,units", [(1234.56, 78), (0.0, 0), (None, None)])
async def test_get_accounts_summary_includes_account_metrics(monkeypatch, sales, units):
    account_id = uuid4()
    account = _make_account(account_id, name="real")

    monkeypatch.setattr(accounts, "select", lambda *_args, **_kwargs: FakeQuery())
    monkeypatch.setattr(accounts.AmazonAccount, "organization_id", object(), raising=False)

    async def fake_load_metrics(_db, account_ids, _start_date=None, _end_date=None):
        assert account_ids == [account_id]
        return {
            account_id: {
                "total_sales_30d": sales,
                "total_units_30d": units,
                "active_asins": 9,
            }
        }

    monkeypatch.setattr(accounts, "_load_account_metrics", fake_load_metrics)

    summary = await accounts.get_accounts_summary(
        current_user=None,
        organization=SimpleNamespace(id=uuid4()),
        db=FakeDb([account]),
    )

    assert summary.total_accounts == 1
    assert summary.accounts[0].total_sales_30d == sales
    assert summary.accounts[0].total_units_30d == units
    assert summary.accounts[0].active_asins == 9


@pytest.mark.asyncio
async def test_get_accounts_summary_preserves_unknown_sales_without_metrics(monkeypatch):
    account_id = uuid4()
    account = _make_account(account_id, name="second account")

    monkeypatch.setattr(accounts, "select", lambda *_args, **_kwargs: FakeQuery())
    monkeypatch.setattr(accounts.AmazonAccount, "organization_id", object(), raising=False)

    async def fake_load_metrics(_db, _account_ids, _start_date=None, _end_date=None):
        return {}

    monkeypatch.setattr(accounts, "_load_account_metrics", fake_load_metrics)

    summary = await accounts.get_accounts_summary(
        current_user=None,
        organization=SimpleNamespace(id=uuid4()),
        db=FakeDb([account]),
    )

    assert summary.accounts[0].total_sales_30d is None
    assert summary.accounts[0].total_units_30d is None
    assert summary.accounts[0].active_asins == 0


def _org_with_ads_client_creds():
    return SimpleNamespace(
        id=uuid4(),
        settings={"advertising_api": {"client_id_enc": "x", "client_secret_enc": "y"}},
    )


def _org_without_ads_client_creds():
    return SimpleNamespace(id=uuid4(), settings={})


_IT, _DE = uuid4(), uuid4()


@pytest.fixture
def reporting_scope(monkeypatch):
    monkeypatch.setattr(accounts, "select", lambda *_: FakeQuery())
    monkeypatch.setattr(accounts.AmazonAccount, "organization_id", column("organization_id"), raising=False)
    monkeypatch.setattr(accounts.AmazonAccount, "created_at", column("created_at"), raising=False)
    org = _org_with_ads_client_creds()
    rows = [
        _make_account(profile_id, name=f"Profile {country}", organization_id=org.id,
                      account_type=StubAccountType.VENDOR, marketplace_country=country)
        for country, profile_id in (("IT", _IT), ("DE", _DE))
    ]
    org.settings["reporting_account_group"] = {
        "name": " Sample Brand ", "countries": {r.marketplace_country: str(r.id) for r in rows},
        "ignored": True,
    }
    rows.append(_make_account(uuid4(), name="Other", organization_id=org.id,
                              account_type=StubAccountType.VENDOR))
    return org, rows


@pytest.mark.asyncio
async def test_reporting_group_only_labels_list_responses(reporting_scope):
    org, rows = reporting_scope
    result = await accounts.list_accounts(None, org, FakeDb(rows))
    assert [r.reporting_group for r in result] == ["Sample Brand", "Sample Brand", None]
    assert [(r.id, r.account_name) for r in result] == [(r.id, r.account_name) for r in rows]
    assert all(r.has_ads_client_credentials for r in result)
    assert all(not hasattr(r, "reporting_group") for r in rows)
    assert accounts._account_to_response(rows[0], org).reporting_group is None
    assert org.settings["reporting_account_group"]["name"] == " Sample Brand "


@pytest.mark.asyncio
@pytest.mark.parametrize("config", [
    None, [],
    {"name": " ", "countries": {"IT": str(_IT), "DE": str(_DE)}},
    {"name": "Group", "countries": [str(_IT), str(_DE)]},
    {"name": "Group", "countries": {"IT": str(_IT)}},
    {"name": "Group", "countries": {"IT": str(_IT), "DE": str(_IT)}},
    {"name": "Group", "countries": {"IT": str(_IT), "DE": "invalid"}},
    {"name": "Group", "countries": {"IT": str(_IT), "DE": []}},
    {"name": "Group", "countries": {"IT": str(_IT), "DE": str(uuid4())}},
])
async def test_invalid_group_configuration_keeps_profiles_separate(reporting_scope, config):
    org, rows = reporting_scope
    org.settings["reporting_account_group"] = config
    result = await accounts.list_accounts(None, org, FakeDb(rows))
    assert all(r.reporting_group is None for r in result)


@pytest.mark.asyncio
@pytest.mark.parametrize("index,field,value", [
    (2, "account_name", "sample brand"),
    (1, "is_active", False),
    (1, "account_type", StubAccountType.SELLER),
    (1, "organization_id", uuid4()),
    (1, "marketplace_country", "FR"),
])
async def test_reporting_group_is_all_or_nothing(reporting_scope, index, field, value):
    org, rows = reporting_scope
    setattr(rows[index], field, value)
    result = await accounts.list_accounts(None, org, FakeDb(rows))
    assert all(r.reporting_group is None for r in result)


def test_ads_connection_state_missing_client_credentials():
    account = _make_account(uuid4(), name="MyStore")
    response = accounts._account_to_response(account, _org_without_ads_client_creds())
    assert response.ads_connection_state.value == "missing_client_credentials"
    assert response.has_ads_client_credentials is False


def test_ads_connection_state_missing_refresh_token_when_client_creds_present():
    account = _make_account(uuid4(), name="MyStore")
    response = accounts._account_to_response(account, _org_with_ads_client_creds())
    assert response.ads_connection_state.value == "missing_refresh_token"
    assert response.has_ads_client_credentials is True
    assert response.has_advertising_refresh_token is False


def test_ads_connection_state_missing_profile_when_token_present():
    account = _make_account(
        uuid4(),
        name="MyStore",
        advertising_refresh_token_encrypted="enc-token",
    )
    response = accounts._account_to_response(account, _org_with_ads_client_creds())
    assert response.ads_connection_state.value == "missing_profile"
    assert response.has_advertising_refresh_token is True
    assert response.advertising_profile_id is None


def test_ads_connection_state_auth_failure_when_recent_sync_error():
    account = _make_account(
        uuid4(),
        name="MyStore",
        advertising_refresh_token_encrypted="enc-token",
        advertising_profile_id="123456789",
        sync_error_code="ADS_AUTH_FAILURE",
        sync_error_message="Amazon rejected the Ads token",
    )
    response = accounts._account_to_response(account, _org_with_ads_client_creds())
    assert response.ads_connection_state.value == "auth_failure"
    assert response.ads_connection_detail == "Amazon rejected the Ads token"


def test_ads_connection_state_ok_when_everything_configured():
    account = _make_account(
        uuid4(),
        name="MyStore",
        advertising_refresh_token_encrypted="enc-token",
        advertising_profile_id="123456789",
    )
    response = accounts._account_to_response(account, _org_with_ads_client_creds())
    assert response.ads_connection_state.value == "ok"
    assert response.ads_connection_detail is None
