"""Conservative price bands from available local demo listings."""
import re
from statistics import median, quantiles

from catalog import ACCESSORY_TITLE, model_keys, normalize
from stock_search import ALIASES, match_evidence, parse_intent

MIN_PEERS = 3
CONDITIONS = {
    "new": "新品",
    "used_clean": "中古・目立つ傷なし",
    "used_damaged": "中古・傷あり",
}
OPERATIONS = {"working": "動作確認済み", "untested": "動作未確認"}
WIRELESS = re.compile(r"ワイヤレス|無線|コードレス|ブルートゥース|bluetooth|wireless", re.I)
WIRED = re.compile(r"有線|ワイヤード|\bwired\b", re.I)
UNSUITABLE = re.compile(
    r"ジャンク|故障品|部品取り|動作に不具合あり|"
    r"(?:ケース|カバー|キャップ|充電台|ソール|ケーブル|アダプター|付属品|パーツ|パッド|本体以外)(?:のみ|単品)|"
    r"(?:収納ケース|保護カバー|交換用(?:部品|パーツ|ソール))|マウス(?:用)?パッド|"
    r"(?:マウス|キーボード|カメラ|ゲーム機|ヘッドホン)用.{0,18}(?:ケース|カバー|パッド|ケーブル|充電台|電池|バッテリー)|"
    r"\b(?:for parts|case only|replacement parts|mouse\s*pad)\b"
)
BROAD = {
    "家電", "pc周辺機器", "pc周辺", "パソコン周辺機器", "周辺機器", "生活用品", "日用品",
    "本", "書籍", "読書", "本雑誌", "本・雑誌", "服", "洋服", "衣類", "衣類本体", "衣服",
    "商品", "中古", "新品", "その他", "アクセサリ", "アクセサリー", "雑貨", "工具", "セット",
}
NAME_ALIASES = re.compile(r"\bmice\b|\bmouse\b|\bmouse\s*pad\b")
BUNDLE = re.compile(r"セット|まとめ売り|バンドル|\bbundle\b|\bmultipack\b")
SEPARATORS = re.compile(r"[\W_]+")
SALE_WORDS = re.compile(r"^(?:(?:中古|新品|美品|未開封)[ ・:：-]+)+")


def title_text(value):
    return NAME_ALIASES.sub("マウス", normalize(value))


def key_text(value):
    return SEPARATORS.sub("", normalize(value))


def unsuitable_name(text):
    if UNSUITABLE.search(text):
        return True
    accessory = ACCESSORY_TITLE.search(text)
    return bool(accessory and not re.fullmatch(r"ケーブル|cable", accessory.group().strip()))


def connection_hint(title, attributes=None):
    attributes = attributes or {}
    value = normalize(attributes.get("connection", ""))
    if value in {"bluetooth", "無線", "ワイヤレス"} or WIRELESS.search(title):
        return "wireless"
    if value in {"有線", "wired"} or WIRED.search(title):
        return "wired"
    return ""


def lexical_match(terms, title):
    compact = re.sub(r"\s+", "", title)
    return all(
        bool(re.search(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])", title))
        if term.isascii() else term in compact
        for term in terms
    )


def product_terms(query, brand, model):
    stem = title_text(query)
    for modifier in (brand, model):
        if modifier:
            stem = stem.replace(title_text(modifier), " ")
    stem = SALE_WORDS.sub("", stem)
    stem = WIRED.sub(" ", WIRELESS.sub(" ", stem))
    return tuple(re.findall(r"[^\W_]+", stem))


def usable(item, desired, operation, account_id, exclude_id):
    attrs = item["attributes"]
    return (
        item["origin"] == "listing" and item["status"] == "available"
        and item["id"].startswith("demo-") and item["id"] != exclude_id
        and (not account_id or item["seller_id"] != account_id)
        and attrs.get("condition") == desired and (not operation or attrs.get("operation") == operation)
        and attrs.get("operation") != "動作に不具合あり"
        and attrs.get("item_kind") not in {"付属品のみ", "ジャンク", "セット品"}
        and not unsuitable_name(normalize(item["name"]))
        and not re.search(r"ジャンク品|部品取り専用|本体(?:は|が)?付属しません|本体なし", normalize(item["description"]))
        and isinstance(item["price"], int) and item["price"] > 0
    )


def known_models(item):
    explicit = {key_text(row.get("answer", "")) for row in item.get("checks", [])
                if row.get("id") == "model_number" and row.get("value") == "specified"}
    return (explicit - {""}) or model_keys(item["name"])


def price_band(items, *, exact_model=False):
    by_product = {}
    for item in items:
        name = SALE_WORDS.sub("", title_text(item["name"]))
        brand = key_text(item["attributes"].get("brand", ""))
        models = known_models(item)
        if exact_model:
            identity = ("seller", item["seller_id"]) if item["seller_id"] else ("unknown-seller",)
        else:
            identity = ("model", brand, tuple(sorted(models))) if models else ("title", key_text(name))
        by_product.setdefault(identity, set()).add(item["price"])
    values = sorted(median(prices) for prices in by_product.values())
    if len(values) < MIN_PEERS:
        return None
    center = median(values)
    # First remove order-of-magnitude mismatches, then use robust fences on the remainder.
    values = [price for price in values if center / 3 <= price <= center * 3]
    if len(values) >= 4:
        q1, _, q3 = quantiles(values, n=4, method="inclusive")
        spread = q3 - q1
        values = [p for p in values if q1 - 1.5 * spread <= p <= q3 + 1.5 * spread]
    if len(values) < MIN_PEERS:
        return None
    low, _, high = quantiles(values, n=4, method="inclusive")
    if high > low * 3:
        return None
    return {"lower": round(low), "upper": round(high), "count": len(values)}


def demo_price_band(query, category, condition, operation, brand, model, items, account_id=None, exclude_id=None):
    desired = CONDITIONS.get(condition)
    title = normalize(query)
    if not desired or category == "headphones" or operation == "faulty" or unsuitable_name(title):
        return None
    terms = product_terms(query, brand, model)
    base = " ".join(terms)
    text_key = key_text(base)
    # Reuse narrow aliases and structured product types. A category-only or multi-type intent
    # is never sufficient evidence for a useful price comparison.
    intent = parse_intent(base)
    type_evidence = any(
        len(c.group) == 1 and (c.group[0].title or c.group[0].types or c.group[0].clothing_kind == "trousers")
        for c in intent
    )
    if (len(text_key) < 2 and not (model or type_evidence)) or text_key in BROAD:
        return None
    broad_alias = ALIASES.get(re.sub(r"\s+", "", normalize(base)))
    if broad_alias and broad_alias.group and not type_evidence:
        return None
    connection = connection_hint(title)
    bundle = bool(BUNDLE.search(title))
    model_set = ({key_text(model)} if model else model_keys(query)) - {""}
    requested_brand = key_text(brand)
    same_type, same_brand, same_model = [], [], []
    operation = OPERATIONS.get(operation)
    for item in items:
        if not usable(item, desired, operation, account_id, exclude_id):
            continue
        candidate = title_text(item["name"])
        if bundle != bool(BUNDLE.search(candidate)):
            continue
        if connection and connection != connection_hint(candidate, item["attributes"]):
            continue
        exact_model = bool(model_set & known_models(item))
        lexical = bool(terms) and lexical_match(terms, candidate)
        if not lexical and not (type_evidence and match_evidence(intent, item)) and not (exact_model and not terms):
            continue
        same_type.append(item)
        if requested_brand and requested_brand == key_text(item["attributes"].get("brand", "")):
            same_brand.append(item)
        if exact_model:
            same_model.append(item)

    # The selected category can be an auto-suggested "Other". Specific product evidence above
    # is stronger than category metadata; do not silently widen to category-only matches.
    for basis, peers in (("同型", same_model), ("同ブランド・同種", same_brand), ("同種・同状態", same_type)):
        band = price_band(peers, exact_model=basis == "同型")
        if band:
            return {**band, "label": "デモ価格の目安", "basis": basis + "・" + str(band["count"]) + "件"}
    return None
