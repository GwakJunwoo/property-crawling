"""입찰표 검증 게이트(BID_SHEET_GATE).

판정·상한을 맞게 내도 입찰표에 0 하나를 더 쓰면 끝이다(2026 서울남부지법 영등포아트자이: 17억대 →
172억9,600만원, 보증금 약 1.5억 몰수 위기 보도). 입찰표를 쓰기 직전에 decision.json 과 대조해
돌이킬 수 없는 실수를 막는다. 경매레이더 check_bid_sheet 대조 호출도 함께 만들어 준다(법원 자료 대조는 그쪽).

오류(errors)가 하나라도 있으면 입찰표를 내면 안 된다. 경고(warnings)는 사람이 읽고 넘긴다.
"""
from __future__ import annotations

DEFAULT_DEPOSIT_RATE = 0.10
RE_AUCTION_DEPOSIT_RATE = 0.20
DIGIT_SLIP_FACTOR = 2.0   # 실행상한(없으면 최저가)의 2배를 넘으면 자릿수 실수로 본다


def korean_won(n: int) -> str:
    """152300000 → '1억5,230만원' (입찰표 금액을 소리 내어 다시 읽는 용도)."""
    if n <= 0:
        return f"{n:,}원"
    jo, r = divmod(n, 10**12)
    eok, r = divmod(r, 10**8)
    man, won = divmod(r, 10**4)
    parts = []
    if jo:
        parts.append(f"{jo:,}조")
    if eok:
        parts.append(f"{eok:,}억")
    if man:
        parts.append(f"{man:,}만")
    if won:
        parts.append(f"{won:,}")
    return "".join(parts) + "원"


def _re_auction(d: dict) -> bool:
    codes = {f.get("code") for f in (d.get("document_risk") or {}).get("findings", [])}
    flags = " ".join(str(x) for x in (d.get("meta") or {}).get("radar_risk_flags", []) or [])
    return "RE_AUCTION" in codes or "재매각" in flags


def check(d: dict, bid: int, deposit: int | None = None, min_bid: int | None = None,
          deposit_rate: float | None = None, bid_date: str | None = None) -> dict:
    """decision.to_dict() 결과 d 와 입찰표에 쓸 금액을 대조한다."""
    meta = d.get("meta") or {}
    ceiling = (d.get("ceiling") or {}).get("ceiling")
    min_bid = min_bid or (d.get("post_bid") or {}).get("min_bid") or meta.get("min_bid_price")
    errors: list[str] = []
    warnings: list[str] = []

    if d.get("verdict") == "패스":
        errors.append("판정이 '패스'인 물건이다. 입찰하지 않는다")
    if d.get("verdict") == "조건부" and d.get("open_checks"):
        warnings.append(f"조건부 판정: 남은 확인 {len(d['open_checks'])}건을 끝냈는지 확인")
    if min_bid and bid < min_bid:
        errors.append(f"입찰가 {bid:,}원 < 최저매각가격 {min_bid:,}원 → 무효")
    ref = ceiling or min_bid
    if ref and bid > ref * DIGIT_SLIP_FACTOR:
        errors.append(f"입찰가 {korean_won(bid)}은 {'실행상한' if ceiling else '최저가'} {korean_won(ref)}의 "
                      f"{bid / ref:.1f}배 → 자릿수(0) 실수 의심")
    elif ceiling and bid > ceiling:
        errors.append(f"입찰가 {bid:,}원 > 실행상한 {ceiling:,}원")
    if deposit is not None and deposit == bid and bid != (min_bid or 0):
        errors.append("보증금액 칸과 입찰가격 칸이 같다 → 칸을 바꿔 쓴 것 의심")

    rate = deposit_rate or (RE_AUCTION_DEPOSIT_RATE if _re_auction(d) else DEFAULT_DEPOSIT_RATE)
    need = int(min_bid * rate) if min_bid else None
    if need is not None:
        if deposit is None:
            warnings.append(f"보증금 미입력: 최저가 × {rate:.0%} = {need:,}원 이상 필요")
        elif deposit < need:
            errors.append(f"보증금 {deposit:,}원 < 필요 {need:,}원(최저가 × {rate:.0%}) → 무효")
        elif deposit > need * 1.5:
            warnings.append(f"보증금 {deposit:,}원이 필요액 {need:,}원보다 크게 많다(무효는 아님, 칸 확인)")
    if rate == RE_AUCTION_DEPOSIT_RATE and deposit_rate is None:
        warnings.append("재매각으로 보증금률 20% 가정 — 매각물건명세서 특별매각조건으로 확인")
    if meta.get("sale_date") and bid_date and bid_date != meta["sale_date"]:
        errors.append(f"입찰기일 {bid_date} ≠ 매각기일 {meta['sale_date']}")

    verify = {"tool": "check_bid_sheet",
              "args": {k: v for k, v in {"case_no": meta.get("case_no"), "court": meta.get("court"),
                                         "item_no": meta.get("item_no"), "bid_amount": bid, "deposit": deposit,
                                         "bid_date": bid_date or meta.get("sale_date")}.items() if v is not None}}
    return {"ok": not errors, "bid": bid, "bid_korean": korean_won(bid), "deposit": deposit,
            "deposit_required": need, "deposit_rate": rate, "ceiling": ceiling, "min_bid": min_bid,
            "errors": errors, "warnings": warnings, "verify": verify,
            "note": "오류가 없어도 경매레이더 check_bid_sheet(법원 자료 대조)를 verify 인자로 꼭 한 번 더 부른다"}
