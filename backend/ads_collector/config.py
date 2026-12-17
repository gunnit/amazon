"""Inputs describe trusted connections, never observations."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
from typing import Literal

from pydantic import ConfigDict, Field, SecretStr, model_validator

from app.config import settings
from app.services.ads_automation.live_authority import Grant, Input, require
from .hourly import HourlyConfig
from .mapping import SellerSettings


def check_environment():
    require(os.environ.get("INTHEZON_ADS_COLLECTOR_ENABLED") == "true"
            and settings.is_production and not settings.APP_DEBUG
            and not settings.ADS_AUTOMATION_REVIEW and not settings.ADS_EXECUTION_ENABLED
            and not settings.DEV_FIXTURE_AMAZON_DIR and not settings.AMAZON_ADS_API_BASE_URL
            and not os.getenv("VITE_ADS_AUTOMATION_REVIEW"))


def unique(pairs):
    values = dict(pairs)
    require(len(values) == len(pairs))
    return values


def protected(path: Path, *, directory=False):
    require(path.is_absolute() and not path.is_symlink() and
            (path.is_dir() if directory else path.is_file()))
    stat = path.stat()
    if os.name == "posix":
        require(stat.st_uid in {0, os.geteuid()} and stat.st_mode & 0o077 == 0)
    if not directory:
        require(0 < stat.st_size <= 1024 * 128)
    return path


def read_private(path: Path):
    return json.loads(protected(path).read_bytes(), object_pairs_hook=unique)


class Config(Input):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
    grant: Grant
    country: Literal["IT", "FR", "DE", "ES", "NL", "BE"]
    account_type: Literal["seller", "vendor"]
    advertiser_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,100}$")
    ads_client_secret: SecretStr
    ads_refresh_token: SecretStr
    seller: SellerSettings | None = None
    hourly: HourlyConfig | None = None
    signing_key_file: Path
    state_dir: Path
    api_origin: str = Field(pattern=r"^https://[a-z0-9][a-z0-9.-]*\.[a-z]{2,}$")

    @model_validator(mode="after")
    def check_scope(self):
        require(bool(self.ads_client_secret.get_secret_value().strip())
                and bool(self.ads_refresh_token.get_secret_value().strip()))
        require((self.account_type == "seller") == (self.seller is not None))
        if self.seller:
            require(self.seller.seller_id == self.advertiser_id
                    and self.seller.marketplace_id == self.grant.marketplace_id)
        if self.hourly:
            require(self.hourly.profile_id == self.grant.profile_id
                    and self.hourly.advertiser_id == self.advertiser_id)
        require(not (set(self.grant.actions) - {"bid"}) or self.hourly is not None)
        return self


@contextmanager
def locked_state(path: Path):
    # A process interrupted during a poll must not leave a permanent lock.
    # The OS releases the file lock on close or exit.
    with (protected(path, directory=True) / "collector.lock").open("a+b") as lock:
        if os.name == "posix":
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        yield
