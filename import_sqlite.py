"""Copy listings from an earlier SQLite database to PostgreSQL."""
import argparse
import json
from pathlib import Path
import sqlite3
from contextlib import closing

from catalog import SAMPLES, validate_listing
from storage import CatalogStore, database_conninfo


def read_sqlite(path):
    with closing(sqlite3.connect(path.resolve(strict=True).as_uri() + "?mode=ro", uri=True)) as source:
        return [
            {**validate_listing(json.loads(data)), "id": f"listing-{key}"}
            for key, data in source.execute("SELECT id, data FROM listings ORDER BY id")
        ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    args = parser.parse_args()
    items = read_sqlite(args.source)
    store = CatalogStore(database_conninfo())
    store.initialize(SAMPLES)
    inserted = store.import_listings(items)
    print(f"新規 {inserted} 件、取り込み済み {len(items) - inserted} 件")


if __name__ == "__main__":
    main()
