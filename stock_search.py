"""Conservative local retrieval. Recognized intent and stock evidence are both required."""
from dataclasses import dataclass
from functools import lru_cache
import json
import os
from pathlib import Path
import re

from catalog import (
    ACCESSORY_QUERY, ACCESSORY_TITLE, CLOTHES_QUERIES, TROUSERS_QUERIES, keyword_score,
    matches_clothing_kind, model_keys, normalize,
)


@dataclass(frozen=True)
class Evidence:
    category: str
    title: str = ""
    types: tuple = ()
    exclude: str = ""
    clothing_kind: str = ""

    def matches(self, item, title, types):
        if item["category"] != self.category or (self.exclude and re.search(self.exclude, title)):
            return False
        if self.clothing_kind:
            return matches_clothing_kind(self.clothing_kind, item)
        return not self.title or bool(re.search(self.title, title)) or bool(set(self.types) & types)


BODY_EXCLUSIONS = r"ケース|イヤーパッド|カバー|交換用|\b(?:case|cover)\b"
HEADPHONES = Evidence("headphones", r"ヘッド[ホフ][ォオ]?ン|headphones?", exclude=BODY_EXCLUSIONS)
SPEAKERS = Evidence("electronics", "スピーカー|speakers?", ("SPEAKERS",), BODY_EXCLUSIONS)
KEYBOARD = Evidence("keyboard", "キーボード|keyboard", exclude=r"ケース|カバー|キーボード台|交換用")
HUB = Evidence("electronics", "ハブ|usb hub", ("MULTIPORT_HUB",), r"カバー|収納ケース")
PC_CABLE = Evidence("electronics", r"usb.{0,12}ケーブル|displayport.*ケーブル|hdmi.*ケーブル|lanケーブル",
                    exclude=r"ライトニング|iphone|充電専用|収納ケース")
PC_STAND = Evidence("electronics", "モニター(?:アーム|スタンド)|ノート(?:pc|パソコン)スタンド")
BROOM = Evidence("home", "ほうき|箒|broom", ("BROOM",))
CLEANING = (BROOM, Evidence("home", "ブラシ|モップ|ちりとり|掃除用", ("CLEANING_BRUSH",),
                         r"歯ブラシ|ヘアブラシ|トイレブラシ|交換用"))
TABLEWARE = Evidence("home", r"食器セット|ディナー皿|プレート|カトラリー|スプーン|フォーク|コップ|マグカップ",
                    ("DISHWARE_PLACE_SETTING", "FLATWARE", "DRINKING_CUP"), r"ラック|食器棚|水切り")
BOOK = Evidence("books")
MAT = Evidence("hobby", r"ヨガマット|ピラティスマット", ("EXERCISE_MAT",), r"収納|バッグのみ")
GARMENTS = Evidence("clothing", clothing_kind="garments")
TROUSERS = Evidence("clothing", clothing_kind="trousers")


@dataclass(frozen=True)
class Concept:
    label: str
    aliases: tuple
    group: tuple = ()
    attribute: tuple = ()
    description: str = ""

    def matches(self, item, title, types):
        if self.group and not any(evidence.matches(item, title, types) for evidence in self.group):
            return False
        if self.attribute:
            key, expected = self.attribute
            if normalize(item["attributes"].get(key, "")) != normalize(expected):
                return False
        if self.description:
            return bool(re.search(self.description, title + " " + normalize(item["description"])))
        return True


# Add evidence once per product type and compose it into types, broader groups and uses.
CONCEPTS = (
    Concept("服本体", tuple(CLOTHES_QUERIES) + ("衣類本体",), (GARMENTS,)),
    Concept("ズボン", tuple(TROUSERS_QUERIES) + ("ボトムス", "トラウザーズ"), (TROUSERS,)),
    Concept("ヘッドホン", ("ヘッドホン", "ヘッドフォン", "headphones", "headphone"), (HEADPHONES,)),
    Concept("スピーカー", ("スピーカー", "speaker", "speakers"), (SPEAKERS,)),
    Concept("音楽再生機器", ("音楽鑑賞", "音楽鑑賞用", "音楽を聴く", "オーディオ", "音楽再生"), (HEADPHONES, SPEAKERS)),
    Concept("録音のモニター用途", ("録音", "録音用", "録音モニター"), (HEADPHONES,),
            description=r"モニターヘッド[ホフ][ォオ]?ン|録音(?:用|の確認|向け)"),
    Concept("PC周辺機器", ("pc周辺機器", "pc周辺", "パソコン周辺機器", "パソコン周辺", "周辺機器"),
            (KEYBOARD, HUB, PC_CABLE, PC_STAND, SPEAKERS)),
    Concept("パソコン本体", ("パソコン", "pc", "ノートパソコン", "ノートpc"),
            (Evidence("electronics", r"ノートパソコン|ノートpc|デスクトップ(?:pc|パソコン)|macbook",
                      exclude=r"ケース|バッグ|スリーブ|スタンド|アーム|フィルム|用|交換"),)),
    Concept("カメラ本体", ("カメラ", "デジカメ", "デジタルカメラ"),
            (Evidence("electronics", r"カメラ", exclude=r"ケース|ポーチ|バッグ|アクセサリ|用|レンズのみ"),)),
    Concept("キーボード", ("キーボード", "keyboard"), (KEYBOARD,)),
    Concept("USBハブ", ("usbハブ", "usb hub", "usbポート増設", "usb増設"), (HUB,)),
    Concept("本・雑誌", ("本", "書籍", "読書", "読み物", "書物", "本・雑誌"), (BOOK,)),
    Concept("文庫", ("文庫", "文庫本"), (Evidence("books", r"文庫"),)),
    Concept("詩集", ("詩集", "ポエム"), (Evidence("books", r"詩集"),)),
    Concept("掃除用品", ("掃除用品", "掃除用具", "掃除道具", "清掃用品", "清掃用具", "掃除"), CLEANING),
    Concept("ほうき", ("ほうき", "箒", "broom"), (BROOM,)),
    Concept("食器", ("食器", "テーブルウェア", "tableware"), (TABLEWARE,)),
    Concept("生活用品", ("日用品", "生活用品"), (*CLEANING, TABLEWARE)),
    Concept("ヨガマット", ("ヨガマット", "ピラティスマット", "ヨガ用マット"), (MAT,)),
    Concept("無線接続", ("無線", "ワイヤレス", "bluetooth", "ブルートゥース"), attribute=("connection", "Bluetooth")),
    Concept("有線接続", ("有線", "ワイヤード"), attribute=("connection", "有線")),
    Concept("ノイキャン対応", ("ノイキャン", "ノイキャン対応", "ノイズキャンセリング"),
            (HEADPHONES,), attribute=("anc", "ノイキャン対応")),
    Concept("黒", ("黒", "黒色", "ブラック"), attribute=("color", "黒")),
    Concept("白", ("白", "白色", "ホワイト"), attribute=("color", "白")),
)

ALIASES = {re.sub(r"\s+", "", normalize(alias)): concept for concept in CONCEPTS for alias in concept.aliases}
PHRASES = sorted(ALIASES, key=len, reverse=True)


@lru_cache(maxsize=1)
def inventory_types(path):
    if not path:
        return {}
    try:
        rows = json.loads(Path(path).read_text(encoding="utf-8"))
        return {row["key"]: frozenset(row["source"]["official_types"])
                for row in rows if row["source"].get("type") == "ABO"}
    except (OSError, ValueError, TypeError, KeyError):
        return {}


def is_enabled():
    return bool(os.environ.get("WAN_RELATED_SEARCH_INVENTORY"))


def parse_intent(query):
    # Require coverage of the entire query. Never silently drop a brand, model or unknown qualifier.
    if model_keys(query):
        return ()
    rest = re.sub(r"\s+", "", normalize(query))
    concepts = []
    while rest:
        phrase = next((alias for alias in PHRASES if rest.startswith(alias)), None)
        if not phrase:
            return ()
        concept = ALIASES[phrase]
        if concept not in concepts:
            concepts.append(concept)
        rest = rest[len(phrase):]
    return tuple(concepts) if any(c.group for c in concepts) else ()


def match_evidence(intent, item):
    if item["attributes"].get("item_kind") == "付属品のみ":
        return False
    title = normalize(item["name"])
    if ACCESSORY_TITLE.search(title) and item["category"] in ("headphones", "keyboard", "bass"):
        return False
    types = frozenset()
    if item["id"].startswith("demo-"):
        key = item["id"][5:].rsplit("-", 1)[0]
        types = inventory_types(os.environ.get("WAN_RELATED_SEARCH_INVENTORY")).get(key, types)
    return all(concept.matches(item, title, types) for concept in intent)


def exact_title(query, title):
    return re.sub(r"\s+", "", normalize(query)) == re.sub(r"\s+", "", normalize(title))


def model_candidates(query, items):
    requested = model_keys(query)
    canonical = headphone_spelling(query)
    matches = []
    for item in items:
        if not requested <= model_keys(item["name"]):
            continue
        if not ACCESSORY_QUERY.search(canonical) and (
            item["attributes"].get("item_kind") == "付属品のみ"
            or ACCESSORY_TITLE.search(normalize(item["name"]))
        ):
            continue
        entry = {**item, "name": headphone_spelling(item["name"]),
                 "description": headphone_spelling(item["description"])}
        if score := keyword_score(canonical, entry):
            matches.append((item, score))
    return matches


def headphone_spelling(text):
    return re.sub(r"ヘッドフォ?ーン|ヘッドフォン", "ヘッドホン", normalize(text))
