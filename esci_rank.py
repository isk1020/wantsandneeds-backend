"""Optional Japanese shopping-query relevance model; never admits candidates."""
from functools import lru_cache
import json
from math import exp, isfinite
import os
from pathlib import Path
import re

from catalog import ACCESSORY_QUERY, model_keys, normalize, search_tokens

JAPANESE = re.compile(r"[ぁ-ゖァ-ヺ一-龯]")
FEATURE_VERSION = 1
FEATURE_COUNT = 22

MARKERS = {
    "bass": r"エレキベース|ベースギター",
    "headphones": r"ヘッド[ホフ][ォオ]?ン|ヘッドセット|イヤホン",
    "keyboard": r"キーボード|keyboard",
    "clothing": r"シャツ|ブラウス|ワンピース|パーカー|コート|ジャケット|デニム|ジーンズ|スニーカー|靴下|スカート|服|帽子",
    "books": r"書籍|雑誌|文庫|参考書|小説|マンガ|漫画|写真集|問題集|絵本|図鑑",
    "electronics": r"電子レンジ|掃除機|炊飯器|スマホ|カメラ|iphone|ipad|android|usb|パソコン|ノートpc|モニター|テレビ|ルーター|充電器|電池|冷蔵庫|ドライヤー",
    "hobby": r"フィギュア|プラモデル|鉄道模型|ボードゲーム|シンセサイザー|ギター|ピアノ|楽器|ドラム|ボール|キャンプ|釣り|ラケット|ゲーム|トレカ",
    "home": r"収納|食器|マグカップ|クッション|フライパン|包丁|家具|テーブル|タオル|カーテン|椅子|シーツ|ラック|布団|洗剤",
}
VALIDATED_SCOPES = frozenset({"books", "electronics", "hobby"})


def diagnostic(query):
    text = normalize(query)
    return next((key for key, pattern in MARKERS.items() if re.search(pattern, text)), "other")


def supported(query, category):
    scope = diagnostic(query)
    return scope in VALIDATED_SCOPES and (category is None or category == scope)



@lru_cache(maxsize=4096)
def prepare(text):
    tokens = tuple(search_tokens(text))
    compact = "".join(tokens)
    grams = tuple(set(zip(*(compact[i:] for i in range(n)))) for n in (1, 2, 3))
    return tokens, compact, grams


def features(query, title):
    qt, q, qgrams = prepare(query)
    tt, t, tgrams = prepare(title)
    recall = []
    precision = []
    for a, b in zip(qgrams, tgrams):
        overlap = len(a & b)
        recall.append(overlap / max(1, len(a)))
        precision.append(overlap / max(1, len(b)))
    terms = sum(term in t for term in qt) / max(1, len(qt))
    query_models = model_keys(query)
    title_models = model_keys(title) if query_models else set()
    accessory_query = bool(ACCESSORY_QUERY.search(normalize(query)))
    accessory_title = bool(ACCESSORY_QUERY.search(normalize(title)))
    return [
        *recall, *precision, terms, float(q == t), float(q in t), float(t in q),
        float(t.startswith(q)), float(t.endswith(q)),
        min(len(q), 60) / 60, min(len(t), 150) / 150, min(len(qt), 8) / 8, min(len(tt), 30) / 30,
        min(len(q), len(t)) / max(1, len(t), len(q)), float(accessory_query),
        float(accessory_title), float(accessory_title and not accessory_query),
        float(bool(query_models & title_models)),
        float(bool(query_models and title_models and not query_models & title_models)),
    ]


@lru_cache(maxsize=2)
def load_model(path):
    if not path:
        return None
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        weights = data["coefficients"]
        biases = data["intercepts"]
        if data["feature_version"] != FEATURE_VERSION or data["classes"] != ["C", "E", "I", "S"]:
            return None
        if len(biases) != 4 or len(weights) != 4 or any(len(row) != FEATURE_COUNT for row in weights):
            return None
        if not all(isfinite(value) for row in [biases, *weights] for value in row):
            return None
        return weights, biases
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        return None


def relevance(values, model):
    weights, biases = model
    scores = [bias + sum(weight * value for weight, value in zip(row, values))
              for row, bias in zip(weights, biases)]
    peak = max(scores)
    probabilities = [exp(score - peak) for score in scores]
    return (probabilities[1] + 0.3 * probabilities[3]) / sum(probabilities)


def eligible(query, legacy):
    return bool(not legacy and JAPANESE.search(query) and len(prepare(query)[1]) >= 3
                and not model_keys(query))


def ranker_for(query, legacy, category=None):
    model = load_model(os.environ.get("WAN_ESCI_RANK_MODEL"))
    if not model or not eligible(query, legacy) or not supported(query, category):
        return lambda _: 0.0
    q = prepare(query)[1]

    def rank(title):
        if q == prepare(title)[1]:
            return 1.0
        return relevance(features(query, title), model)

    return rank
