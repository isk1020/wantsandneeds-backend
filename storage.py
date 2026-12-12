import os
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from psycopg.types.json import Json

SCHEMA = Path(__file__).with_name("schema.sql")
INSERT = """
INSERT INTO catalog_items (id, category, name, description, price, origin, attributes)
VALUES (%(id)s, %(category)s, %(name)s, %(description)s, %(price)s, %(origin)s, %(attributes)s)
"""


class PurchaseError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def database_conninfo():
    if url := os.environ.get("DATABASE_URL"):
        return make_conninfo(url, connect_timeout=5)
    required = ("DB_HOST", "DB_NAME", "DB_USER", "DB_PASSWORD")
    if missing := [key for key in required if not os.environ.get(key)]:
        raise RuntimeError("Set DATABASE_URL or the missing settings: " + ", ".join(missing))
    return make_conninfo(
        host=os.environ["DB_HOST"], port=os.environ.get("DB_PORT", "5432"),
        dbname=os.environ["DB_NAME"], user=os.environ["DB_USER"], password=os.environ["DB_PASSWORD"],
        connect_timeout=5,
    )


def row_params(item):
    return {**item, "attributes": Json(item["attributes"])}


class CatalogStore:
    def __init__(self, conninfo):
        self.conninfo = conninfo

    def connect(self):
        return psycopg.connect(self.conninfo, row_factory=dict_row)

    def initialize(self, samples):
        with self.connect() as db:
            # Serialize schema/seed initialization when more than one API instance starts.
            db.execute("SELECT pg_advisory_xact_lock(237419806)")
            db.execute(SCHEMA.read_text(encoding="utf-8"))
            with db.cursor() as cursor:
                cursor.executemany(INSERT + " ON CONFLICT (id) DO NOTHING", [
                    row_params({**item, "id": f"sample-{index}"})
                    for index, item in enumerate(samples, 1)
                ])

    def check(self):
        with self.connect() as db:
            db.execute("SELECT 1").fetchone()

    def listings(self, category=None):
        with self.connect() as db:
            return db.execute("""
                SELECT id, category, name, description, price, origin, attributes, seller_id, status,
                       photo_jpeg IS NOT NULL AS has_photo, checks
                FROM catalog_items WHERE (%s::text IS NULL OR category = %s)
                    AND attributes->>'demo_archived' IS DISTINCT FROM 'true'
                ORDER BY id
                """, (category, category)).fetchall()

    def available_demo_comparables(self):
        with self.connect() as db:
            return db.execute("""
                SELECT id, category, name, description, price, origin, attributes, seller_id, status, checks
                FROM catalog_items WHERE status = 'available' AND origin = 'listing'
                    AND id LIKE 'demo-%' AND attributes->>'demo_archived' IS DISTINCT FROM 'true'
                """).fetchall()

    def listing_category(self, item_id):
        with self.connect() as db:
            row = db.execute("SELECT category FROM catalog_items WHERE id = %s AND status = 'available'",
                             (item_id,)).fetchone()
        return row["category"] if row else None

    def listing_photo(self, item_id):
        with self.connect() as db:
            row = db.execute(
                "SELECT photo_jpeg FROM catalog_items WHERE id = %s", (item_id,),
            ).fetchone()
        return row["photo_jpeg"] if row else None

    def create_listing(self, item, seller_id, photo=None, checks=()):
        item = {**item, "id": f"listing-{uuid4().hex}", "seller_id": seller_id, "status": "available",
                "has_photo": photo is not None, "checks": list(checks)}
        with self.connect() as db:
            db.execute(
                """INSERT INTO catalog_items (id, category, name, description, price, origin, attributes,
                                              seller_id, photo_jpeg, checks)
                   VALUES (%(id)s, %(category)s, %(name)s, %(description)s, %(price)s, %(origin)s, %(attributes)s,
                           %(seller_id)s, %(photo)s, %(checks)s)""",
                {**row_params(item), "photo": photo, "checks": Json(item["checks"])},
            )
        return item

    def purchase(self, item_id, buyer_id):
        with self.connect() as db:
            item = db.execute(
                "SELECT seller_id, status, price FROM catalog_items WHERE id = %s FOR UPDATE", (item_id,),
            ).fetchone()
            if item is None or item["seller_id"] is None:
                raise PurchaseError(404, "購入可能な出品が見つかりません。")
            if item["seller_id"] == buyer_id:
                raise PurchaseError(403, "自分の商品は購入できません。")
            if item["status"] != "available":
                raise PurchaseError(409, "この商品は売却済みです。")
            order_id = uuid4().hex
            db.execute("INSERT INTO orders (id, item_id, buyer_id, price) VALUES (%s, %s, %s, %s)",
                       (order_id, item_id, buyer_id, item["price"]))
            db.execute("UPDATE catalog_items SET status = 'sold' WHERE id = %s", (item_id,))
            return {"id": order_id, "item_id": item_id, "price": item["price"], "status": "sold"}

    def import_listings(self, items):
        inserted = 0
        with self.connect() as db:
            for item in items:
                result = db.execute(INSERT + " ON CONFLICT (id) DO NOTHING RETURNING id", row_params(item))
                if result.fetchone():
                    inserted += 1
                    continue
                existing = db.execute(
                    "SELECT id, category, name, description, price, origin, attributes FROM catalog_items WHERE id = %s",
                    (item["id"],),
                ).fetchone()
                if existing != item:
                    raise ValueError(f"既存の出品IDと内容が一致しません。取り込みを中止しました: {item['id']}")
        return inserted
