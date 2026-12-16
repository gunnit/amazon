"""Synthetic AWS/SNS responses. Never instantiate a real AWS client."""
import io
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import Mock

import pytest

from ads_collector import hourly as stream

NOW = datetime(2026, 12, 16, 11, 40, tzinfo=UTC)
BOUNDARY = NOW.replace(minute=0)
HOUR = timedelta(hours=1)
MARKET = "APJ6JRA9NG5V4"
CFG = stream.HourlyConfig(
    bucket="synthetic-bucket", owner="123456789012", profile_id="111", advertiser_id="ADV3",
    traffic_role_arn="arn:aws:iam::123456789012:role/Traffic",
    conversion_role_arn="arn:aws:iam::123456789012:role/Conversion",
    traffic_stream="traffic", conversion_stream="conversion",
)


def fetch(**overrides):
    kwargs = dict(config=CFG, profile_id="111", account_id="internal", campaign_id="999",
                  marketplace_id=MARKET, timezone="Europe/Rome", account_type="seller", now=NOW)
    return stream.fetch_hours(**(kwargs | overrides))


def delta(dataset, n):
    start = BOUNDARY - n * HOUR
    fields = dict(clicks=3, cost=1.28) if dataset == "sp-traffic" else dict(
        attributed_sales_7d=5, attributed_sales_14d=7,
    )
    return dict(dataset_id=dataset, advertiser_id="ADV3", marketplace_id=MARKET, currency="EUR",
                campaign_id="999", time_window_start=start.isoformat(), idempotency_id=f"row-{n}", **fields)


def notification(row):
    sender = stream.PUBLISHERS[row["dataset_id"]]
    return dict(Type="Notification", MessageId=row["idempotency_id"],
                TopicArn=f"arn:aws:sns:eu-west-1:{sender}:test", Timestamp=NOW.isoformat(),
                Message=json.dumps(row))


@pytest.fixture
def aws(monkeypatch):
    s3, firehose = Mock(), Mock()
    monkeypatch.setattr(stream, "_client", {"s3": s3, "firehose": firehose}.__getitem__)
    s3.get_bucket_versioning.return_value = {"Status": "Enabled"}
    s3.get_public_access_block.return_value = {"PublicAccessBlockConfiguration": dict(
        BlockPublicAcls=True, IgnorePublicAcls=True, BlockPublicPolicy=True, RestrictPublicBuckets=True,
    )}
    bucket = f"arn:aws:s3:::{CFG.bucket}"
    policy = [dict(Effect="Deny", Principal="*", Resource=bucket + "/*",
                   Action=["s3:DeleteObject", "s3:DeleteObjectVersion", "s3:ReplicateObject", "s3:ReplicateDelete"])]
    destinations = {}
    records = {}
    for dataset, name, role in (
        ("sp-traffic", CFG.traffic_stream, CFG.traffic_role_arn),
        ("sp-conversion", CFG.conversion_stream, CFG.conversion_role_arn),
    ):
        policy.append(dict(Effect="Deny", Principal="*", Resource=f"{bucket}/{dataset}/*",
                           Action="s3:PutObject", Condition={"ArnNotEquals": {"aws:PrincipalArn": role}}))
        destinations[name] = dict(BucketARN=bucket, RoleARN=role, Prefix=dataset + "/",
                                  CompressionFormat="UNCOMPRESSED")
        records[dataset] = [delta(dataset, n) for n in range(1, 169)]
    s3.get_bucket_policy.side_effect = lambda **_: {"Policy": json.dumps({"Statement": policy})}

    def describe(DeliveryStreamName):
        return {"DeliveryStreamDescription": dict(
            DeliveryStreamARN=f"arn:aws:firehose:eu-west-1:{CFG.owner}:deliverystream/{DeliveryStreamName}",
            DeliveryStreamType="DirectPut", DeliveryStreamStatus="ACTIVE",
            CreateTimestamp=NOW - 30 * 24 * HOUR, HasMoreDestinations=False,
            Destinations=[{"ExtendedS3DestinationDescription": destinations[DeliveryStreamName]}],
        )}

    def contents(dataset):
        return "".join(json.dumps(notification(r)) for r in records[dataset]).encode()

    def pages(Prefix, Bucket, ExpectedBucketOwner):
        assert Bucket == CFG.bucket and ExpectedBucketOwner == CFG.owner
        if not Prefix.endswith("2026/12/16/"):
            return [{}]
        data = contents(Prefix.split("/")[0])
        return [{"Versions": [dict(Key=Prefix + "11/delivery", Size=len(data), IsLatest=True,
                                   ETag='"test"', VersionId="v1")]}]

    def get(Key, VersionId, IfMatch, Bucket, ExpectedBucketOwner):
        assert (VersionId, IfMatch, Bucket, ExpectedBucketOwner) == ("v1", '"test"', CFG.bucket, CFG.owner)
        data = contents(Key.split("/")[0])
        return dict(Body=io.BytesIO(data), ContentLength=len(data), ETag=IfMatch, VersionId=VersionId)

    s3.get_paginator.return_value.paginate.side_effect = pages
    s3.get_object.side_effect = get
    firehose.describe_delivery_stream.side_effect = describe
    return records, policy, destinations, s3


@pytest.mark.parametrize(("kind", "total"), [("seller", 5), ("vendor", 7)])
def test_closed_campaign_hours_ignore_replays_reconcile_corrections_and_scope(aws, kind, total):
    records = aws[0]
    first = records["sp-traffic"][0]
    records["sp-traffic"].extend([
        first.copy(), dict(first, idempotency_id="correction", clicks=-1, cost=-0.08),
        dict(first, idempotency_id="unrelated", campaign_id="123"), delta("sp-traffic", 0),
    ])
    export = fetch(account_type=kind)
    assert export.source == "amazon-marketing-stream" and export.profile_id == "111"
    assert len(export.rows) == 168 and export.rows[0].start == BOUNDARY - 168 * HOUR
    assert all(r.complete and r.source == "ads" and r.sales == total for r in export.rows)
    last = export.rows[-1]
    assert (last.start, last.clicks, last.spend) == (BOUNDARY - HOUR, 2, Decimal("1.20"))


def test_lag_of_two_hours_accepted_but_not_three(aws):
    records = aws[0]
    for dataset in records:
        records[dataset] = [delta(dataset, n) for n in range(3, 171)]
    assert fetch().rows[-1].start == BOUNDARY - 3 * HOUR
    for dataset in records:
        records[dataset] = [delta(dataset, n) for n in range(4, 172)]
    with pytest.raises(stream.HourlyError):
        fetch()


@pytest.mark.parametrize("bad", [
    {"advertiser_id": "other"}, {"marketplace_id": "other"}, {"currency": "USD"},
    {"idempotency_id": ""}, {"time_window_start": "2026-12-16T00:00:00"},
    {"clicks": True}, {"cost": None}, {"cost": -2}, {"cost": "1.20"},
])
def test_invalid_or_unrelated_source_rejected(aws, bad):
    aws[0]["sp-traffic"][0].update(bad)
    with pytest.raises(stream.HourlyError):
        fetch()


@pytest.mark.parametrize("dataset", ["sp-traffic", "sp-conversion"])
def test_missing_hour_or_conflicting_id_never_becomes_zero(aws, dataset):
    rows = aws[0][dataset]
    row = rows.pop(50)
    with pytest.raises(stream.HourlyError):
        fetch()
    rows.extend([row, dict(row, extra="conflicting")])
    with pytest.raises(stream.HourlyError):
        fetch()


@pytest.mark.parametrize("fault", ["wrong_role", "public", "unversioned", "transform", "deleted", "unsafe_policy"])
def test_untrusted_or_changed_destinations_are_rejected(aws, fault):
    _, policy, destinations, s3 = aws
    if fault == "wrong_role":
        destinations["traffic"]["RoleARN"] = CFG.conversion_role_arn
    elif fault == "public":
        s3.get_public_access_block.return_value["PublicAccessBlockConfiguration"]["BlockPublicAcls"] = False
    elif fault == "unversioned":
        s3.get_bucket_versioning.return_value = {}
    elif fault == "transform":
        destinations["traffic"]["ProcessingConfiguration"] = dict(Enabled=True, Processors=[dict(Type="Lambda")])
    elif fault == "deleted":
        s3.get_paginator.return_value.paginate.side_effect = None
        s3.get_paginator.return_value.paginate.return_value = [{"DeleteMarkers": [{}]}]
    else:
        policy.pop()
    with pytest.raises(stream.HourlyError):
        fetch()
    s3.get_object.assert_not_called()


def test_profile_sunset_and_raw_or_unexpected_sns_topic_fail_closed(aws, monkeypatch):
    with pytest.raises(stream.HourlyError):
        fetch(profile_id="222")
    with pytest.raises(stream.HourlyError):
        fetch(now=stream.SUNSET)
    original = notification
    for formatter in (lambda row: row, lambda row: dict(original(row), TopicArn="untrusted")):
        monkeypatch.setitem(globals(), "notification", formatter)
        with pytest.raises(stream.HourlyError):
            fetch()


def test_aws_error_redacted(aws):
    aws[3].get_object.side_effect = RuntimeError("sensitive-id")
    with pytest.raises(stream.HourlyError) as err:
        fetch()
    assert "sensitive-id" not in str(err.value)


def test_arrival_during_read_cannot_certify_partial_week(aws):
    records, _, _, s3 = aws
    reader = s3.get_object.side_effect

    def interrupted(**kwargs):
        response = reader(**kwargs)
        if kwargs["Key"].startswith("sp-traffic/"):
            records["sp-traffic"].append(dict(records["sp-traffic"][0], idempotency_id="new"))
        return response

    s3.get_object.side_effect = interrupted
    with pytest.raises(stream.HourlyError):
        fetch()


def test_only_post_close_observations_can_establish_coverage(aws, monkeypatch):
    original = notification
    monkeypatch.setitem(globals(), "notification", lambda row: dict(
        original(row), Timestamp=row["time_window_start"],
    ))
    with pytest.raises(stream.HourlyError):
        fetch()
