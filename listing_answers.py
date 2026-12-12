import re
import unicodedata

# These IDs and values describe seller answers across categories. They carry no price weights.
ANSWER_FIELDS = {
    "overall_condition": ("総合状態", {
        "new": "新品", "used_clean": "中古・目立つ傷なし", "used_damaged": "中古・傷あり",
    }),
    "model_number": ("型番", {"specified": "型番を入力", "none": "型番なし"}),
    "operation": ("動作", {
        "working": "動作確認済み", "untested": "動作未確認", "faulty": "動作に不具合あり",
        "not_applicable": "対象外",
    }),
    "accessories": ("付属品", {"included": "あり", "none": "なし"}),
}
MISSING = {"unanswered": "未回答", "unknown": "わからない"}


def answer_fields():
    return [
        {"id": field_id, "label": label, "options": [
            {"value": value, "label": name} for value, name in {**MISSING, **options}.items()
        ]}
        for field_id, (label, options) in ANSWER_FIELDS.items()
    ]


def normalize_model_number(text):
    text = unicodedata.normalize("NFKC", text).upper().translate(str.maketrans("‐‑‒–—−", "------"))
    return re.sub(r"\s+", "", text)


def comparison_answers(payload):
    if not isinstance(payload, dict) or payload.keys() - ANSWER_FIELDS.keys():
        raise ValueError("比較用の確認項目を確認してください。")

    rows = []
    for field_id, (label, options) in ANSWER_FIELDS.items():
        value = payload.get(field_id, "unanswered")
        text = None
        if field_id == "model_number" and isinstance(value, dict):
            if value.keys() != {"value", "text"} or value["value"] != "specified":
                raise ValueError("型番の入力を確認してください。")
            text = value["text"]
            if not isinstance(text, str) or not 1 <= len(text.strip()) <= 80 or not text.strip().isprintable():
                raise ValueError("型番を80文字以内で入力してください。")
            text = text.strip()
            value = "specified"
        values = {**MISSING, **options}
        if not isinstance(value, str) or value not in values or (value == "specified" and not text):
            raise ValueError(f"{label}の回答を確認してください。")
        row = {"id": field_id, "label": label, "value": value, "answer": text or values[value]}
        if text:
            row["normalized_value"] = normalize_model_number(text)
        rows.append(row)
    return rows


# Verified equivalent phrasings from Gemini. Distinct or composite questions
# stay as free text so a narrower answer never stands in for a broader one.
EXTRA_QUESTIONS = (
    ("earpad_wear", "イヤーパッドの劣化", ("イヤーパッドの劣化・剥がれ",)),
    ("headband_wear", "ヘッドバンドの劣化", ("ヘッドバンドの劣化・ひび割れ",)),
    ("garment_measurements", "平置き採寸（ウエスト・股下）", (
        "平置き実寸（ウエスト・股下）", "平置き採寸（ウエスト・股下など）",
    )),
    ("book_edition_printing", "版・刷数", ("版数・刷数",)),
    ("book_annotations", "書き込みや線引きの有無", ()),
    ("garment_hem_alteration", "裾上げの有無", ()),
    ("garment_tag_size", "表記サイズ", ()),
)


def question_key(label):
    return unicodedata.normalize("NFKC", label).strip()


EXTRA_QUESTION_BY_LABEL = {
    question_key(alias): (question_id, label)
    for question_id, label, aliases in EXTRA_QUESTIONS
    for alias in (label, *aliases)
}


def canonical_questions(labels):
    return list(dict.fromkeys(
        EXTRA_QUESTION_BY_LABEL.get(question_key(label), (None, label))[1] for label in labels
    ))


def extra_answer(label, answer):
    question = EXTRA_QUESTION_BY_LABEL.get(question_key(label))
    if question is None:
        return {"label": label, "answer": answer}
    question_id, canonical_label = question
    return {"id": question_id, "label": canonical_label, "value": "specified", "answer": answer}
