"""환금성(유동성) 게이트 — 단기매도 전략의 출구를 정량화한다.

'싸게 사는 것'보다 '제때 팔 수 있는가'가 단기매도의 성패를 가른다. 같은 건물의 마지막 거래가
몇 년 전이면 매수자가 사실상 없다는 뜻이고, 그 물건은 가격과 무관하게 묶인다.

근거(날짜가 있는 거래만 '최근성' 근거로 인정):
  1) raw/molit_trades.json (국토부 실거래, 자체 크롤러) — 같은 건물(same_complex)·같은 동 매매, 거래일 있음
  2) get_market_value.comparable_trades 중 traded_month 가 있는 것(아파트·오피스텔 단지 거래)
  3) raw/liquidity_manual.json — 사람이 직접 확인한 사실(예: 사용자가 실거래 사이트에서 본 같은 건물 마지막 거래일).
     {"same_building_last_trade": "2020-05", "same_building_trades_5y": 0, "nearby_trades_12m": 2,
      "source": "누가·어디서 확인", "checked_on": "2026-12-07"}
  4) get_sold_cases — 주변·유사 물건 최근 12개월 경매 낙찰 건수(경매 시장의 거래 신호, 보조)
  날짜 없는 비교 사례(빌라 인근 실거래)는 '거래가 있었다'는 약한 신호로만 센다.

점수(0~100) = 같은 건물 최근성 50 + 인근 12개월 거래 30 + 경매 낙찰 12개월 20.
게이트(단기매도):
  - 같은 건물 마지막 거래 ≥ 48개월 전 → KILL(LIQUIDITY_STALE)
  - 24~48개월 전, 또는 같은 건물 거래 확인 불가 + 인근 12개월 날짜 있는 거래 < 3건 → REVIEW
  - 그 밖에 점수 < 40 → WARN
"""
from __future__ import annotations

import re
from datetime import date

from ..bundle import CaseBundle


def _ym(s) -> date | None:
    if not s:
        return None
    m = re.match(r"(\d{4})[-./]?(\d{1,2})", str(s))
    return date(int(m.group(1)), int(m.group(2)), 1) if m else None


def _months(a: date, b: date) -> int:
    return (b.year - a.year) * 12 + (b.month - a.month)


def _lot(address: str) -> str | None:
    m = re.search(r"([가-힣0-9]+(?:동|가|리))\s*(\d+(?:-\d+)?)", address or "")
    return f"{m.group(1)} {m.group(2)}" if m else None


def analyze(b: CaseBundle, today: date | None = None) -> dict:
    today = today or (b.as_of.date() if b.as_of else date.today())
    addr = b.case.get("address") or ""
    lot = _lot(addr)
    ev: list[str] = []
    same_dates: list[date] = []
    same_undated = 0
    nearby_12m = 0
    nearby_undated = 0

    # 1) 국토부 실거래(자체 크롤러)
    mt = b.raw.get("molit_trades") or {}
    for t in mt.get("trades", []) or []:
        d = _ym(t.get("deal_date"))
        if t.get("match") == "same_complex" and d:
            same_dates.append(d)
        elif d and _months(d, today) <= 12:
            nearby_12m += 1
    if mt.get("ok"):
        ev.append(f"국토부 실거래 {len(mt.get('trades') or [])}건(조회 {((mt.get('query') or {}).get('months'))}개월)")

    # 2) 경매레이더 비교 사례
    for t in b.get("get_market_value", "comparable_trades", []) or []:
        d = _ym(t.get("traded_month"))
        same = (not t.get("address")) or (lot and lot.split()[-1] in (t.get("address") or "") and lot.split()[0] in (t.get("address") or ""))
        if d:
            if same:
                same_dates.append(d)
            if _months(d, today) <= 12:
                nearby_12m += 1
        else:
            if same and t.get("address"):
                same_undated += 1
            else:
                nearby_undated += 1

    # 2-1) 경매레이더 실거래 비교기(VX-C): 같은 단지 최근 거래월·표본 수
    vxc = next((j for j in b.get("get_market_value", "judgments", []) or [] if j.get("code") == "VX-C"), None)
    if vxc:
        facts = {f.get("label"): f.get("value") for f in vxc.get("facts", []) or []}
        d = _ym(facts.get("최근 거래"))
        n = int(re.sub(r"\D", "", str(facts.get("표본") or "0")) or 0)
        if d:
            same_dates.append(d)
            if _months(d, today) <= 12:
                nearby_12m = max(nearby_12m, n)
            ev.append(f"경매레이더 실거래 비교기: 같은 단지 {n}건, 최근 {d:%Y-%m}")

    # 3) 사람이 확인한 사실
    man = b.raw.get("liquidity_manual") or {}
    manual_note = None
    if man:
        d = _ym(man.get("same_building_last_trade"))
        if d:
            same_dates.append(d)
        nearby_12m = max(nearby_12m, int(man.get("nearby_trades_12m") or 0))
        manual_note = f"사람 확인: 같은 건물 마지막 거래 {man.get('same_building_last_trade') or '-'} (출처: {man.get('source') or '미기재'}, {man.get('checked_on') or ''})"
        ev.append(manual_note)

    # 4) 경매 낙찰(보조)
    sold_12m = 0
    for key in ("nearby_sold", "similar_sold"):
        for s in b.get("get_sold_cases", key, []) or []:
            d = _ym(s.get("sold_date"))
            if d and _months(d, today) <= 12:
                sold_12m += 1

    last = max(same_dates) if same_dates else None
    age = _months(last, today) if last else None
    if age is None:
        rec = 10 if same_undated else 0
    else:
        rec = 50 if age <= 6 else 40 if age <= 12 else 25 if age <= 24 else 10 if age <= 48 else 0
    near = min(30, nearby_12m * 6) + (min(6, nearby_undated) if nearby_12m == 0 else 0)
    auc = min(20, sold_12m * 2)
    score = rec + min(30, near) + auc

    if age is not None and age >= 48:
        gate, why = "KILL", f"같은 건물 마지막 거래가 {last:%Y-%m}로 {age}개월 전 — 단기매도 출구 없음"
    elif age is not None and age >= 24:
        gate, why = "REVIEW", f"같은 건물 마지막 거래 {last:%Y-%m}({age}개월 전) — 매수층이 얇음"
    elif age is None and nearby_12m < 3:
        gate, why = "REVIEW", ("같은 건물 거래 시점을 확인할 수 없고(날짜 있는 거래 없음) 인근 12개월 날짜 있는 거래도 "
                               f"{nearby_12m}건 — 환금성 미확인")
    elif score < 40:
        gate, why = "WARN", f"환금성 점수 {score} < 40"
    else:
        gate, why = "OK", f"환금성 점수 {score}"
    return {
        "score": score, "gate": gate, "reason": why,
        "same_building_last_trade": f"{last:%Y-%m}" if last else None, "months_since_same_building_trade": age,
        "same_building_trades_dated": len(same_dates), "same_building_trades_undated": same_undated,
        "nearby_trades_12m_dated": nearby_12m, "nearby_trades_undated": nearby_undated,
        "auction_sold_12m": sold_12m, "components": {"same_building_recency": rec, "nearby": min(30, near), "auction": auc},
        "evidence": ev, "manual": manual_note,
        "note": "날짜 없는 비교 사례는 최근성 근거로 쓰지 않음. 국토부 실거래(자체 크롤러, --months 60 권장)나 사람 확인으로 보강",
    }
