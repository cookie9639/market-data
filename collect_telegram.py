"""텔레그램 공개 채널(t.me/s/채널) 최신 글 수집.

- 로그인 없이 공개 미리보기 페이지를 직접 읽는다(Claude 클라우드 읽기 도구는 옛 저장본을 주는 문제가 있어서).
- 채널마다 최근 HOURS 시간 안의 글을 ?before=ID 로 여러 페이지 거슬러 올라가며 모은다.
- 결과: data/telegram_latest.json (가장 최근 수집본, 08:50·12:00 예약 작업이 읽음)
"""
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone

import requests
from bs4 import BeautifulSoup

KST = timezone(timedelta(hours=9))
CHANNELS = {
    "FastStockNews": "주식 급등일보",
    "YeouidoStory2": "여의도스토리",
    "davidstocknew": "주식소리통 NEO",
    "newszzang": "세모뉴",
    "triple_stock": "테크밸리 Insight",
    "jeilstock": "이지스스트레티지 리서치",
    "pharmbiohana": "원리버(제약/바이오)",
}
HOURS = int(os.environ.get("TG_HOURS", "22"))  # 전일 15:30 이후를 덮도록 넉넉히
MAX_PAGES = int(os.environ.get("TG_MAX_PAGES", "25"))
TEXT_LIMIT = 2500
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
}


def fetch(url):
    for attempt in range(3):
        try:
            r = requests.get(url, headers=HEADERS, timeout=20)
            if r.status_code == 200:
                return r.text
        except requests.RequestException:
            pass
        time.sleep(2 + attempt * 2)
    return None


NQ_URL = "https://query1.finance.yahoo.com/v8/finance/chart/NQ%3DF?range=1d&interval=5m"


def nq_futures():
    """미니 나스닥 선물(NQ=F) 현재가와 전일 대비 등락률. 실패해도 텔레그램 수집은 계속한다."""
    try:
        body = fetch(NQ_URL)
        if not body:
            return {"error": "읽기 실패"}
        meta = json.loads(body)["chart"]["result"][0]["meta"]
        price = meta["regularMarketPrice"]
        prev = meta["chartPreviousClose"]
        at = datetime.fromtimestamp(meta["regularMarketTime"], KST)
        return {
            "price": price,
            "prev_close": prev,
            "change_pct": round((price / prev - 1) * 100, 2),
            "time_kst": at.strftime("%Y-%m-%d %H:%M"),
        }
    except Exception as e:
        return {"error": f"{type(e).__name__} {e}"}


def parse(html, channel):
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for m in soup.select(".tgme_widget_message"):
        post = m.get("data-post") or ""
        if "/" not in post:
            continue
        pid = int(post.split("/")[-1])
        t = m.select_one("time[datetime]")
        if not t:
            continue
        dt = datetime.fromisoformat(t["datetime"].replace("Z", "+00:00")).astimezone(KST)
        body = m.select_one(".tgme_widget_message_text")
        text = body.get_text("\n", strip=True) if body else ""
        # 링크 미리보기(기사 제목 등)
        prev = m.select_one(".tgme_widget_message_link_preview")
        preview = ""
        if prev:
            title = prev.select_one(".link_preview_title")
            desc = prev.select_one(".link_preview_description")
            site = prev.select_one(".link_preview_site_name")
            preview = " | ".join(
                x.get_text(" ", strip=True) for x in (site, title, desc) if x
            )[:600]
        fwd = m.select_one(".tgme_widget_message_forwarded_from_name")
        views = m.select_one(".tgme_widget_message_views")
        has_doc = bool(m.select_one(".tgme_widget_message_document_title"))
        doc = m.select_one(".tgme_widget_message_document_title")
        out.append(
            {
                "id": pid,
                "kst": dt.strftime("%Y-%m-%d %H:%M"),
                "text": text[:TEXT_LIMIT],
                "preview": preview,
                "forwarded_from": fwd.get_text(" ", strip=True) if fwd else "",
                "document": doc.get_text(" ", strip=True) if has_doc else "",
                "views": views.get_text(strip=True) if views else "",
                "url": f"https://t.me/{channel}/{pid}",
            }
        )
    return out


def collect(channel, since):
    posts, before, pages, oldest_seen = {}, None, 0, None
    while pages < MAX_PAGES:
        url = f"https://t.me/s/{channel}" + (f"?before={before}" if before else "")
        html = fetch(url)
        pages += 1
        if not html:
            break
        got = parse(html, channel)
        if not got:
            break
        for p in got:
            posts[p["id"]] = p
        oldest = min(got, key=lambda p: p["id"])
        oldest_seen = oldest["kst"]
        if datetime.strptime(oldest["kst"], "%Y-%m-%d %H:%M").replace(tzinfo=KST) < since:
            break
        if before == oldest["id"]:
            break
        before = oldest["id"]
        time.sleep(1.0)
    keep = [
        p
        for p in posts.values()
        if datetime.strptime(p["kst"], "%Y-%m-%d %H:%M").replace(tzinfo=KST) >= since
    ]
    keep.sort(key=lambda p: p["id"], reverse=True)  # 최신순
    return keep, pages, oldest_seen


def main():
    now = datetime.now(KST)
    since = now - timedelta(hours=HOURS)
    # 월요일 등 휴일 뒤에는 직전 평일 15:30부터 모은다(주말 글 포함)
    prev = now - timedelta(days=1)
    while prev.weekday() >= 5:
        prev -= timedelta(days=1)
    prev_close = prev.replace(hour=15, minute=30, second=0, microsecond=0)
    if prev_close < since:
        since = prev_close
    result = {
        "generated_at_kst": now.strftime("%Y-%m-%d %H:%M:%S"),
        "window_start_kst": since.strftime("%Y-%m-%d %H:%M"),
        "trigger": os.environ.get("GITHUB_EVENT_NAME", "local"),
        "nq_futures": nq_futures(),
        "channels": {},
        "errors": [],
    }
    for ch, name in CHANNELS.items():
        try:
            posts, pages, oldest = collect(ch, since)
            result["channels"][ch] = {
                "name": name,
                "count": len(posts),
                "pages_read": pages,
                "oldest_seen_kst": oldest,
                "latest_kst": posts[0]["kst"] if posts else None,
                "posts": posts,
            }
            if not posts:
                result["errors"].append(f"{ch}: 구간 안 글 없음 또는 읽기 실패")
        except Exception as e:  # 한 채널 실패가 전체를 막지 않게
            result["errors"].append(f"{ch}: {type(e).__name__} {e}")
    os.makedirs("data", exist_ok=True)
    with open("data/telegram_latest.json", "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    print(
        result["generated_at_kst"],
        result["nq_futures"],
        {k: v["count"] for k, v in result["channels"].items()},
        result["errors"],
    )


if __name__ == "__main__":
    main()
