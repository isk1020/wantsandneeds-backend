"""Apply or withdraw the audited submission inventory using existing DB access."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

# The approved release bundle is pinned by its stock checksum and contains no credentials.
ROOT = Path(__file__).resolve().parent
MANIFEST = ROOT / "inventory-3925.json"
CHECKSUM = (ROOT / "inventory-3925.sha256").read_text().split()[0]
BATCH = "wan-submission-3925"
LOCK = 7003925


def inventory():
    data = MANIFEST.read_bytes()
    if sha256(data).hexdigest() != CHECKSUM:
        raise ValueError("Inventory checksum mismatch")
    rows = json.loads(data)
    keys = [row["key"] for row in rows]
    if len(keys) != 1274 or len(set(keys)) != 1274 or any(
        not re.fullmatch(r"[a-z0-9-]{1,75}", key) for key in keys
    ):
        raise ValueError("Invalid inventory identifiers")
    return rows


def change_inventory(store, seller_id, *, withdraw=False, commit=False):
    from psycopg.types.json import Json
    rows = inventory()
    ids = ["demo-" + row["key"] + "-0" for row in rows]
    counts = dict(inserted=0, present=0, removed=0, sold_retained=0, missing=0)
    with store.connect() as db:
        db.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
        account = db.execute("SELECT id FROM accounts WHERE id = %s FOR KEY SHARE", (seller_id,)).fetchone()
        if not account:
            raise ValueError("Use an existing dedicated inventory seller. No account was created.")
        foreign = db.execute("""
            SELECT 1 FROM catalog_items
            WHERE seller_id = %s AND NOT (id = ANY(%s) AND attributes->>'seed_batch' IS NOT DISTINCT FROM %s)
            LIMIT 1
        """, (seller_id, ids, BATCH)).fetchone()
        if foreign:
            raise ValueError("This account already owns unrelated stock. Use the dedicated inventory seller.")
        existing = {row["id"]: row for row in db.execute("""
            SELECT id, seller_id, category, name, description, price, origin, attributes, status,
                   photo_jpeg IS NOT NULL AS has_photo, checks
            FROM catalog_items WHERE id = ANY(%s) ORDER BY id FOR UPDATE
        """, (ids,))}
        for item, item_id in zip(rows, ids, strict=True):
            attributes = {**item["attributes"], "seed_batch": BATCH}
            checks = item.get("checks", [])
            expected = {key: item[key] for key in ("category", "name", "description", "price")}
            expected.update(id=item_id, seller_id=seller_id, origin="listing",
                            attributes=attributes, has_photo=False, checks=checks)
            if current := existing.get(item_id):
                if any(current[k] != value for k, value in expected.items()):
                    raise ValueError(f"Collision or drift for {item_id}. Transaction stopped.")
                if withdraw and current["status"] == "available":
                    removed = db.execute("""
                        DELETE FROM catalog_items AS item
                        WHERE id = %s AND seller_id = %s AND status = 'available'
                          AND attributes->>'seed_batch' = %s
                          AND NOT EXISTS (SELECT 1 FROM orders WHERE item_id = item.id)
                    """, (item_id, seller_id, BATCH)).rowcount
                    if removed != 1:
                        raise ValueError(f"Unexpected order or status for {item_id}. Transaction stopped.")
                    counts["removed"] += 1
                elif withdraw:
                    counts["sold_retained"] += 1
                else:
                    counts["present"] += 1
            elif withdraw:
                counts["missing"] += 1
            else:
                db.execute("""
                    INSERT INTO catalog_items (id, category, name, description, price, origin,
                                               attributes, seller_id, checks)
                    VALUES (%s, %s, %s, %s, %s, 'listing', %s, %s, %s)
                """, (item_id, item["category"], item["name"], item["description"],
                      item["price"], Json(attributes), seller_id, Json(checks)))
                counts["inserted"] += 1
        if not commit:
            db.rollback()
    return counts


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--backend-dir", required=True, type=Path)
    args.add_argument("--seller-id", required=True, help="Existing account ID for dedicated demo inventory")
    args.add_argument("--commit", action="store_true", help="Write the transaction. Default is rollback-only.")
    args.add_argument("--withdraw", action="store_true", help="Withdraw unsold rows of this exact release")
    config = args.parse_args()
    sys.path.insert(0, str(config.backend_dir.resolve()))
    from storage import CatalogStore, database_conninfo
    results = change_inventory(CatalogStore(database_conninfo()), config.seller_id,
                               withdraw=config.withdraw, commit=config.commit)
    print("committed" if config.commit else "dry run", json.dumps(results, sort_keys=True))


if __name__ == "__main__":
    main()
