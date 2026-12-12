from contextlib import asynccontextmanager
import json
import os

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.security import HTTPBearer
from starlette.concurrency import run_in_threadpool

from accounts import login, logout, register, session_account
from catalog import (ACCESSORY_QUERY, ACCESSORY_TITLE, CATEGORIES, LEGACY_CATEGORIES, SAMPLES,
                     category_for, clothing_search_kind, get_field_specs, is_demo, keyword_score, local_questions, matches_clothing_kind, model_keys, normalize, positive_price,
                     price_bands, read_text, validate_listing)
from clustering import similar_items
from demo_price import demo_price_band
from esci_rank import ranker_for
from gemini import condition_questions, description_draft
from listing_answers import answer_fields, canonical_questions, comparison_answers, extra_answer
from listing_photo import MAX_LISTING_BODY, encode_photo
from merrec_hint import category_hint
from recommend import text_features, train
from storage import CatalogStore, PurchaseError, database_conninfo
import stock_search

MODEL = train()
BEARER = HTTPBearer(auto_error=False)


def required_account(request: Request, credentials=Depends(BEARER)):
    return session_account(request.app.state.store, credentials.credentials if credentials else None)


def category_options():
    return [{"key": key, "label": category["label"]} for key, category in CATEGORIES.items()]


def search_scope(category):
    if category is None or (isinstance(category, str) and category in CATEGORIES):
        return category
    raise ValueError("カテゴリを選んでください。")


def literal_candidates(query, category, items, *, narrow=False):
    if kind := clothing_search_kind(query):
        return [(item, 0) for item in items if matches_clothing_kind(kind, item)], False
    legacy = category in LEGACY_CATEGORIES and category_for(query) == category
    if legacy and not model_keys(query):
        text = normalize(query)
        if category == "headphones" and any(is_demo(item) for item in items):
            if ACCESSORY_QUERY.search(text):
                return [(item, 0) for item in items if keyword_score(query, item)], True
            if (text == "ワイヤレスヘッドホン" if narrow
                    else any(word in text for word in ("ワイヤレス", "bluetooth", "無線"))):
                return [(item, 0) for item in items
                        if item["attributes"].get("connection") == "Bluetooth"
                        and item["attributes"].get("item_kind") != "付属品のみ"], True
        if narrow and normalize(query) not in CATEGORIES[category]["keywords"]:
            return [(item, score) for item in items if (score := keyword_score(query, item))], True
        return [(item, 0) for item in items], True
    return [(item, score) for item in items if (score := keyword_score(query, item))], legacy


def search_candidates(query, category, store, items=None):
    if items is None:
        items = store.listings(category)
    enabled = stock_search.is_enabled()
    intent = stock_search.parse_intent(query) if enabled else ()
    # Keep the established wireless-headphone purchase and sold-receipt path.
    if enabled and model_keys(query):
        return stock_search.model_candidates(query, items), False, {}
    if not intent or (category == "headphones" and normalize(query) == "ワイヤレスヘッドホン"):
        if enabled and not intent and len(normalize(query)) == 1:
            return [], False, {}
        candidates, legacy = literal_candidates(query, category, items, narrow=enabled)
        return candidates, legacy, {}

    candidates, related = [], {}
    for item in items:
        if not stock_search.match_evidence(intent, item):
            continue
        literal = keyword_score(query, item)
        if literal:
            candidates.append((item, literal))
        elif item["status"] == "available" and item["origin"] == "listing":
            candidates.append((item, 0))
            related[item["id"]] = "・".join(concept.label for concept in intent)
    return candidates, False, related


def suggestions(query, category, store):
    pool = store.listings(category)
    candidates, legacy = literal_candidates(query, category, pool)
    items = [item for item, _ in candidates]
    if stock_search.is_enabled():
        known = {item["id"] for item in items}
        matches, _, _ = search_candidates(query, category, store, items=pool)
        items.extend(item for item, _ in matches if item["id"] not in known)
    return {
        "category": CATEGORIES[category]["label"] if category else None,
        "categoryKey": category,
        "categories": category_options(),
        "bands": price_bands(category, [item for item in items if item["status"] == "available" and not is_demo(item)]) if legacy else [],
        "fields": get_field_specs(category, items),
        "localQuestions": local_questions(query, category),
    }


def parse_conditions(conditions, fields):
    if not isinstance(conditions, dict):
        raise ValueError("検索条件を確認してください。")

    modes = ("required", "preferred")
    if any(mode in conditions for mode in modes):
        groups = {mode: conditions.get(mode, {}) for mode in modes}
        if set(conditions) - set(modes):
            raise ValueError("検索条件を確認してください。")
    else:
        # Existing clients can still send one value and mode per field.
        groups = {mode: {} for mode in modes}
        for key, choice in conditions.items():
            if not isinstance(choice, dict) or choice.get("mode") not in modes:
                raise ValueError("必須または任意を選んでください。")
            groups[choice["mode"]][key] = [choice.get("value")]

    for group in groups.values():
        if not isinstance(group, dict):
            raise ValueError("検索条件を確認してください。")
        for key, values in group.items():
            if key not in fields or not isinstance(values, list) or not values or any(
                value not in fields[key]["values"] for value in values
            ):
                raise ValueError("検索条件を確認してください。")

    return groups["required"], groups["preferred"]


def manual_conditions(payload):
    if (not isinstance(payload, dict) or set(payload) - {"required", "preferred"}
            or any(not isinstance(choice, dict) or set(choice) != {"label", "value"} for choice in payload.values())):
        raise ValueError("手入力の検索条件を確認してください。")
    return {
        mode: {"label": read_text(choice.get("label"), "確認項目", 40),
               "value": read_text(choice.get("value"), "回答", 100)}
        for mode, choice in payload.items()
    }


def manual_answer(item, choice):
    for row in item.get("checks", []):
        if (row.get("value") not in {"unknown", "unanswered"}
                and normalize(row["label"]).rstrip("?").strip() == normalize(choice["label"]).rstrip("?").strip()):
            return row["answer"]
    return ""


def search(payload, store):
    query = read_text(payload.get("query"), "商品名", 100)
    budget = positive_price(payload.get("budget"))
    category = search_scope(payload.get("category", category_for(query)))
    pool = store.listings(category)
    candidates, legacy, related = search_candidates(query, category, store, items=pool)
    related_enabled = stock_search.is_enabled()
    field_items = pool if related_enabled else (item for item, _ in candidates)
    fields = {field["key"]: field for field in get_field_specs(category, field_items)}
    required, preferred = parse_conditions(payload.get("conditions", {}), fields)
    manual = manual_conditions(payload.get("manualConditions", {}))
    required_values = {key: {normalize(value) for value in values} for key, values in required.items()}

    keyword_reason = "。商品名から対象の衣類を判定。" if clothing_search_kind(query) else "。商品名・説明文に一致。"
    body_query = bool(model_keys(query) or category_for(query)) and not ACCESSORY_QUERY.search(normalize(query))
    query_vector = MODEL.vector(text_features(query)) if legacy else {}
    tie_rank = ranker_for(query, legacy, category)
    results = []
    for item, score in candidates:
        attributes = item["attributes"]
        if item["price"] > budget or any(
            normalize(attributes.get(key, "")) not in values for key, values in required_values.items()
        ):
            continue
        if (choice := manual.get("required")) and normalize(manual_answer(item, choice)) != normalize(choice["value"]):
            continue
        if legacy:
            score = MODEL.score(query_vector, category, item["name"], item["description"])
        differences = []
        matches = []
        for key, desired in preferred.items():
            actual = attributes.get(key, "")
            if any(normalize(actual) == normalize(value) for value in desired):
                matches.append(f"{fields[key]['label']}：{actual}")
            else:
                differences.append({
                    "label": fields[key]["label"], "desired": " または ".join(dict.fromkeys(desired)), "actual": actual or "未記載",
                })
        if choice := manual.get("preferred"):
            actual = manual_answer(item, choice)
            if normalize(actual) == normalize(choice["value"]):
                matches.append(f"{choice['label']}：{actual}")
            else:
                differences.append({"label": choice["label"], "desired": choice["value"], "actual": actual or "未記載"})
        nearby = related.get(item["id"])
        reason = f"。関連商品（{nearby}）。" if nearby else keyword_reason
        result = {
            **item, **({"demo": True} if is_demo(item) else {}),
            "differences": differences, "preferredMatches": matches,
            "reason": ("予算内" + ("・必須条件に一致" if required or "required" in manual else "")
                       + ("。商品名・説明文の関連度で比較。" if legacy else reason)),
        }
        accessory = bool(body_query and ACCESSORY_TITLE.search(normalize(item["name"])))
        if nearby:
            result["related"] = True
        # Exact names lead, then literal hits, then evidence-based additions.
        tier = 0
        if related_enabled and not stock_search.exact_title(query, item["name"]):
            tier = 2 if nearby else 1
        results.append((tier, accessory, len(differences), -score, -tie_rank(item["name"]), item["price"], item["id"], result))

    results.sort(key=lambda row: row[:-1])
    return {"items": [row[-1] for row in results]}



def create_app(conninfo=None):
    @asynccontextmanager
    async def lifespan(api):
        store = CatalogStore(conninfo or database_conninfo())
        await run_in_threadpool(store.initialize, SAMPLES)
        api.state.store = store
        yield

    api = FastAPI(title="WantsAndNeeds API", lifespan=lifespan)
    origins = os.environ.get("CORS_ORIGINS", "http://127.0.0.1:3000,http://localhost:3000")
    api.add_middleware(
        CORSMiddleware,
        allow_origins=[origin.strip() for origin in origins.split(",") if origin.strip()],
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type", "Authorization"],
    )

    @api.exception_handler(ValueError)
    async def invalid_value(_request: Request, error: ValueError):
        return JSONResponse({"error": str(error)}, status_code=400)

    @api.exception_handler(RequestValidationError)
    async def invalid_request(_request: Request, _error: RequestValidationError):
        return JSONResponse({"error": "入力形式を確認してください。"}, status_code=400)

    @api.exception_handler(HTTPException)
    async def request_error(_request: Request, error: HTTPException):
        return JSONResponse({"error": error.detail}, status_code=error.status_code, headers=error.headers)

    @api.post("/api/auth/register", status_code=201)
    def register_account(payload: dict, request: Request):
        return register(request.app.state.store, payload)

    @api.post("/api/auth/login")
    def login_account(payload: dict, request: Request, response: Response):
        response.headers["Cache-Control"] = "no-store"
        return login(request.app.state.store, payload)

    @api.post("/api/auth/logout", status_code=204)
    def logout_account(request: Request, credentials=Depends(BEARER)):
        logout(request.app.state.store, credentials.credentials if credentials else None)
        return Response(status_code=204)

    @api.get("/healthz")
    def health(request: Request):
        request.app.state.store.check()
        return {"status": "ok"}

    @api.get("/api/categories")
    def categories():
        return [{**option, "fields": get_field_specs(option["key"])[:-1],
                 "brandRequired": option["key"] in LEGACY_CATEGORIES,
                 "comparisonFields": answer_fields()} for option in category_options()]

    @api.get("/api/suggestions")
    def suggested(query: str, request: Request, category: str | None = None, profileOnly: bool = False):
        query = read_text(query, "商品名", 100)
        scope = category_for(query) if category is None else search_scope(category or None)
        if profileOnly:
            return {"categoryKey": scope, "localQuestions": local_questions(query, scope)}
        options = suggestions(query, scope, request.app.state.store)
        if category is None and scope is None and (hint := category_hint(query)):
            options["categoryHint"] = {"key": hint, "label": CATEGORIES[hint]["label"]}
        return options

    @api.post("/api/search")
    def search_products(payload: dict, request: Request):
        return search(payload, request.app.state.store)

    @api.post("/api/demo-price-band")
    def demo_price(payload: dict, request: Request, credentials=Depends(BEARER)):
        if os.environ.get("WAN_SUBMISSION_DEMO") != "1" or not stock_search.is_enabled():
            raise HTTPException(404, "表示対象外です。")
        query = read_text(payload.get("query"), "商品名", 100)
        category = search_scope(payload.get("category"))
        condition = read_text(payload.get("condition", ""), "状態", 40, required=False)
        operation = read_text(payload.get("operation", ""), "動作", 40, required=False)
        brand = read_text(payload.get("brand", ""), "ブランド", 40, required=False)
        model = read_text(payload.get("model", ""), "型番", 80, required=False)
        exclude = read_text(payload.get("listingId", ""), "出品ID", 120, required=False)
        store = request.app.state.store
        account = required_account(request, credentials) if credentials else None
        return {"reference": demo_price_band(query, category, condition, operation, brand, model,
                                             store.available_demo_comparables(),
                                             account["id"] if account else None, exclude)}

    @api.post("/api/listings", status_code=201)
    async def add_listing(request: Request, account=Depends(required_account)):
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            raise HTTPException(415, "JSONでリクエストしてください。")
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > MAX_LISTING_BODY:
                raise HTTPException(413, "リクエストが大きすぎます。")
            body.extend(chunk)
        try:
            payload = json.loads(body)
        except (ValueError, RecursionError):
            raise HTTPException(400, "入力形式を確認してください。") from None
        if not isinstance(payload, dict):
            raise HTTPException(400, "入力形式を確認してください。")
        comparison = comparison_answers(payload["comparison"]) if "comparison" in payload else []
        item = validate_listing(payload, comparison)
        checks = payload.get("checks", {})
        if not isinstance(checks, dict) or len(checks) > 4:
            raise ValueError("追加の確認項目は4件までです。")
        answers = comparison.copy()
        seen_ids = {row["id"] for row in comparison}
        for key, value in checks.items():
            label = read_text(key, "確認項目", 40)
            answer = read_text(value, "回答", 100)
            row = extra_answer(label, answer) if comparison else {"label": label, "answer": answer}
            if field_id := row.get("id"):
                if field_id in seen_ids:
                    raise ValueError("同じ確認項目への回答は1件にしてください。")
                seen_ids.add(field_id)
            answers.append(row)
        photo = await run_in_threadpool(encode_photo, payload["photo"]) if "photo" in payload else None
        return await run_in_threadpool(request.app.state.store.create_listing, item, account["id"], photo, answers)

    @api.post("/api/listings/questions")
    def listing_questions(payload: dict, _account=Depends(required_account)):
        name = read_text(payload.get("name"), "商品名", 100)
        if payload.get("includeCategory") is True:
            fields = answer_fields() if payload.get("includeComparison") is True else None
            response = condition_questions(name, category_options(), fields)
            if fields:
                response["questions"] = canonical_questions(response["questions"])
            return response
        return {"questions": condition_questions(name)}

    @api.get("/api/listings/{item_id}/photo")
    def listing_photo(item_id: str, request: Request):
        photo = request.app.state.store.listing_photo(item_id)
        if photo is None:
            raise HTTPException(404, "写真がありません。")
        return Response(photo, media_type="image/jpeg",
                        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"})

    @api.get("/api/listings/{item_id}/similar")
    def similar_listings(item_id: str, request: Request):
        store = request.app.state.store
        category = store.listing_category(item_id)
        if category is None:
            raise HTTPException(404, "対象の商品が見つかりません。")
        if category not in LEGACY_CATEGORIES or item_id.startswith("demo-"):
            return {"items": []}
        items = [item for item in store.listings(category) if item["status"] == "available" and not is_demo(item)]
        return {"items": [{key: item[key] for key in ("id", "name", "price", "origin")}
                          for item in similar_items(items, item_id)]}

    @api.post("/api/listings/draft")
    def draft_listing(payload: dict, _account=Depends(required_account)):
        return {"description": description_draft(validate_listing(payload))}

    @api.post("/api/listings/{item_id}/purchase", status_code=201)
    def purchase_listing(item_id: str, request: Request, account=Depends(required_account)):
        try:
            return request.app.state.store.purchase(item_id, account["id"])
        except PurchaseError as error:
            raise HTTPException(error.status, str(error)) from error

    return api


app = create_app()
