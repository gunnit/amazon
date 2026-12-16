"""Read-only EU Marketing Stream v1 for two existing, isolated Firehose streams.

The deployment must restrict PutRecord/Batch to the Amazon SNS subscription
roles, and the two S3 writer roles to their own Firehose streams, from bucket
creation onward. No imports, transformations, raw SNS delivery, replication,
or lifecycle expiration during the observation period. The caller verifies the
profile's advertiser ID and active subscription ARNs. A bucket policy alone
cannot establish who was allowed to write to Firehose in the past.

Coverage means explicit closed-hour observations on both feeds for the selected
campaign. Conversion attribution can still change. Loss upstream of Firehose
cannot be inferred from S3 and requires separate delivery monitoring.

https://advertising.amazon.com/API/docs/en-us/guides/amazon-marketing-stream/onboarding/firehose/manual-steps
https://advertising.amazon.com/API/docs/en-us/guides/amazon-marketing-stream/v2/dataset-migration-guide
https://docs.aws.amazon.com/sns/latest/dg/firehose-archived-message-format-S3.html
https://docs.aws.amazon.com/firehose/latest/dev/basic-deliver.html
"""
import json
import re
from contextlib import closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated

import boto3
from botocore.config import Config
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.services.ads_automation.daypart import HOUR, WEEK, Hour, hourly
from app.services.ads_automation.intake import StreamExport
from app.services.ads_automation.optimizer import attribution_days

REGION = "eu-west-1"
PUBLISHERS = {"sp-traffic": "668473351658", "sp-conversion": "562877083794"}
SUNSET = datetime(2027, 6, 30, tzinfo=UTC)
LIMIT = 96 * 1024 * 1024
StreamName = Annotated[str, Field(pattern=r"^[a-zA-Z0-9._-]{1,64}$")]


class HourlyConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    bucket: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$")
    owner: str = Field(pattern=r"^[0-9]{12}$")
    profile_id: str = Field(pattern=r"^[1-9][0-9]{0,49}$")
    advertiser_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,100}$")
    traffic_role_arn: str
    conversion_role_arn: str
    traffic_stream: StreamName
    conversion_stream: StreamName

    @model_validator(mode="after")
    def distinct(self):
        roles = {self.traffic_role_arn, self.conversion_role_arn}
        pattern = rf"arn:aws:iam::{self.owner}:role/[a-zA-Z0-9+=,.@_/-]+"
        if (len(roles) != 2 or self.traffic_stream == self.conversion_stream
                or not all(re.fullmatch(pattern, role) for role in roles)):
            raise ValueError("Isola i due flussi Firehose con ruoli separati dello stesso account AWS.")
        return self


class HourlyError(ValueError):
    """Only redacted, operator-safe errors may cross the collector boundary."""


def _check(condition):
    if not condition:
        raise HourlyError("Origine o contenuto dei dati orari Ads non verificabile.")


def _unique(pairs):
    obj = dict(pairs)
    _check(len(pairs) == len(obj))
    return obj


def _client(service):
    return boto3.client(
        service, region_name=REGION, endpoint_url=f"https://{service}.{REGION}.amazonaws.com",
        verify=True, config=Config(
            signature_version="s3v4" if service == "s3" else "v4",
            ignore_configured_endpoint_urls=True, connect_timeout=4, read_timeout=10,
            retries={"total_max_attempts": 2},
        ),
    )


def _check_source(cfg, s3, firehose, oldest):
    bucket = dict(Bucket=cfg.bucket, ExpectedBucketOwner=cfg.owner)
    _check(s3.get_bucket_versioning(**bucket).get("Status") == "Enabled")
    block = s3.get_public_access_block(**bucket)["PublicAccessBlockConfiguration"]
    _check(all(block[key] is True for key in (
        "BlockPublicAcls", "IgnorePublicAcls", "BlockPublicPolicy", "RestrictPublicBuckets",
    )))
    arn = f"arn:aws:s3:::{cfg.bucket}"
    policy = json.loads(s3.get_bucket_policy(**bucket)["Policy"], object_pairs_hook=_unique)
    denies = [s for s in policy["Statement"] if s.get("Effect") == "Deny" and s.get("Principal") == "*"]
    # Require explicit unconditional deletion/replication denials as well as a
    # separate PutObject denial excepting exactly one trusted role per prefix.
    forbidden = {"s3:DeleteObject", "s3:DeleteObjectVersion", "s3:ReplicateObject", "s3:ReplicateDelete"}
    _check(any(s["Resource"] == arn + "/*" and not s.get("Condition")
               and forbidden.issubset(s["Action"]) for s in denies))
    for dataset, stream, role in (
        ("sp-traffic", cfg.traffic_stream, cfg.traffic_role_arn),
        ("sp-conversion", cfg.conversion_stream, cfg.conversion_role_arn),
    ):
        prefix = dataset + "/"
        _check(any(s["Resource"] == f"{arn}/{prefix}*" and s["Action"] == "s3:PutObject"
                   and s.get("Condition") == {"ArnNotEquals": {"aws:PrincipalArn": role}} for s in denies))
        desc = firehose.describe_delivery_stream(DeliveryStreamName=stream)["DeliveryStreamDescription"]
        _check(desc["DeliveryStreamARN"] == f"arn:aws:firehose:{REGION}:{cfg.owner}:deliverystream/{stream}"
               and desc["DeliveryStreamType"] == "DirectPut" and desc["DeliveryStreamStatus"] == "ACTIVE"
               and desc["CreateTimestamp"] <= oldest and desc.get("LastUpdateTimestamp", oldest) <= oldest
               and desc["HasMoreDestinations"] is False)
        destination, = desc["Destinations"]
        dest = destination["ExtendedS3DestinationDescription"]
        _check(dest["BucketARN"] == arn and dest["RoleARN"] == role
               and dest["Prefix"] in (prefix, prefix + "!{timestamp:yyyy/MM/dd/HH}/")
               and dest.get("CustomTimeZone", "UTC") in ("", "UTC")
               and dest["CompressionFormat"] == "UNCOMPRESSED"
               and not dest.get("DynamicPartitioningConfiguration", {}).get("Enabled")
               and not dest.get("DataFormatConversionConfiguration", {}).get("Enabled"))
        processing = dest.get("ProcessingConfiguration", {})
        if processing.get("Enabled"):
            _check([p["Type"] for p in processing["Processors"]] == ["AppendDelimiterToRecord"])


def _inventory(s3, bucket, boundary):
    # Partition by *arrival*, not attribution. Include an extra day before
    # the oldest possible window for buffers straddling a UTC date boundary.
    files = {}
    size = 0
    pages = s3.get_paginator("list_object_versions")
    for dataset in PUBLISHERS:
        for days in range(10):
            prefix = f"{dataset}/{boundary - timedelta(days=days):%Y/%m/%d}/"
            for page in pages.paginate(**bucket, Prefix=prefix):
                _check(not page.get("DeleteMarkers"))
                for obj in page.get("Versions", []):
                    key = obj["Key"]
                    size += obj["Size"]
                    _check(key.startswith(prefix) and key not in files and obj["IsLatest"] is True
                           and obj["VersionId"] not in ("", "null") and obj["ETag"]
                           and 0 < obj["Size"] <= 16 * 1024 * 1024 and size <= LIMIT and len(files) < 4096)
                    files[key] = (obj["VersionId"], obj["ETag"], obj["Size"])
    return files


def _notifications(s3, bucket, key, version, etag, size):
    result = s3.get_object(**bucket, Key=key, VersionId=version, IfMatch=etag)
    with closing(result["Body"]) as body:
        _check(result["VersionId"] == version and result["ETag"] == etag and result["ContentLength"] == size)
        raw = body.read(size + 1)
    _check(len(raw) == size)
    # Firehose can concatenate records directly or insert newlines.
    text = raw.decode("utf-8").strip()
    decoder = json.JSONDecoder(object_pairs_hook=_unique)
    pos = 0
    _check(text)
    while pos < len(text):
        message, pos = decoder.raw_decode(text, pos)
        while pos < len(text) and text[pos].isspace():
            pos += 1
        yield message


def _timestamp(value):
    moment = datetime.fromisoformat(value)
    _check(moment.utcoffset() is not None)
    return moment.astimezone(UTC)


def _amount(value):
    _check(type(value) in (int, Decimal))
    amount = Decimal(value)
    _check(amount.is_finite() and abs(amount) < 10**12 and amount == amount.quantize(Decimal("0.000001")))
    return amount


def _aggregate(cfg, s3, files, now, market, campaign, sales_field):
    seen, totals, closed = {}, {}, set()
    boundary = now.replace(minute=0, second=0, microsecond=0)
    bucket = dict(Bucket=cfg.bucket, ExpectedBucketOwner=cfg.owner)
    for key, attrs in files.items():
        dataset = key.split("/")[0]
        topic = f"arn:aws:sns:{REGION}:{PUBLISHERS[dataset]}:"
        for message in _notifications(s3, bucket, key, *attrs):
            _check(message["Type"] == "Notification" and message["MessageId"]
                   and message["TopicArn"].startswith(topic) and len(message["TopicArn"]) > len(topic))
            delivered = _timestamp(message["Timestamp"])
            _check(delivered <= now)
            data = json.loads(message["Message"], parse_float=Decimal, object_pairs_hook=_unique)
            rows = data if isinstance(data, list) else [data]
            _check(rows)
            for row in rows:
                _check(row["dataset_id"] == dataset and row["advertiser_id"] == cfg.advertiser_id
                       and row["marketplace_id"] == market and row["currency"] == "EUR")
                _check(type(row["campaign_id"]) in (str, int) and re.fullmatch(r"[1-9][0-9]*", str(row["campaign_id"])))
                if str(row["campaign_id"]) != campaign:
                    continue
                start = _timestamp(row["time_window_start"])
                _check(start <= delivered and not (start.minute or start.second or start.microsecond))
                if not boundary - (WEEK + 2) * HOUR <= start < boundary:
                    continue
                token = row["idempotency_id"]
                _check(isinstance(token, str) and 0 < len(token) <= 256)
                identity = dataset, token
                if identity in seen:
                    _check(seen[identity] == row)
                    continue
                seen[identity] = row
                # v1 delivers deltas, including negative corrections.
                values = totals.setdefault(start, [0, Decimal(0), Decimal(0)])
                if dataset == "sp-traffic":
                    _check(type(row["clicks"]) is int)
                    values[0] += row["clicks"]
                    values[1] += _amount(row["cost"])
                else:
                    values[2] += _amount(row[sales_field])
                if delivered >= start + HOUR:
                    closed.add((start, dataset))
    for lag in (0, 1, 2):
        starts = [boundary - (lag + n) * HOUR for n in range(WEEK, 0, -1)]
        if all((t, dataset) in closed for t in starts for dataset in PUBLISHERS):
            return [Hour(start=t, source="ads", complete=True, clicks=totals[t][0],
                         spend=totals[t][1], sales=totals[t][2]) for t in starts]
    raise HourlyError("Mancano 168 ore consecutive di traffico e conversioni Ads per la campagna.")


def fetch_hours(config: HourlyConfig, profile_id: str, account_id: str, campaign_id: str,
                marketplace_id: str, timezone: str, account_type: str, now: datetime) -> StreamExport:
    """Return only the most recent complete week within the Ads freshness limit."""
    try:
        _check(now.utcoffset() is not None and config.profile_id == profile_id and account_id)
        now = now.astimezone(UTC)
        _check(now < SUNSET)
        boundary = now.replace(minute=0, second=0, microsecond=0)
        sales = f"attributed_sales_{attribution_days(account_type)}d"
        bucket = dict(Bucket=config.bucket, ExpectedBucketOwner=config.owner)
        with closing(_client("s3")) as s3, closing(_client("firehose")) as firehose:
            _check_source(config, s3, firehose, boundary - (WEEK + 2) * HOUR)
            files = _inventory(s3, bucket, boundary)
            rows = _aggregate(config, s3, files, now, marketplace_id, campaign_id, sales)
            _check(_inventory(s3, bucket, boundary) == files)
        hourly(rows, timezone, now, "ads")
        return StreamExport(source="amazon-marketing-stream", account_id=account_id, profile_id=profile_id,
                            campaign_id=campaign_id, marketplace_id=marketplace_id,
                            currency="EUR", timezone=timezone, rows=rows)
    except HourlyError:
        raise
    except Exception:
        raise HourlyError("Impossibile verificare le consegne orarie Amazon Marketing Stream.") from None
