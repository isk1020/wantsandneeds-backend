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

    def listings(self, category):
        with self.connect() as db:
            return db.execute("""
                SELECT id, category, name, description, price, origin, attributes
                FROM catalog_items WHERE category = %s ORDER BY id
                """, (category,)).fetchall()

    def create_listing(self, item):
        item = {**item, "id": f"listing-{uuid4().hex}"}
        with self.connect() as db:
            db.execute(INSERT, row_params(item))
        return item

    def import_listings(self, items):
        inserted = 0
        with self.connect() as db:
            for item in items:
                result = db.execute(INSERT + " ON CONFLICT (id) DO NOTHING RETURNING id", row_params(item))
                if result.fetchone():
                    inserted += 1
                    continue
                existing = db.execute("SELECT * FROM catalog_items WHERE id = %s", (item["id"],)).fetchone()
                if existing != item:
                    raise ValueError(f"既存の出品IDと内容が一致しません。取り込みを中止しました: {item['id']}")
        return inserted
