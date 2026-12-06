"""SHIBUYA SKY 입장권 취소표 감시.

공식 예매 사이트(shibuyasky-ticket.triplabo.jp)가 쓰는 잔여석 API를 조회해서
지정한 날짜·시간대에 1석 이상 새로 생기면 Pushover 긴급 알람을 보낸다.
표준 라이브러리만 사용한다.

환경 변수 (GitHub Secrets): PUSHOVER_APP_TOKEN, PUSHOVER_USER_KEY
옵션:
  --test   현재 잔여석을 담은 테스트 알람을 무조건 보낸다.
"""

import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

JST = timezone(timedelta(hours=9))
STATE_FILE = Path(__file__).with_name("sky_state.json")

# 감시 대상 (사용자 지정): 12/19(토) 16:00~16:19 입장(12/6 추가), 16:20~16:39 입장(12/5)
TARGETS = [
    {"date": date(2026, 12, 19), "time": "16:00"},
    {"date": date(2026, 12, 19), "time": "16:20"},
]

# 확인 간격(초)과 한 번 실행될 때 반복 확인하는 총 시간(초).
# Cloudflare가 5분마다 실행을 걸므로 LOOP_SECONDS는 5분보다 조금 짧게 둔다.
INTERVAL = int(os.environ.get("SKY_INTERVAL", "30"))
LOOP_SECONDS = int(os.environ.get("SKY_LOOP_SECONDS", "270"))

# 이 수 이상 남아 있고, 직전 조회보다 늘었을 때 알린다.
MIN_SEATS = 1

# 같은 입장권이 일본어판과 외국어판(한국어·영어 등) 두 상품으로 따로 팔린다. 둘 다 본다.
PRODUCTS = [
    {
        "name": "한국어판",
        "lang": "KO",
        "product": "prod_agqchhbawn64ljait24jy4xvm4",
        "content": "pc_agqchhbavnyrtaefxftdqjsyqm",
        "activity": "LINKTIVITY-S801L",
        "url": "https://shibuyasky-ticket.triplabo.jp/ko/product/prod_agqchhbawn64ljait24jy4xvm4",
    },
    {
        "name": "일본어판",
        "lang": "JA",
        "product": "prod_agqbzkvrgjyjxnegsd35xlhhgu",
        "content": "pc_agqbzkvrej3atcc7z33xcc7oqe",
        "activity": "LINKTIVITY-7Q0MG",
        "url": "https://shibuyasky-ticket.triplabo.jp/ja/product/prod_agqbzkvrgjyjxnegsd35xlhhgu",
    },
]

API = "https://api.ars-neo.triplabo.com/v1/products/{lang}/{product}/calendar?{query}"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"
    ),
    "Accept": "application/json",
    "Origin": "https://shibuyasky-ticket.triplabo.jp",
    "Referer": "https://shibuyasky-ticket.triplabo.jp/",
    "grpc-metadata-agent": "shibuyasky-ticket",  # 예매 사이트가 보내는 판매처 식별 헤더
}


def http(url, data=None, timeout=20):
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_slots(p, day):
    """{"16:20": 잔여 수, ...} 형태로 그날 시간대별 잔여석을 돌려준다."""
    query = urllib.parse.urlencode({
        "product_content_id": p["content"],
        "activity_id": p["activity"],
        "display_currency": "JPY",  # 없으면 API가 INVALID_ARGUMENT를 돌려준다
        "target_date_from.year": day.year,
        "target_date_from.month": day.month,
        "target_date_from.day": day.day,
        "target_date_to.year": day.year,
        "target_date_to.month": day.month,
        "target_date_to.day": day.day,
    })
    data = http(API.format(lang=p["lang"], product=p["product"], query=query))
    slots = {}
    for d in data["activity_calendar"]["daily_availabilities"]:
        if d["date"] != day.isoformat():
            continue
        for t in d.get("time_availabilities", []):
            qty = sum(
                int(pa.get("allotment_quantity") or 0)
                for pa in t.get("plan_availabilities", [])
                if pa.get("plan_id") and pa.get("allotment_status") == "ALLOTMENT_STATUS_ALLOCABLE"
            )
            slots[t["time"][:5]] = qty
    return slots


def load_state():
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {"seats": {}}


def save_state(state):
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def alarm_send(title, text, link_url):
    """Pushover 긴급(emergency) 알림: 무음·방해금지 모드에서도 울리고, 확인할 때까지 반복한다."""
    token = os.environ.get("PUSHOVER_APP_TOKEN")
    user = os.environ.get("PUSHOVER_USER_KEY")
    if not (token and user):
        print("[alarm] Pushover Secrets가 없어 알람을 보내지 않음:\n" + title + "\n" + text)
        return False
    result = http(
        "https://api.pushover.net/1/messages.json",
        {
            "token": token,
            "user": user,
            "title": title,
            "message": text[:1000],
            "priority": 2,        # 긴급: 확인 버튼을 누를 때까지 반복
            "retry": 30,          # 30초마다 다시 울림
            "expire": 1800,       # 최대 30분 동안
            "sound": "persistent",
            "url": link_url,
            "url_title": "SHIBUYA SKY 예매 페이지",
        },
    )
    ok = result.get("status") == 1
    print(f"[alarm] 전송 {'성공' if ok else '실패'}: {result}")
    return ok


def label(t):
    d = t["date"]
    return f"{d.month}/{d.day}({'월화수목금토일'[d.weekday()]}) {t['time']}"


def check_once(state, test_mode):
    """한 번 조회해서, 새로 생긴 좌석이 있으면 알람을 보낸다. state는 그 자리에서 갱신한다."""
    now = datetime.now(JST)
    active = [
        t for t in TARGETS
        if now < datetime.combine(t["date"], datetime.strptime(t["time"], "%H:%M").time(), JST)
    ]
    if not active and not test_mode:
        print("감시할 시간대가 모두 지나 SHIBUYA SKY 감시를 종료합니다.")
        return False

    lines, link, any_gained = [], None, False
    cache = {}  # 같은 날짜는 상품별로 한 번만 조회한다.
    for t in active or TARGETS:
        for p in PRODUCTS:
            key = f"{t['date'].isoformat()} {t['time']} {p['lang']}"
            try:
                ck = (p["lang"], t["date"])
                if ck not in cache:
                    cache[ck] = fetch_slots(p, t["date"])
                qty = cache[ck].get(t["time"], 0)
            except Exception as exc:  # noqa: BLE001
                # 조회 실패는 Actions 기록에만 남기고, 이전 상태는 그대로 둔다.
                print(f"조회 실패 {key}: {exc}")
                continue
            prev = state["seats"].get(key, 0)
            print(f"{now:%H:%M:%S} {label(t)} {p['name']}: {qty}석 (직전 {prev}석)")
            gained = qty >= MIN_SEATS and qty > prev
            any_gained = any_gained or gained
            if gained or test_mode:
                lines.append(f"▶ {label(t)} {p['name']}: {qty}석")
                link = link or p["url"]
            state["seats"][key] = qty

    if lines:
        head = (
            "[시부야 스카이 취소표!] 바로 예매하세요"
            if any_gained
            else "[시부야 스카이 감시 테스트] 현재 잔여석"
        )
        try:
            alarm_send(head, "\n".join(lines), link or PRODUCTS[0]["url"])
        except Exception as exc:  # noqa: BLE001
            print(f"[알림 실패] {exc}")
    return True


def main():
    test_mode = "--test" in sys.argv
    state = load_state()
    # 한 번 실행되면 LOOP_SECONDS 동안 INTERVAL초마다 반복 확인한다.
    # Cloudflare가 5분마다 실행을 걸어 주므로, 결과적으로 약 30초 간격으로 확인하게 된다.
    deadline = time.monotonic() + (0 if test_mode else LOOP_SECONDS)
    while True:
        if not check_once(state, test_mode):
            break
        # 좌석 수가 바뀔 때만 파일이 달라지므로, 커밋도 그때만 생긴다.
        save_state(state)
        if time.monotonic() + INTERVAL > deadline:
            break
        time.sleep(INTERVAL)
        test_mode = False  # 테스트 알람은 첫 번째 확인에서 한 번만 보낸다.
    save_state(state)


if __name__ == "__main__":
    main()
