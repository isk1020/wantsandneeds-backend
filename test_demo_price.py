import unittest

from demo_price import demo_price_band


def listing(id, name, price, *, seller="seed", condition="中古・目立つ傷なし", **attrs):
    return {"id": "demo-" + id, "name": name, "description": "", "price": price,
            "seller_id": seller, "category": "electronics", "origin": "listing", "status": "available",
            "attributes": {"condition": condition, **attrs}, "checks": []}


def band(rows, query="ワイヤレスマウス", **kwargs):
    defaults = {"category": "electronics", "condition": "used_clean", "operation": "", "brand": "", "model": ""}
    return demo_price_band(query, items=rows, **(defaults | kwargs))


class PriceBandTests(unittest.TestCase):
    def test_filters_independent_peers_and_excludes_own_listing(self):
        rows = [
            listing("1", "無線マウス 小型", 1500),
            listing("2", "Bluetooth マウス 大型", 2000),
            listing("3", "Wireless Mouse エルゴ", 2500),
            listing("4", "Bluetooth マウス 大型", 2000),
            listing("5", "ワイヤレスマウス 高級", 99000),
            listing("6", "無線マウス ケース単品", 50),
            listing("7", "無線マウス ジャンク", 65),
            listing("8", "有線マウス 普通", 300),
            listing("9", "無線マウス 訳あり", 700, condition="中古・傷あり"),
            listing("10", "ワイヤレス キーボード", 1100),
            listing("11", "ワイヤレス マウスパッド", 399),
            listing("12", "無線マウス 自作", 3600, seller="mine"),
            listing("13", "無線マウス 予備品", 4500),
            listing("14", "無線マウス 2台セット", 3200),
        ]
        expected = band(rows, account_id="mine", exclude_id="demo-13")
        self.assertEqual((expected["count"], expected["lower"], expected["upper"]), (3, 1750, 2250))
        self.assertIsNone(band(rows, query="PC周辺機器"))
        self.assertIsNone(band(rows, query="未知の品"))
        self.assertIsNone(band(rows, operation="faulty"))

    def test_same_brand_and_same_model_preferences(self):
        rows = [listing(str(i), f"Acme ワイヤレスマウス M100 色{i}", price, brand="Acme", seller=f"peer{i}")
                for i, price in enumerate([1000, 2000, 3000])]
        rows += [listing(f"n{i}", f"Acme 無線マウス 型{i}", 5000, brand="Acme")
                 for i in range(4)]
        rows += [listing(f"o{i}", f"別ブランド 無線マウス 型{i}", 8000) for i in range(4)]
        self.assertEqual(band(rows, brand="Acme", model="M100")["basis"], "同型・3件")
        self.assertEqual(band(rows, brand="Acme")["basis"], "同ブランド・同種・4件")
        self.assertTrue(band(rows, model="M100", query="M100")["basis"].startswith("同型"))

    def test_one_character_specific_alias_requires_matching_product_type(self):
        rows = [listing(str(i), f"掃除用 ほうき {kind}", price) | {"category": "home"}
                for i, (kind, price) in enumerate([("室内", 1000), ("玄関", 1300), ("卓上", 900)])]
        self.assertEqual(band(rows, query="箒", category="home")["count"], 3)
        self.assertIsNone(band(rows, query="園", category="home"))

    def test_sold_and_non_demo_are_not_comparables(self):
        rows = [listing("1", "無線マウス 小型", 1000), listing("2", "無線マウス 大型", 1200),
                listing("3", "無線マウス タッチ", 1400) | {"status": "sold"},
                listing("4", "無線マウス パネル", 1600) | {"id": "user-listing"}]
        self.assertIsNone(band(rows))
