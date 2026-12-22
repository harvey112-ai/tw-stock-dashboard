"""Auto-fetch official TWSE OpenAPI data + call Gemini API (free tier) to update data/latest.json."""
import datetime
import json
import os
import urllib.error
import urllib.request

TWSE_INDEX_URL = "https://openapi.twse.com.tw/v1/exchangeReport/MI_INDEX"
TWSE_STOCK_DAY_URL = "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"
OUT_PATH = os.path.join("data", "latest.json")

FOCUS_STOCKS = [
    "2330", "2454", "2317", "2308", "2382",
    "2891", "2882", "2408", "2383", "3008",
    "2603", "2618", "2379", "6285", "3037",
]
FOCUS_ETFS = [
    "0050", "006208", "00878", "0056", "00919",
    "00929", "00631L", "00881", "00679B",
]
WEEKDAY_ZH = ["週一", "週二", "週三", "週四", "週五", "週六", "週日"]


def fetch_json(url: str, timeout: int = 25):
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "tw-stock-dashboard-bot/2.1 (+https://github.com)"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def to_float(val):
    if val is None:
        return None
    s = str(val).replace(",", "").replace("+", "").replace(" ", "").strip()
    if not s or s in ("--", "X", "N/A", "除息", "除權"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def parse_stock_row(row: dict) -> dict:
    close = to_float(row.get("ClosingPrice"))
    change = to_float(row.get("Change"))
    opening = to_float(row.get("OpeningPrice"))
    high = to_float(row.get("HighestPrice"))
    low = to_float(row.get("LowestPrice"))
    vol_shares = to_float(row.get("TradeVolume"))
    vol_lots = round(vol_shares / 1000) if vol_shares is not None else None

    pct = None
    if close is not None and change is not None:
        prev = close - change
        if prev > 0:
            pct = round((change / prev) * 100, 2)

    return {
        "code": row.get("Code", ""),
        "name": row.get("Name", ""),
        "close": close,
        "change": change,
        "pct": pct,
        "open": opening,
        "high": high,
        "low": low,
        "vol_lots": vol_lots,
    }


def call_gemini_summary(api_key: str, payload: dict) -> dict:
    """Call Gemini REST API (Free Tier) to generate structured JSON commentary."""
    models = ["gemini-3.8-flash", "gemini-3-flash-preview"]
    compact_context = {
        "date": payload.get("date_label"),
        "taiex": payload.get("taiex"),
        "etfs": {
            k: {f: v.get(f) for f in ("close", "change", "pct", "vol_lots")}
            for k, v in payload.get("etfs", {}).items()
        },
        "stocks": {
            k: {f: v.get(f) for f in ("name", "close", "change", "pct")}
            for k, v in payload.get("stocks", {}).items()
        },
    }

    prompt = (
        "你是「台股少年」盤後分析師，請根據以下今日台灣證交所收盤數據，"
        "用白話、專業、客觀且不誇張的繁體中文，輸出一個嚴格的 JSON 物件（不要加 Markdown 標記）：\n"
        "{\n"
        '  "market_score": 0到100整數（綜合大盤漲跌與權值強弱）,\n'
        '  "market_status": "紅燈偏多 / 黃燈震盪 / 綠燈警戒 三選一加簡短括號原因",\n'
        '  "suggested_equity": "例如：建議持股 55%–65%",\n'
        '  "market_one_liner": "25字內大盤一句話摘要",\n'
        '  "etf_00878_advice": "60字內00878今日收盤與防禦觀察建議（勿提任何個人持股或金額）",\n'
        '  "scenario_a_summary": "70字內明日偏多反彈情境說明",\n'
        '  "scenario_b_summary": "70字內明日震盪回測情境說明"\n'
        "}\n\n"
        f"今日收盤數據：\n{json.dumps(compact_context, ensure_ascii=False)}"
    )

    body = json.dumps({
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.3,
            "responseMimeType": "application/json",
        },
    }).encode("utf-8")

    last_err = None
    for model in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        req = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": api_key,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=40) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            text = data["candidates"][0]["content"]["parts"][0]["text"].strip()
            if text.startswith("```"):
                text = text.strip("`").replace("json", "", 1).strip()
            parsed = json.loads(text)
            parsed["model_used"] = model
            return parsed
        except Exception as exc:
            last_err = f"{model}: {exc}"
    return {"error": last_err or "Gemini API call failed"}


def main():
    os.makedirs("data", exist_ok=True)
    now_tw = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))
    date_slash = now_tw.strftime("%Y/%m/%d")
    date_short = now_tw.strftime("%m/%d")
    weekday = WEEKDAY_ZH[now_tw.weekday()]

    payload = {
        "updated_at": now_tw.strftime("%Y/%m/%d %H:%M CST"),
        "date_slash": date_slash,
        "date_short": date_short,
        "date_label": f"{date_slash} {weekday}",
        "source": "TWSE OpenAPI + Gemini API",
        "taiex": {},
        "stocks": {},
        "etfs": {},
        "ai_summary": {},
    }

    # 1. Fetch TAIEX from TWSE MI_INDEX
    try:
        indices = fetch_json(TWSE_INDEX_URL)
        if isinstance(indices, list):
            for row in indices:
                if row.get("指數") == "發行量加權股價指數":
                    close = to_float(row.get("收盤指數"))
                    pts = to_float(row.get("漲跌點數"))
                    sign = -1 if "-" in str(row.get("漲跌", "")) else 1
                    change = round(pts * sign, 2) if pts is not None else None
                    pct = to_float(row.get("漲跌百分比"))
                    if pct is not None and sign < 0 and pct > 0:
                        pct = -pct
                    payload["taiex"] = {
                        "close": close,
                        "change": change,
                        "pct": pct,
                    }
                    break
    except Exception as exc:
        payload["taiex_error"] = str(exc)

    # 2. Fetch listed stocks & ETFs from TWSE STOCK_DAY_ALL
    try:
        rows = fetch_json(TWSE_STOCK_DAY_URL)
        if isinstance(rows, list):
            stock_set = set(FOCUS_STOCKS)
            etf_set = set(FOCUS_ETFS)
            for row in rows:
                code = row.get("Code", "")
                if code in stock_set:
                    payload["stocks"][code] = parse_stock_row(row)
                if code in etf_set:
                    payload["etfs"][code] = parse_stock_row(row)
    except Exception as exc:
        payload["stocks_error"] = str(exc)

    # 3. Call Gemini API if GEMINI_API_KEY is configured in GitHub Secrets
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if api_key:
        payload["ai_summary"] = call_gemini_summary(api_key, payload)
    else:
        payload["ai_summary"] = {"skipped": "GEMINI_API_KEY not set"}

    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"Updated {OUT_PATH} at {payload['updated_at']} (stocks={len(payload['stocks'])}, etfs={len(payload['etfs'])})")


if __name__ == "__main__":
    main()
