from collections import Counter
from pathlib import Path
import re
import unicodedata

ROOT = Path(__file__).resolve().parent

COMMON_FIELDS = {
    "condition": ("状態", ("新品", "中古・目立つ傷なし", "中古・傷あり")),
    "operation": ("動作", ("動作確認済み", "動作未確認", "動作に不具合あり")),
    "color": ("色", ("黒", "赤", "白", "ナチュラル", "その他")),
}

CATEGORIES = {
    "bass": {
        "label": "エレキベース", "keywords": ("エレキベース", "ベース", "bass"),
        "band_size": 5_000,
        "fields": {**COMMON_FIELDS, "strings": ("弦数", ("4弦", "5弦", "6弦"))},
    },
    "headphones": {
        "label": "ヘッドホン", "keywords": ("ヘッドホン", "ヘッドフォン", "headphone"),
        "band_size": 2_500,
        "fields": {**COMMON_FIELDS, "connection": ("接続", ("有線", "Bluetooth"))},
    },
    "keyboard": {
        "label": "キーボード", "keywords": ("キーボード", "keyboard"),
        "band_size": 2_500,
        "fields": {**COMMON_FIELDS, "layout": ("配列", ("日本語配列", "英語配列"))},
    },
}

LEGACY_CATEGORIES = frozenset(CATEGORIES)
GENERAL_FIELDS = {key: COMMON_FIELDS[key] for key in ("condition", "color")}
CATEGORIES.update({
    "clothing": {"label": "衣類・ファッション", "keywords": ("デニム", "ジーンズ", "シャツ", "ジャケット", "スニーカー", "ワンピース", "セーター", "コート"),
                 "fields": {**GENERAL_FIELDS, "size": ("サイズ", ("XS", "S", "M", "L", "XL", "その他"))}},
    "books": {"label": "本・雑誌", "keywords": ("書籍", "参考書", "小説", "漫画", "マンガ", "写真集", "雑誌", "絵本", "辞典"),
              "fields": {"condition": COMMON_FIELDS["condition"]}},
    "electronics": {"label": "家電・PC・スマホ", "keywords": ("電子レンジ", "掃除機", "炊飯器", "スマホ", "カメラ", "電気ケトル", "扇風機", "ドライヤー", "加湿器"),
                    "fields": COMMON_FIELDS},
    "home": {"label": "生活用品・家具", "keywords": ("収納", "食器", "マグカップ", "クッション"),
             "fields": GENERAL_FIELDS},
    "hobby": {"label": "ホビー・楽器・スポーツ", "keywords": ("フィギュア", "プラモデル", "ボードゲーム", "シンセサイザー", "テント", "寝袋", "登山", "アウトドア"),
              "fields": GENERAL_FIELDS},
    "other": {"label": "その他", "keywords": (), "fields": GENERAL_FIELDS},
})


def normalize(text):
    return unicodedata.normalize("NFKC", text).casefold().strip()


def is_demo(item):
    return item["id"].startswith("demo-")


def get_field_specs(category, items=()):
    fields = CATEGORIES[category]["fields"] if category else GENERAL_FIELDS
    brands = set()
    has_demo_headphones = False
    for item in items:
        if brand := item["attributes"].get("brand"):
            brands.add(brand)
        has_demo_headphones |= category == "headphones" and is_demo(item)
    if has_demo_headphones:
        fields = {
            **fields,
            "anc": ("ノイキャン", ("ノイキャン対応", "ノイキャン非対応")),
            "item_kind": ("商品区分", ("本体", "付属品のみ")),
        }
    return [
        {"key": key, "label": label, "values": list(values), "required": key == "condition" or category in LEGACY_CATEGORIES}
        for key, (label, values) in fields.items()
    ] + [{"key": "brand", "label": "ブランド", "values": sorted(brands, key=normalize)}]


MODEL_CODE = re.compile(r"(?<![a-z0-9])[a-z]{1,12}(?:-[a-z]{1,4})?[ -]*[0-9]{2,}[a-z0-9]*")
MODEL_DASHES = str.maketrans("‐‑‒–—−", "------")
MODEL_SEPARATORS = str.maketrans("", "", " -")
ACCESSORY_WORD = r"(?:ケース|カバー|イヤーパッド|ケーブル|\b(?:case|cover|ear ?pads?|cable)\b)"
ACCESSORY_QUERY = re.compile(ACCESSORY_WORD)
ACCESSORY_TITLE = re.compile(ACCESSORY_WORD + r"\s*(?:のみ|単品|only)?\s*(?:$|[（(])")


def local_questions(name, category):
    text = normalize(name)
    if category == "hobby" and any(word in text for word in ("テント", "寝袋", "登山", "アウトドア")):
        if "テント" in text:
            return ["ポールの曲がり", "生地の破れ"]
        if "寝袋" in text:
            return ["収納袋の有無", "中綿の偏り"]
        return ["付属品の内訳", "破損の有無"]
    return {
        "clothing": ["平置き採寸", "毛玉の有無"],
        "books": ["書き込みや線引きの有無", "版・刷数"],
        "electronics": ["電源コードの有無", "動作確認の内容"],
        "headphones": ["イヤーパッドの劣化", "ヘッドバンドの劣化"],
        "bass": ["ネックの反り", "フレットの摩耗"],
        "keyboard": ["反応しないキーの有無", "キーキャップの欠け"],
        "home": ["実寸", "割れ・欠けの有無"],
    }.get(category, ["傷・汚れの詳細", "付属品の内訳"])


def model_keys(text):
    normalized = normalize(text).translate(MODEL_DASHES)
    return {match.group().translate(MODEL_SEPARATORS) for match in MODEL_CODE.finditer(normalized)}


def search_tokens(text):
    normalized = normalize(text).translate(MODEL_DASHES)
    normalized = MODEL_CODE.sub(
        lambda match: " " + match.group().translate(MODEL_SEPARATORS) + " ", normalized
    )
    return re.findall(r"[^\W_]+", normalized)


def keyword_score(query, item):
    title = " ".join(search_tokens(item["name"]))
    description = " ".join(search_tokens(item["description"]))
    terms = search_tokens(query)
    if not terms or not all(term in title or term in description for term in terms):
        return 0
    requested_models = model_keys(query)
    if requested_models:
        title_models = model_keys(item["name"])
        # A model mentioned in the description does not replace a different model in the title.
        if not requested_models <= (title_models or model_keys(item["description"])):
            return 0
    if " ".join(terms) in title:
        return 3
    return 2 if all(term in title for term in terms) else 1


CLOTHES_QUERIES = frozenset(("服", "衣服", "衣類", "洋服", "衣料", "衣料品"))
TROUSERS_QUERIES = frozenset(("ズボン", "パンツ"))
TROUSERS_TITLE = re.compile(r"ズボン|パンツ|ジーンズ|スラックス|チノパン|短パン|trousers|jeans|\bpants\b")
GARMENT_TITLE = re.compile(
    r"衣服|衣類|洋服|夏服|冬服|子供服|制服|作業服|古着|シャツ|ブラウス|トップス|ワンピース|ジャケット|コート|パーカー|スカート|"
    r"セーター|カーディガン|ボディスーツ|ロンパース|オーバーオール|スウェット|レギンス|着物|浴衣"
)
NON_GARMENT_TITLE = re.compile(
    r"おむつ|オムツ|下着|肌着|インナー|ボクサー|ショーツ|ブリーフ|トランクス|パンティ|"
    r"スニーカー|シューズ|サンダル|パンプス|ローファー|スリッパ|スリッポン|ブーツ|"
    r"ネックレス|ペンダント|ピアス|イヤリング|ブレスレット|リング|バングル|"
    r"靴下|靴|帽子|ミトン|ソックス|ケース|ハンガー|カバー|"
    r"\b(?:diapers?|underwear|boxers?|briefs?|panties|shoes?|sneakers?|necklaces?|earrings?|cases?)\b"
)


def clothing_search_kind(query):
    text = normalize(query)
    if text in CLOTHES_QUERIES:
        return "garments"
    if text in TROUSERS_QUERIES:
        return "trousers"
    return None


def matches_clothing_kind(kind, item):
    if item["category"] != "clothing":
        return False
    title = normalize(item["name"])
    if NON_GARMENT_TITLE.search(title):
        return False
    trousers = bool(TROUSERS_TITLE.search(title))
    if kind == "trousers":
        return trousers
    return trousers or bool(GARMENT_TITLE.search(title))


def category_for(query):
    normalized = normalize(query)
    if clothing_search_kind(normalized):
        return "clothing"
    # Only offer categories with explicit product-name evidence.
    if any(word in normalized for word in ("ベースアンプ", "bass amp", "ベースケース")):
        return None
    matches = [key for key, category in CATEGORIES.items()
               if any(word in normalized for word in category["keywords"])]
    legacy_matches = [key for key in matches if key in LEGACY_CATEGORIES]
    choices = legacy_matches or matches
    return choices[0] if len(choices) == 1 else None


def sample(category, name, price, brand, condition, operation, color, description, **extra):
    return {
        "category": category, "name": name, "description": description,
        "price": price, "origin": "sample",
        "attributes": {"brand": brand, "condition": condition, "operation": operation, "color": color, **extra},
    }


CLEAN, SCRATCHED = "中古・目立つ傷なし", "中古・傷あり"
TESTED, UNTESTED = "動作確認済み", "動作未確認"
SAMPLES = [
    sample("bass", "Squier ジャズベース 4弦", 14000, "Squier", SCRATCHED, TESTED, "黒", "入門用のエレキベース。自宅練習向け。ボディに擦り傷。", strings="4弦"),
    sample("bass", "Yamaha プレシジョンタイプ 4弦", 12000, "Yamaha", CLEAN, TESTED, "赤", "練習用のエレキベース。初心者向けでシンプルな操作。", strings="4弦"),
    sample("bass", "Ibanez ショートスケールベース", 15000, "Ibanez", CLEAN, TESTED, "ナチュラル", "小さめのエレキベース。軽量で弦を押さえやすい。", strings="4弦"),
    sample("bass", "無印パッシブベース", 9000, "その他", SCRATCHED, UNTESTED, "黒", "エレキベース本体。アンプでの試奏は未実施。", strings="4弦"),
    sample("bass", "Ibanez アクティブベース 5弦", 18500, "Ibanez", CLEAN, TESTED, "黒", "アンプ接続確認済み。5弦のエレキベース。", strings="5弦"),
    sample("bass", "Squier Classic Vibe Jazz Bass", 26000, "Squier", SCRATCHED, TESTED, "黒", "ライブ向けのエレキベース。側面に傷あり。", strings="4弦"),
    sample("bass", "Squier Precision Bass", 28000, "Squier", SCRATCHED, TESTED, "白", "録音にも使えるパッシブのエレキベース。ボディに擦り傷。", strings="4弦"),
    sample("bass", "Yamaha TRBX エレキベース", 29500, "Yamaha", CLEAN, TESTED, "赤", "低音の調整ができるアクティブベース。", strings="4弦"),
    sample("headphones", "Sony モニターヘッドホン", 6500, "Sony", CLEAN, TESTED, "黒", "密閉型の有線ヘッドホン。音楽制作や録音の確認に。", connection="有線"),
    sample("headphones", "Anker ワイヤレスヘッドホン", 4300, "Anker", SCRATCHED, TESTED, "白", "Bluetooth対応のヘッドホン。外装に擦り傷。", connection="Bluetooth"),
    sample("keyboard", "Logicool コンパクトキーボード", 3800, "Logicool", SCRATCHED, TESTED, "白", "USB接続の日本語配列キーボード。", layout="日本語配列"),
    sample("keyboard", "Keychron メカニカルキーボード", 7100, "Keychron", CLEAN, TESTED, "黒", "英語配列の省スペースキーボード。", layout="英語配列"),
]


def positive_price(value):
    if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 100_000_000:
        return value
    raise ValueError("価格は1〜100,000,000円の整数で入力してください。")


def read_text(value, label, limit, required=True):
    if not isinstance(value, str) or len(value.strip()) > limit or (required and not value.strip()):
        raise ValueError(f"{label}を{limit}文字以内で入力してください。")
    return value.strip()


def validate_listing(payload, comparison=None):
    category = read_text(payload.get("category"), "カテゴリ", 30)
    if category not in CATEGORIES:
        raise ValueError("カテゴリを選んでください。")
    values = payload.get("attributes")
    if not isinstance(values, dict):
        raise ValueError("出品条件を入力してください。")
    legacy = category in LEGACY_CATEGORIES
    brand = read_text(values.get("brand", ""), "ブランド", 40, required=legacy)
    attributes = {"brand": brand} if brand else {}
    by_id = {row["id"]: row["answer"] for row in comparison or []}
    for key, (label, options) in CATEGORIES[category]["fields"].items():
        field_id = "overall_condition" if key == "condition" else key
        if field_id in by_id:
            attributes[key] = by_id[field_id]
            continue
        value = values.get(key, "")
        if not legacy and key != "condition" and value == "":
            continue
        if value not in options:
            raise ValueError(f"{label}を選んでください。")
        attributes[key] = value
    return {
        "category": category, "name": read_text(payload.get("name"), "商品名", 100),
        "description": read_text(payload.get("description", ""), "説明", 600, required=False),
        "price": positive_price(payload.get("price")), "attributes": attributes, "origin": "listing",
    }


def summary(items):
    return {
        "count": len(items),
        "conditions": Counter(item["attributes"]["condition"] for item in items).most_common(),
        "brands": Counter(item["attributes"]["brand"] for item in items).most_common(),
    }


def price_bands(category, items):
    size = CATEGORIES[category]["band_size"]
    groups = {}
    for item in items:
        lower = (item["price"] - 1) // size * size + 1
        groups.setdefault(lower, []).append(item)
    bands = []
    for lower, group in sorted(groups.items()):
        upper = lower + size - 1
        # Compare distances to the midpoint without rounding a half yen.
        item = min(group, key=lambda listing: (
            abs(2 * listing["price"] - lower - upper), listing["price"], listing["id"],
        ))
        example = {key: item[key] for key in ("id", "name", "price", "origin")}
        example.update({key: item["attributes"][key] for key in ("brand", "condition", "operation")})
        if category == "headphones" and item.get("has_photo"):
            example["has_photo"] = True
        bands.append({
            "lower": lower, "upper": upper, "example": example,
            "sources": [
                {"origin": origin, **summary(source)}
                for origin in ("sample", "listing")
                if (source := [item for item in group if item["origin"] == origin])
            ],
        })
    return bands
