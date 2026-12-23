"""Auto-fetch official TWSE SAME-DAY data from www.twse.com.tw (not delayed openapi!) + Gemini API (台股少年 v2.1 synced).
v2.5: Uses www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?response=json&type=ALL for TAIEX + stocks/ETFs
and www.twse.com.tw/rwd/zh/fund/BFI82U?response=json for full institutional net buy/sell (best run at 20:00 CST).
"""
import datetime
import json
import os
import re
import urllib.request

TWSE_MI_INDEX_URL = "https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?response=json&type=ALL"
TWSE_INST_URL = "https://www.twse.com.tw/rwd/zh/fund/BFI82U?response=json"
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

SKILL_SYSTEM_RULES = """你是「台股少年」盤後戰情室分析師，請嚴格遵守以下核心規範：
1. 語氣與可讀性：白話、像懂盤的朋友聊盤後，把法人術語翻譯成人話（短句好讀），但保留完整分析深度，不喊單、不製造恐慌、不使用誇張字眼。
2. 零捏造原則：所有數字、漲跌幅與法人金額「只能」依據本次提供的證交所 API 數據；絕對禁止捏造未提供的新聞事件、美股收盤、10Y 美債殖利率或外資台指期未平倉口數。
3. 公開版隱私鐵律：禁止提及任何個人持股張數／股數、均價、帳面損益、扣款金額、國泰／元大帳戶、備用金或信貸數字。
4. 00878 追蹤規則：只呈現今日收盤、漲跌與防禦／觀察建議，禁止出現攤平試算或加碼金額計算。
5. 條件式情境框架：依據「加權漲跌與價位、三大法人買賣超方向、權值股（2330/2454/2317）強弱、高股息與金融防禦力、波動與風險情緒」五個面向綜合評估，輸出客觀的 0–100 環境分數與建議持股區間。
6. 15 檔個股評分卡：為資料中每一檔 stocks 代號輸出評分（-3.0～+3.0 分格式，如 "+1.0 分" / "-1.5 分"）、支撐／壓力／停損（如 "破 XXX"）與技術、基本、籌碼三面向短評；資料未涵蓋的籌碼細項請以當日漲跌結構與相對大盤強弱說明，勿瞎編券商分點。
7. 輸出格式：只能輸出合法的單一 JSON 物件，不要加 Markdown ``` 標記或任何額外說明文字。"""


def fetch_json(url: str, timeout: int = 30):
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; tw-stock-dashboard-bot/2.5; +[https://github.com](https://github.com))",
            "Cache-Control": "no-cache",
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def strip_html(val) -> str:
    if val is None:
        return ""
    return re.sub(r"<[^>]+>", "", str(val)).strip()


def parse_twse_date(val) -> datetime.date | None:
    """Parse TWSE date strings: Gregorian '20261223', '2026/12/23', or ROC '1151223', '115/12/23'."""
    if not val:
        return None
    s = re.sub(r"[^0-9]", "", str(val).strip())
    try:
        if len(s) == 8:
            return datetime.date(int(s[:4]), int(s[4:6]), int(s[6:8]))
        if len(s) == 7:
            return datetime.date(int(s[:3]) + 1911, int(s[3:5]), int(s[5:7]))
        if len(s) == 6:
            return datetime.date(int(s[:2]) + 1911, int(s[2:4]), int(s[4:6]))
    except ValueError:
        return None
    return None


def to_float(val):
    if val is None:
        return None
    s = strip_html(val).replace(",", "").replace("+", "").replace(" ", "").strip()
    if not s or s in ("--", "X", "N/A", "除息", "除權"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def parse_sign(sign_html) -> int:
    """Return -1 if TWSE HTML sign cell indicates negative change, else +1."""
    s = strip_html(sign_html)
    if "-" in s or "▼" in s:
        return -1
    if "+" in s or "▲" in s:
        return 1
    raw = str(sign_html or "").lower()
    if "green" in raw:
        return -1
    return 1


def find_col(fields: list[str], *keywords: str) -> int:
    for idx, f in enumerate(fields):
        name = str(f).strip()
        if any(k in name for k in keywords):
            return idx
    return -1


def parse_mi_index(data: dict) -> tuple[dict, dict, dict, datetime.date | None]:
    """Parse TAIEX, FOCUS_STOCKS, FOCUS_ETFS, and real trading date from [www.twse.com](https://www.twse.com).tw MI_INDEX JSON."""
    taiex = {}
    stocks = {}
    etfs = {}
    real_date = parse_twse_date(data.get("date")) if isinstance(data, dict) else None
    tables = data.get("tables", []) if isinstance(data, dict) else []
    stock_set = set(FOCUS_STOCKS)
    etf_set = set(FOCUS_ETFS)

    for tbl in tables:
        title = str(tbl.get("title", ""))
        fields = [str(f).strip() for f in tbl.get("fields", [])]
        rows = tbl.get("data", [])
        if not fields or not rows:
            continue

        # 1. TAIEX price index table
        if "價格指數" in title and "臺灣證券交易所" in title:
            c_idx = find_col(fields, "指數")
            c_close = find_col(fields, "收盤指數")
            c_sign = find_col(fields, "漲跌(+/-)", "漲跌")
            c_pts = find_col(fields, "漲跌點數")
            c_pct = find_col(fields, "漲跌百分比")
            for row in rows:
                if c_idx >= 0 and len(row) > c_idx and "發行量加權股價指數" in strip_html(row[c_idx]):
                    close = to_float(row[c_close]) if c_close >= 0 and len(row) > c_close else None
                    sign = parse_sign(row[c_sign]) if c_sign >= 0 and len(row) > c_sign else 1
                    pts = to_float(row[c_pts]) if c_pts >= 0 and len(row) > c_pts else None
                    change = round(pts * sign, 2) if pts is not None else None
                    pct = to_float(row[c_pct]) if c_pct >= 0 and len(row) > c_pct else None
                    if pct is not None and sign < 0 and pct > 0:
                        pct = -pct
                    taiex = {
                        "close": close,
                        "change": change,
                        "pct": pct,
                        "date": real_date.strftime("%Y/%m/%d") if real_date else "",
                    }
                    break

        # 2. All daily closing quotes (stocks + ETFs)
        if "每日收盤行情" in title:
            c_code = find_col(fields, "證券代號")
            c_name = find_col(fields, "證券名稱")
            c_vol = find_col(fields, "成交股數")
            c_open = find_col(fields, "開盤價")
            c_high = find_col(fields, "最高價")
            c_low = find_col(fields, "最低價")
            c_close = find_col(fields, "收盤價")
            c_sign = find_col(fields, "漲跌(+/-)")
            c_diff = find_col(fields, "漲跌價差")
            if c_code < 0 or c_close < 0:
                continue

            for row in rows:
                if len(row) <= c_code:
                    continue
                code = strip_html(row[c_code])
                if code not in stock_set and code not in etf_set:
                    continue
                close = to_float(row[c_close]) if len(row) > c_close else None
                opening = to_float(row[c_open]) if c_open >= 0 and len(row) > c_open else None
                high = to_float(row[c_high]) if c_high >= 0 and len(row) > c_high else None
                low = to_float(row[c_low]) if c_low >= 0 and len(row) > c_low else None
                vol_shares = to_float(row[c_vol]) if c_vol >= 0 and len(row) > c_vol else None
                vol_lots = round(vol_shares / 1000) if vol_shares is not None else None
                diff = to_float(row[c_diff]) if c_diff >= 0 and len(row) > c_diff else None
                sign = parse_sign(row[c_sign]) if c_sign >= 0 and len(row) > c_sign else 1
                change = round(diff * sign, 2) if diff is not None else None
                if change == 0:
                    change = 0.0

                pct = None
                if close is not None and change is not None:
                    prev = close - change
                    if prev > 0:
                        pct = round((change / prev) * 100, 2)

                item = {
                    "code": code,
                    "name": strip_html(row[c_name]) if c_name >= 0 and len(row) > c_name else "",
                    "date": real_date.strftime("%Y/%m/%d") if real_date else "",
                    "close": close,
                    "change": change,
                    "pct": pct,
                    "open": opening,
                    "high": high,
                    "low": low,
                    "vol_lots": vol_lots,
                }
                if code in stock_set:
                    stocks[code] = item
                if code in etf_set:
                    etfs[code] = item

    return taiex, stocks, etfs, real_date


def fetch_institutional() -> tuple[dict, datetime.date | None]:
    """Fetch TWSE BFI82U institutional net buy/sell in 億元 (full version incl. block trades after 19:40 CST)."""
    data = fetch_json(TWSE_INST_URL)
    rows = data.get("data", []) if isinstance(data, dict) else []
    inst_date = parse_twse_date(data.get("date")) if isinstance(data, dict) else None
    dealer = 0.0
    trust = 0.0
    foreign = 0.0
    total = 0.0
    found = False
    for row in rows:
        if len(row) < 4:
            continue
        name = strip_html(row[0])
        net = to_float(row[3])
        if net is None:
            continue
        net_yi = round(net / 1e8, 2)
        if "自營商" in name:
            dealer = round(dealer + net_yi, 2)
            found = True
        elif "投信" in name:
            trust = net_yi
            found = True
        elif "外資及陸資(不含外資自營商)" in name or "外資自營商" in name:
            foreign = round(foreign + net_yi, 2)
            found = True
        elif "合計" in name:
            total = net_yi
            found = True
    if not found:
        return {}, inst_date
    return {
        "date": data.get("date", ""),
        "foreign": foreign,
        "trust": trust,
        "dealer": dealer,
        "total": total,
    }, inst_date


def call_gemini_summary(api_key: str, payload: dict) -> dict:
    """Call Gemini REST API (Free Tier) using 台股少年 v2.1 synced rules."""
    models = ["gemini-3.8-flash", "gemini-3-flash-preview"]
    compact_context = {
        "date": payload.get("date_label"),
        "taiex": payload.get("taiex"),
        "institutional_yi": payload.get("institutional"),
        "etfs": {
            k: {f: v.get(f) for f in ("close", "change", "pct", "vol_lots")}
            for k, v in payload.get("etfs", {}).items()
        },
        "stocks": {
            k: {f: v.get(f) for f in ("name", "close", "change", "pct", "open", "high", "low")}
            for k, v in payload.get("stocks", {}).items()
        },
    }

    prompt = (
        f"{SKILL_SYSTEM_RULES}\n\n"
        "請輸出符合以下結構的 JSON 物件：\n"
        "{\n"
        '  "market_score": 0到100整數,\n'
        '  "market_status": "紅燈偏多 / 黃燈震盪 / 綠燈警戒 三選一加簡短括號原因",\n'
        '  "suggested_equity": "例如：建議持股 55%–65%",\n'
        '  "market_one_liner": "25字內大盤白話一句話摘要",\n'
        '  "etf_00878_advice": "60字內00878今日收盤、相對大盤強弱與觀察建議（嚴禁攤平計算與個人部位）",\n'
        '  "key_levels_line": "分水嶺：XXX 點｜關鍵防守 XXX｜下檔 XXX",\n'
        '  "scenario_a_title": "情境 A｜短線偏多反彈條件標題",\n'
        '  "scenario_a_summary": "70字內明日偏多反彈條件與觀察指標",\n'
        '  "scenario_a_tip": "觀察重點：45字內偏多情境的操作紀律（不提個人金額）",\n'
        '  "scenario_b_title": "情境 B｜震盪整理回測條件標題",\n'
        '  "scenario_b_summary": "70字內明日震盪回測條件與防守關鍵",\n'
        '  "scenario_b_tip": "風險提醒：45字內防守與零槓桿提醒（不提個人金額）",\n'
        '  "quadrants": {\n'
        '    "leader": {"title": "領頭強勢族群簡稱", "desc": "45字內依今日收盤數據點名領漲股"},\n'
        '    "attack": {"title": "抗跌輪動族群簡稱", "desc": "45字內依今日收盤數據點名抗跌股"},\n'
        '    "defense": {"title": "高股息與金融防守簡稱", "desc": "45字內依00878/00919/00929與金融股歸納"},\n'
        '    "risk": {"title": "轉弱慎追族群簡稱", "desc": "45字內依今日跌幅較重個股歸納"}\n'
        "  },\n"
        '  "stock_notes": {\n'
        '    "2330": {"score": "+1.0 分 或 -1.0 分", "support": "價位區間", "resistance": "價位區間", "stop": "破 XXX", "tech": "28字內白話技術短評", "fund": "25字內觀察重點", "chip": "25字內相對大盤強弱"},\n'
        '    "...請為資料中所有 stocks 代號輸出同樣結構..."\n'
        "  }\n"
        "}\n\n"
        f"今日證交所收盤與法人數據：\n{json.dumps(compact_context, ensure_ascii=False)}"
    )

    body = json.dumps({
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.25,
            "responseMimeType": "application/json",
        },
    }).encode("utf-8")

    last_err = None
    for model in models:
        url = f"[https://generativelanguage.googleapis.com/v1beta/models/](https://generativelanguage.googleapis.com/v1beta/models/){model}:generateContent"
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
            with urllib.request.urlopen(req, timeout=55) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            text = data["candidates"][0]["content"]["parts"][0]["text"].strip()
            if text.startswith("```"):
                text = text.strip("`").replace("json", "", 1).strip()
            parsed = json.loads(text)
            parsed["model_used"] = model
            parsed["prompt_version"] = "台股少年-v2.1-synced"
            return parsed
        except Exception as exc:
            last_err = f"{model}: {exc}"
    return {"error": last_err or "Gemini API call failed"}


def main():
    os.makedirs("data", exist_ok=True)
    now_tw = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))
    today_date = now_tw.date()

    payload = {
        "updated_at": now_tw.strftime("%Y/%m/%d %H:%M CST"),
        "fetched_date": today_date.strftime("%Y/%m/%d"),
        "date_slash": "",
        "date_short": "",
        "date_label": "",
        "is_fresh_today": False,
        "data_date_source": "fallback",
        "source": "TWSE www.twse.com.tw MI_INDEX + BFI82U + Gemini API (台股少年 v2.1 synced)",
        "taiex": {},
        "institutional": {},
        "stocks": {},
        "etfs": {},
        "ai_summary": {},
    }

    mi_date = None
    inst_date = None

    # 1. Same-day TAIEX + all listed stocks & ETFs from www.twse.com.tw MI_INDEX
    try:
        mi_raw = fetch_json(TWSE_MI_INDEX_URL)
        taiex, stocks, etfs, mi_date = parse_mi_index(mi_raw)
        payload["taiex"] = taiex
        payload["stocks"] = stocks
        payload["etfs"] = etfs
    except Exception as exc:
        payload["mi_index_error"] = str(exc)

    # 2. Full institutional net buy/sell (BFI82U)
    try:
        payload["institutional"], inst_date = fetch_institutional()
    except Exception as exc:
        payload["institutional_error"] = str(exc)

    # Use the REAL trading date returned by TWSE
    real_date = mi_date or inst_date or today_date
    if mi_date:
        payload["data_date_source"] = "TWSE_MI_INDEX"
    elif inst_date:
        payload["data_date_source"] = "TWSE_BFI82U"

    date_slash = real_date.strftime("%Y/%m/%d")
    date_short = real_date.strftime("%m/%d")
    weekday = WEEKDAY_ZH[real_date.weekday()]
    payload["date_slash"] = date_slash
    payload["date_short"] = date_short
    payload["date_label"] = f"{date_slash} {weekday}"
    payload["is_fresh_today"] = (real_date == today_date)

    if not payload["is_fresh_today"]:
        print(
            f"[WARN] TWSE 尚未更新為今日 ({today_date.strftime('%Y/%m/%d')})，"
            f"本次實際資料日期為：{date_slash}（來源：{payload['data_date_source']}）"
        )

    # 3. Gemini summary with 台股少年 v2.1 synced rules
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if api_key:
        payload["ai_summary"] = call_gemini_summary(api_key, payload)
    else:
        payload["ai_summary"] = {"skipped": "GEMINI_API_KEY not set"}

    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(
        f"Updated {OUT_PATH} at {payload['updated_at']} | data_date={date_slash} "
        f"(fresh_today={payload['is_fresh_today']}, stocks={len(payload['stocks'])}, "
        f"etfs={len(payload['etfs'])}, inst={bool(payload['institutional'])})"
    )


if __name__ == "__main__":
    main()
