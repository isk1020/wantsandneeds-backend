from contextlib import asynccontextmanager
import os

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from catalog import CATEGORIES, SAMPLES, category_for, get_field_specs, normalize, positive_price, price_bands, read_text, validate_listing
from recommend import text_features, train
from storage import CatalogStore, database_conninfo

MODEL = train()


def suggestions(query, store):
    category = category_for(query)
    if category is None:
        return {"category": None, "bands": [], "fields": []}
    items = store.listings(category)
    return {
        "category": CATEGORIES[category]["label"], "bands": price_bands(category, items),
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
    category = category_for(query)
    if category is None:
        return {"items": []}

    items = store.listings(category)
    fields = {field["key"]: field for field in get_field_specs(category, items)}
    required, preferred = parse_conditions(payload.get("conditions", {}), fields)
    required_values = {key: {normalize(value) for value in values} for key, values in required.items()}

    eligible = [item for item in items if item["price"] <= budget and all(
        normalize(item["attributes"][key]) in values for key, values in required_values.items()
    )]

    query_vector = MODEL.vector(text_features(query))
    results = []
    for item in eligible:
        score = MODEL.score(query_vector, category, item["name"], item["description"])
        differences = []
        matches = []
        for key, desired in preferred.items():
            actual = item["attributes"][key]
            if any(normalize(actual) == normalize(value) for value in desired):
                matches.append(f"{fields[key]['label']}：{actual}")
            else:
                differences.append({
                    "label": fields[key]["label"], "desired": " または ".join(dict.fromkeys(desired)), "actual": actual,
                })
        result = {
            **item, "differences": differences, "preferredMatches": matches,
            "reason": "予算内" + ("・必須条件に一致" if required else "") + "。商品名・説明文の関連度で比較。",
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
        allow_headers=["Content-Type"],
    )

    @api.exception_handler(ValueError)
    async def invalid_value(_request: Request, error: ValueError):
        return JSONResponse({"error": str(error)}, status_code=400)

    @api.exception_handler(RequestValidationError)
    async def invalid_request(_request: Request, _error: RequestValidationError):
        return JSONResponse({"error": "入力形式を確認してください。"}, status_code=400)

    @api.get("/healthz")
    def health(request: Request):
        request.app.state.store.check()
        return {"status": "ok"}

    @api.get("/api/categories")
    def categories():
        return [{"key": key, "label": category["label"], "fields": get_field_specs(key)[:-1]}
                for key, category in CATEGORIES.items()]

    @api.get("/api/suggestions")
    def suggested(query: str, request: Request):
        return suggestions(read_text(query, "商品名", 100), request.app.state.store)

    @api.post("/api/search")
    def search_products(payload: dict, request: Request):
        return search(payload, request.app.state.store)

    @api.post("/api/listings", status_code=201)
    def add_listing(payload: dict, request: Request):
        return request.app.state.store.create_listing(validate_listing(payload))

    return api


app = create_app()
