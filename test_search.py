import os
import unittest
from urllib.parse import quote
from uuid import uuid4

from fastapi.testclient import TestClient
import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from server import create_app


class SearchTest(unittest.TestCase):
    def setUp(self):
        url = os.environ.get("TEST_DATABASE_URL")
        if not url:
            self.skipTest("Set TEST_DATABASE_URL to a local test PostgreSQL database.")
        schema = "wan_test_" + uuid4().hex
        db = self.enterContext(psycopg.connect(url, autocommit=True))
        db.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        self.addCleanup(db.execute, sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
        self.client = self.enterContext(TestClient(create_app(make_conninfo(url, options=f"-c search_path={schema}"))))

    def json(self, path, body=None):
        url = f"/api/{path}"
        response = self.client.get(url) if body is None else self.client.post(url, json=body)
        response.raise_for_status()
        return response.json()

    def test_search_filters_preferences_and_budget_boundary(self):
        query = "エレキベース"
        bands = self.json(f"suggestions?query={quote(query)}")["bands"]
        self.assertIn(15000, [band["upper"] for band in bands])
        all_listings = self.json("search", {"query": query, "budget": 30000})["items"]
        for band in bands:
            example = band["example"]
            in_band = [item for item in all_listings if band["lower"] <= item["price"] <= band["upper"]]
            expected = min(in_band, key=lambda item: abs(2 * item["price"] - band["lower"] - band["upper"]))
            self.assertEqual(example["id"], expected["id"])
            self.assertEqual(example["name"], expected["name"])
            self.assertEqual(example["price"], expected["price"])
            self.assertEqual(example["condition"], expected["attributes"]["condition"])
        conditions = {
            "operation": {"mode": "required", "value": "動作確認済み"},
            "color": {"mode": "preferred", "value": "黒"},
        }
        payload = {"query": query, "budget": 15000, "conditions": conditions}
        items = self.json("search", payload)["items"]
        self.assertEqual({item["price"] for item in items}, {12000, 14000, 15000})
        self.assertTrue(all(item["attributes"]["operation"] == "動作確認済み" for item in items))
        self.assertEqual(items[0]["attributes"]["color"], "黒")
        self.assertTrue(all(item["differences"][0]["desired"] == "黒" for item in items[1:]))
        self.assertEqual(self.json("search", {**payload, "budget": 1000})["items"], [])

        conditions["color"]["mode"] = "required"
        strict = self.json("search", payload)["items"]
        self.assertEqual([item["price"] for item in strict], [14000])

    def test_multiple_required_and_preferred_values(self):
        payload = {
            "query": "エレキベース", "budget": 28000,
            "conditions": {
                "required": {"color": ["黒", "白"], "operation": ["動作確認済み"]},
                "preferred": {"color": ["白", "赤"]},
            },
        }
        items = self.json("search", payload)["items"]
        self.assertEqual({item["price"] for item in items}, {14000, 18500, 26000, 28000})
        self.assertTrue(all(item["attributes"]["operation"] == "動作確認済み" for item in items))
        self.assertEqual(items[0]["attributes"]["color"], "白")
        self.assertEqual(items[0]["preferredMatches"], ["色：白"])
        self.assertEqual(items[1]["differences"][0]["desired"], "白 または 赤")
        limited = self.json("search", {**payload, "budget": 20000})["items"]
        self.assertEqual({item["price"] for item in limited}, {14000, 18500})

    def test_product_text_changes_ranking(self):
        query = {
            "query": "エレキベース", "budget": 15000,
            "conditions": {"operation": {"mode": "required", "value": "動作確認済み"}},
        }
        category_only = self.json("search", query)["items"]
        intent = self.json("search", {**query, "query": "練習用 エレキベース"})["items"]
        self.assertNotEqual(category_only[0]["id"], intent[0]["id"])
        self.assertIn("練習用", intent[0]["description"])

    def test_listing_is_searchable_and_has_separate_price_stats(self):
        item = self.json("listings", {
            "category": "bass", "name": "検証用エレキベース", "description": "自宅練習用",
            "price": 12501, "attributes": {"brand": "Squier", "condition": "中古・傷あり",
                                           "operation": "動作確認済み", "color": "黒", "strings": "4弦"},
        })
        self.assertEqual(item["origin"], "listing")
        bands = self.json(f"suggestions?query={quote('エレキベース')}")["bands"]
        band = next(band for band in bands if band["upper"] == 15000)
        self.assertEqual({source["origin"]: source["count"] for source in band["sources"]},
                         {"sample": 3, "listing": 1})
        self.assertEqual(band["example"]["id"], item["id"])
        self.assertEqual(band["example"]["origin"], "listing")
        results = self.json("search", {"query": "エレキベース", "budget": 12501})["items"]
        self.assertIn(item["id"], [result["id"] for result in results])

    def test_other_category_has_its_own_fields(self):
        response = self.json(f"suggestions?query={quote('キーボード')}")
        keys = {field["key"] for field in response["fields"]}
        self.assertIn("layout", keys)
        self.assertNotIn("strings", keys)


if __name__ == "__main__":
    unittest.main()
