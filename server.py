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
from catalog import (CATEGORIES, LEGACY_CATEGORIES, SAMPLES, category_for, get_field_specs,
                     keyword_score, normalize, positive_price, price_bands, read_text, validate_listing)
from clustering import similar_items
from gemini import condition_questions, description_draft
from listing_photo import MAX_LISTING_BODY, encode_photo
from recommend import text_features, train
from storage import CatalogStore, PurchaseError, database_conninfo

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


def search_candidates(query, category, store):
    items = store.listings(category)
    if category in LEGACY_CATEGORIES and category_for(query) == category:
        return [(item, 0) for item in items], True
    return [(item, score) for item in items if (score := keyword_score(query, item))], False


def suggestions(query, category, store):
    candidates, legacy = search_candidates(query, category, store)
    items = [item for item, _ in candidates]
    return {
        "category": CATEGORIES[category]["label"] if category else None,
        "categoryKey": category,
        "categories": category_options(),
        "bands": price_bands(category, [item for item in items if item["status"] == "available"]) if legacy else [],
        "fields": get_field_specs(category, items),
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


def search(payload, store):
    query = read_text(payload.get("query"), "商品名", 100)
    budget = positive_price(payload.get("budget"))
    category = search_scope(payload.get("category", category_for(query)))
    candidates, legacy = search_candidates(query, category, store)
    fields = {field["key"]: field for field in get_field_specs(category, (item for item, _ in candidates))}
    required, preferred = parse_conditions(payload.get("conditions", {}), fields)
    required_values = {key: {normalize(value) for value in values} for key, values in required.items()}

    query_vector = MODEL.vector(text_features(query)) if legacy else {}
    results = []
    for item, score in candidates:
        attributes = item["attributes"]
        if item["price"] > budget or any(
            normalize(attributes.get(key, "")) not in values for key, values in required_values.items()
        ):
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
        result = {
            **item, "differences": differences, "preferredMatches": matches,
            "reason": ("予算内" + ("・必須条件に一致" if required else "")
                       + ("。商品名・説明文の関連度で比較。" if legacy else "。商品名・説明文に一致。")),
        }
        results.append((len(differences), -score, item["price"], item["id"], result))

    results.sort(key=lambda row: row[:4])
    return {"items": [result for _, _, _, _, result in results]}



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
                 "brandRequired": option["key"] in LEGACY_CATEGORIES} for option in category_options()]

    @api.get("/api/suggestions")
    def suggested(query: str, request: Request, category: str | None = None):
        query = read_text(query, "商品名", 100)
        scope = category_for(query) if category is None else search_scope(category or None)
        return suggestions(query, scope, request.app.state.store)

    @api.post("/api/search")
    def search_products(payload: dict, request: Request):
        return search(payload, request.app.state.store)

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
        item = validate_listing(payload)
        checks = payload.get("checks", {})
        if not isinstance(checks, dict) or len(checks) > 4:
            raise ValueError("追加の確認項目は4件までです。")
        answers = [{"label": read_text(key, "確認項目", 40), "answer": read_text(value, "回答", 100)}
                   for key, value in checks.items()]
        photo = await run_in_threadpool(encode_photo, payload["photo"]) if "photo" in payload else None
        return await run_in_threadpool(request.app.state.store.create_listing, item, account["id"], photo, answers)

    @api.post("/api/listings/questions")
    def listing_questions(payload: dict, _account=Depends(required_account)):
        name = read_text(payload.get("name"), "商品名", 100)
        if payload.get("includeCategory") is True:
            return condition_questions(name, category_options())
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
        if category not in LEGACY_CATEGORIES:
            return {"items": []}
        items = [item for item in store.listings(category) if item["status"] == "available"]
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
