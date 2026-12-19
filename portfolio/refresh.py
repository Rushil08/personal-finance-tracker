"""CLI: python -m portfolio.refresh  (for cron)."""
import json
import sys

from . import db, prices


def main() -> int:
    conn = db.connect()
    report = prices.refresh_all(conn)
    print(json.dumps(report, indent=2))
    return 1 if report["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
