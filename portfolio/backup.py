"""CLI: python -m portfolio.backup [DEST_DIR] [--keep N]

Uses SQLite's online backup API, so it is safe while the app is running.
"""
import argparse
import sqlite3
from datetime import datetime
from pathlib import Path

from . import db


def backup(dest_dir: Path, keep: int) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / f"portfolio-{datetime.now():%Y%m%d-%H%M%S}.db"
    src = db.connect()
    with sqlite3.connect(target) as dst:
        src.backup(dst)
    src.close()
    old = sorted(dest_dir.glob("portfolio-*.db"))[:-keep] if keep > 0 else []
    for f in old:
        f.unlink()
    return target


def main():
    p = argparse.ArgumentParser()
    p.add_argument("dest", nargs="?", default=str(db.DEFAULT_DB.parent / "backups"))
    p.add_argument("--keep", type=int, default=30)
    a = p.parse_args()
    print(backup(Path(a.dest), a.keep))


if __name__ == "__main__":
    main()
