from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
import os
import unittest
from unittest.mock import patch
from urllib.parse import quote
from uuid import uuid4

from fastapi.testclient import TestClient
from PIL import Image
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

    def json(self, path, body=None, headers=None):
        url = f"/api/{path}"
        response = self.client.get(url, headers=headers) if body is None else self.client.post(url, json=body, headers=headers)
        response.raise_for_status()
        return response.json()

    def account(self, name):
        credentials = {"email": f"{name}@example.test", "password": "local-test-password-123"}
        self.json("auth/register", credentials)
        session = self.json("auth/login", credentials)
        return {"Authorization": f"Bearer {session['token']}"}

    def listing(self):
        return {
            "category": "bass", "name": "検証用エレキベース", "description": "自宅練習用",
            "price": 12501, "attributes": {"brand": "Squier", "condition": "中古・傷あり",
                                          "operation": "動作確認済み", "color": "黒", "strings": "4弦"},
        }

    def test_authenticated_purchase_and_concurrent_buyers(self):
        data = self.listing()
        self.assertEqual(self.client.post("/api/listings", json=data).status_code, 401)
        seller = self.account("seller")
        buyers = [self.account("buyer-a"), self.account("buyer-b")]
        item = self.json("listings", data, seller)
        path = f"/api/listings/{item['id']}/purchase"
        self.assertEqual(self.client.post(path).status_code, 401)
        self.assertEqual(self.client.post(path, headers=seller).status_code, 403)
        def buy(headers):
            return self.client.post(path, headers=headers)
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(buy, buyers))
        self.assertEqual(sorted(response.status_code for response in responses), [201, 409])
        receipt = next(response.json() for response in responses if response.status_code == 201)
        self.assertEqual(receipt["price"], data["price"])
        results = self.json("search", {"query": "エレキベース", "budget": 15000})["items"]
        self.assertEqual(next(row["status"] for row in results if row["id"] == item["id"]), "sold")

    def test_logout_revokes_session(self):
        token = self.account("logout")
        self.assertEqual(self.client.post("/api/auth/logout", headers=token).status_code, 204)
        self.assertEqual(self.client.post("/api/listings", json=self.listing(), headers=token).status_code, 401)

    def test_unsupervised_similar_products(self):
        response = self.json("listings/sample-1/similar")
        self.assertTrue(response["items"])
        self.assertNotIn("sample-1", [item["id"] for item in response["items"]])
        all_basses = self.json("search", {"query": "エレキベース", "budget": 30000})["items"]
        self.assertTrue({item["id"] for item in response["items"]} <= {item["id"] for item in all_basses})
        self.assertEqual(response, self.json("listings/sample-1/similar"))

    def test_gemini_requires_login_and_handles_missing_configuration(self):
        path = "/api/listings/draft"
        self.assertEqual(self.client.post(path, json=self.listing()).status_code, 401)
        token = self.account("draft-seller")
        with patch.dict(os.environ, {"GEMINI_API_KEY": "", "GEMINI_MODEL": ""}):
            self.assertEqual(self.client.post(path, json=self.listing(), headers=token).status_code, 503)
        reply = {"candidates": [{"content": {"parts": [{"thought": True, "text": "internal"},
                                                       {"text": "傷ありのエレキベースです。"}]}}]}
        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake-test-key", "GEMINI_MODEL": "gemini-test"}), patch(
            "gemini.urlopen", return_value=BytesIO(json.dumps(reply).encode()),
        ) as transport:
            self.assertEqual(self.json("listings/draft", self.listing(), token),
                             {"description": "傷ありのエレキベースです。"})
            request = transport.call_args.args[0]
            self.assertIn("/v1beta/models/gemini-test:generateContent", request.full_url)
            self.assertEqual(request.get_header("X-goog-api-key"), "fake-test-key")
            self.assertNotIn("example.test", request.data.decode())

    def test_listing_photo_and_name_only_questions(self):
        listing = self.listing()
        questions = "/api/listings/questions"
        self.assertEqual(self.client.post(questions, json={"name": listing["name"]}).status_code, 401)
        token = self.account("photo-seller")
        image = BytesIO()
        Image.new("RGB", (1400, 100), "red").save(image, "JPEG", exif=b"Exif\x00\x00synthetic")
        payload = {**listing, "photo": b64encode(image.getvalue()).decode(),
                   "checks": {"ノブの効き": "確認できた"}}
        self.assertEqual(self.client.post("/api/listings", json=payload).status_code, 401)
        reply = {"candidates": [{"content": {"parts": [{"text": '["ノブの効き","ケースの付属"]'}]}}]}
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test", "GEMINI_MODEL": "gemini-test"}), patch(
            "gemini.urlopen", return_value=BytesIO(json.dumps(reply).encode()),
        ) as transport:
            result = self.json("listings/questions", payload, token)
            self.assertEqual(result, {"questions": ["ノブの効き", "ケースの付属"]})
            sent = json.loads(transport.call_args.args[0].data)
            self.assertEqual(json.loads(sent["contents"][0]["parts"][0]["text"]), {"商品名": listing["name"]})
        for malformed, expected in [
            ("!", 400),
            (b64encode(b"<svg/>").decode(), 400),
            (b64encode(image.getvalue()[:40]).decode(), 400),
            (b64encode(b"x" * (2 * 1024 * 1024 + 1)).decode(), 413),
        ]:
            with self.subTest(expected=expected, length=len(malformed)):
                self.assertEqual(self.client.post("/api/listings", headers=token,
                                                  json={**payload, "photo": malformed}).status_code, expected)
        item = self.json("listings", payload, token)
        image_response = self.client.get(f"/api/listings/{item['id']}/photo")
        self.assertEqual(image_response.headers["content-type"], "image/jpeg")
        self.assertEqual(image_response.headers["x-content-type-options"], "nosniff")
        with Image.open(BytesIO(image_response.content)) as saved:
            self.assertEqual(saved.size, (1200, 86))
            self.assertFalse(saved.getexif())
        results = self.json("search", {"query": "エレキベース", "budget": 15000})["items"]
        self.assertEqual(sum(row["id"].startswith("listing-") for row in results), 1)
        row = next(row for row in results if row["id"] == item["id"])
        self.assertTrue(row["has_photo"])
        self.assertNotIn("photo_jpeg", row)
        self.assertEqual(row["checks"], [{"label": "ノブの効き", "answer": "確認できた"}])

    def test_wide_categories_search_with_missing_attributes_and_purchase(self):
        seller = self.account("wide-seller")
        buyer = self.account("wide-buyer")
        condition = "中古・傷あり"
        legacy_draft = self.json("suggestions?query=" + quote("スマホ用ヘッドホン"))
        self.assertEqual(legacy_draft["categoryKey"], "headphones")

        def add(category, name, price=1800, **attributes):
            return self.json("listings", {"category": category, "name": name, "price": price,
                                          "attributes": {"condition": condition, **attributes}}, seller)

        for category, name in [("books", "古い図鑑"), ("electronics", "乾電池チェッカー"),
                               ("home", "手作りトレイ")]:
            self.assertEqual(add(category, name)["category"], category)
        no_category = add("other", "テスト用モーグ石", color="黒")
        add("home", "テスト用モーグ石置物", 5000)
        draft = self.json("suggestions?query=" + quote("モーグ石"))
        self.assertIsNone(draft["categoryKey"])
        self.assertEqual(draft["bands"], [])
        payload = {"query": "モーグ石", "budget": 2000, "category": None,
                   "conditions": {"required": {"condition": [condition]}}}
        self.assertEqual([item["id"] for item in self.json("search", payload)["items"]], [no_category["id"]])
        self.assertEqual(self.json("search", {**payload, "category": "books"})["items"], [])
        self.assertEqual(self.json(f"listings/{no_category['id']}/purchase", {}, buyer)["status"], "sold")

        black = add("clothing", "デニム", size="M", color="黒")
        white = add("clothing", "古着 デニム", size="L")
        add("clothing", "デニム", color="黒")
        add("clothing", "デニム", 6000, size="M", color="黒")
        matches = self.json("search", {"query": "デニム", "category": "clothing", "budget": 5000,
                                      "conditions": {"required": {"size": ["M", "L"]},
                                                     "preferred": {"color": ["黒"]}}})["items"]
        self.assertEqual([item["id"] for item in matches], [black["id"], white["id"]])
        self.assertEqual(matches[1]["differences"][0]["actual"], "未記載")

    def test_gemini_category_suggestion_is_optional_and_name_only(self):
        seller = self.account("suggestion-seller")
        for response_category, expected in [("books", "books"), ("invented", None)]:
            reply = {"candidates": [{"content": {"parts": [{"text": json.dumps(
                {"category": response_category, "questions": ["書き込み", "帯の付属"]},
            )}]}}]}
            with patch.dict(os.environ, {"GEMINI_API_KEY": "test", "GEMINI_MODEL": "gemini-test"}), patch(
                "gemini.urlopen", return_value=BytesIO(json.dumps(reply).encode()),
            ) as transport:
                data = self.json("listings/questions", {"name": "星の図鑑", "includeCategory": True,
                                                       "photo": "ignored", "price": 900}, seller)
                self.assertEqual(data, {"category": expected, "questions": ["書き込み", "帯の付属"]})
                sent = json.loads(transport.call_args.args[0].data)
                self.assertEqual(json.loads(sent["contents"][0]["parts"][0]["text"]), {"商品名": "星の図鑑"})

    def test_comparison_answers_use_stable_values_and_preserve_old_search_attributes(self):
        seller = self.account("comparison-seller")
        bass = self.listing()
        bass["comparison"] = {
            "overall_condition": "used_clean",
            "model_number": {"value": "specified", "text": " ＭＤＲ－ ７５０６ "},
            "operation": "untested",
            "accessories": "none",
        }
        bass["checks"] = {"補足": "試奏していません"}
        item = self.json("listings", bass, seller)
        rows = {row["id"]: row for row in item["checks"] if "id" in row}
        self.assertEqual(rows["model_number"]["normalized_value"], "MDR-7506")
        self.assertEqual(rows["accessories"]["value"], "none")
        self.assertEqual(item["checks"][-1], {"label": "補足", "answer": "試奏していません"})
        self.assertEqual(item["attributes"]["condition"], "中古・目立つ傷なし")
        self.assertEqual(item["attributes"]["operation"], "動作未確認")
        results = self.json("search", {"query": "エレキベース", "budget": bass["price"],
                                      "conditions": {"required": {"operation": ["動作確認済み"]}}})
        self.assertNotIn(item["id"], {row["id"] for row in results["items"]})

        book = {"category": "books", "name": "比較用の本", "price": 600, "attributes": {},
                "comparison": {"accessories": "unknown", "model_number": "none"}}
        item = self.json("listings", book, seller)
        self.assertEqual({row["id"]: row["value"] for row in item["checks"]},
                         {"overall_condition": "unanswered", "model_number": "none",
                          "operation": "unanswered", "accessories": "unknown"})
        self.assertEqual(item["attributes"]["condition"], "未回答")
        for invalid in [{"cost": "low"}, {"accessories": "maybe"}, {"model_number": "specified"}]:
            response = self.client.post("/api/listings", json={**book, "comparison": invalid}, headers=seller)
            self.assertEqual(response.status_code, 400)

    def test_ai_suggests_known_comparison_ids_without_answers(self):
        seller = self.account("comparison-ai")
        reply = {"candidates": [{"content": {"parts": [{"text": json.dumps({
            "category": "electronics", "questions": [],
            "comparisonIds": ["model_number", "operation", "operation", "price"],
        })}]}}]}
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test", "GEMINI_MODEL": "gemini-test"}), patch(
            "gemini.urlopen", return_value=BytesIO(json.dumps(reply).encode()),
        ) as transport:
            response = self.json("listings/questions", {"name": "ラジオ", "includeCategory": True,
                                 "includeComparison": True, "photo": "ignored"}, seller)
            self.assertEqual(response, {"category": "electronics", "questions": [],
                                        "comparisonIds": ["model_number", "operation"]})
            sent = json.loads(transport.call_args.args[0].data)
            self.assertEqual(json.loads(sent["contents"][0]["parts"][0]["text"]), {"商品名": "ラジオ"})

    def test_observed_question_aliases_share_saved_ids_without_merging_distinct_book_parts(self):
        seller = self.account("alias-seller")
        payload = {"category": "books", "name": "比較用の本", "price": 600,
                   "attributes": {}, "comparison": {}}
        old = self.json("listings", {**payload, "checks": {"版・刷数": "第2刷"}}, seller)
        new = self.json("listings", {**payload, "checks": {"版数・刷数": "第2刷",
                                                 "カバーや帯の有無": "カバーのみ",
                                                 "帯の有無": "なし"}}, seller)
        self.assertEqual(old["checks"][-1], new["checks"][-3])
        self.assertEqual(new["checks"][-3]["id"], "book_edition_printing")
        self.assertNotIn("id", new["checks"][-2])
        self.assertNotIn("id", new["checks"][-1])
        self.assertNotEqual(new["checks"][-2]["label"], new["checks"][-1]["label"])
        self.assertEqual(self.client.post("/api/listings", json={**payload, "checks": {"版・刷数": "第2刷",
                                                                                   "版数・刷数": "第3刷"}},
                                          headers=seller).status_code, 400)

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
        item = self.json("listings", self.listing(), self.account("catalog-seller"))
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
