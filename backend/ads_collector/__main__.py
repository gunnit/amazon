"""Run one scheduled collection. No payload input or signing command."""
import asyncio
import os
from pathlib import Path
import sys


def main():
    if os.environ.get("INTHEZON_ADS_COLLECTOR_ENABLED") != "true":
        print("Ads collector disabled.")
        return 0
    try:
        from .worker import run
        from .reports import Pending
        try:
            asyncio.run(run(Path(os.environ["INTHEZON_ADS_COLLECTOR_CONFIG"])))
        except Pending:
            print("Waiting for Amazon Ads reports. Retry on the next scheduled run.")
            return 75
    except Exception:
        # Never log secrets, signed URLs, SQLAlchemy settings, input or provider errors.
        print("Ads collection blocked. Verify settings, credentials, source coverage and freshness.", file=sys.stderr)
        return 1
    print("Signed Ads evidence accepted.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
