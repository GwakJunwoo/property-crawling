"""매물가치·적정가치 분석.

원칙
- '적정가치(fair value)'는 되팔거나 임대할 때 기준이 되는 시장가치 추정이다.
  예상낙찰가가 아니다. 예상낙찰가는 경매레이더 estimate_bid 범위만 쓴다.
- 여러 앵커(최근 실거래·경매레이더 추정시세·과거 실거래·감정가)를 시점 감쇠
  가중치로 묶고, 가중 분위수로 밴드를 만든다. 앵커끼리 어긋나면 숨기지 않고 플래그.
- 경매 낙찰사례 비율은 가치 앵커로 쓰지 않는다(경매레이더 지침: 낙찰가율을 곱해
  금액을 만들지 말 것). 대신 '감정가 신뢰도'와 '유동성' 신호로만 쓴다.
"""
from __future__ import annotations

import json
import re
import statistics
from dataclasses import dataclass, field
from datetime import date

from ..bundle import CaseBundle, Evidence
from ..ptype import classify

HALF_LIFE_MONTHS = 12.0
json_dumps = lambda o: json.dumps(o, ensure_ascii=False)  # 거래 12개월 지나면 가중치 절반


@dataclass
class Anchor:
    name: str
    value: int
    weight: float
    age_months: float
    evidence: Evidence
    note: str = ""

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "value": self.value,
            "weight": round(self.weight, 4),
            "age_months": round(self.age_months, 1),
            "note": self.note,
            "evidence": self.evidence.to_dict(),
        }


@dataclass
class Valuation:
    fair_value: int | None
    low: int | None
    high: int | None
    confidence: str
    dispersion: float | None
    anchors: list[Anchor] = field(default_factory=list)
    flags: list[dict] = field(default_factory=list)
    liquidity: dict = field(default_factory=dict)
    ptype: dict = field(default_factory=dict)
    rent: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "ptype": self.ptype,
            "rent": self.rent,
            "fair_value": self.fair_value,
            "low": self.low,
            "high": self.high,
            "confidence": self.confidence,
            "dispersion": None if self.dispersion is None else round(self.dispersion, 4),
            "anchors": [a.to_dict() for a in self.anchors],
            "flags": self.flags,
            "liquidity": self.liquidity,
            "disclaimer": "적정가치는 시장가치 추정이며 예상낙찰가가 아닙니다. 예상낙찰가는 경매레이더 estimate_bid 범위를 보세요.",
        }


# ----------------------------------------------------------------- helpers
def _months_between(a: date, b: date) -> float:
    return (b.year - a.year) * 12 + (b.month - a.month) + (b.day - a.day) / 30.0


def _parse_month(s: str | None) -> date | None:
    if not s:
        return None
    digits = re.sub(r"\D", "", str(s))
    if len(digits) >= 6:
        y, m = int(digits[:4]), int(digits[4:6])
        if 1 <= m <= 12:
            return date(y, m, 15)
    return None


def _parse_manwon(s: str) -> int | None:
    m = re.search(r"([\d,]+)\s*만원", s or "")
    return int(m.group(1).replace(",", "")) * 10_000 if m else None


def _decay(age_months: float) -> float:
    return 0.5 ** (max(age_months, 0.0) / HALF_LIFE_MONTHS)


def weighted_quantile(values: list[float], weights: list[float], q: float) -> float:
    """가중 분위수(선형 보간 없이 누적 가중치가 q 를 처음 넘는 값)."""
    pairs = sorted(zip(values, weights))
    total = sum(w for _, w in pairs)
    if total <= 0:
        raise ValueError("weights sum to zero")
    acc = 0.0
    for v, w in pairs:
        acc += w
        if acc / total >= q - 1e-12:
            return v
    return pairs[-1][0]


# ----------------------------------------------------------------- main
def analyze(b: CaseBundle, today: date | None = None, extra_anchors: list[dict] | None = None) -> Valuation:
    """extra_anchors: 공인중개사 agent 가 k-skill 등으로 찾은 추가 실거래(출처·거래월 필수)."""
    today = today or (b.as_of.date() if b.as_of else date.today())
    anchors: list[Anchor] = []
    flags: list[dict] = []
    recent_trade_n = 0

    area = b.case.get("area_m2")
    pt = classify(b.case.get("property_type"))
    vc = pt.valuation
    tol = vc.get("area_tol", 0.05)

    # 0) 자체 수집 국토부 실거래(raw/molit_trades.json): 유형별 비교 범위·단가 환산
    molit_recent_same = 0
    seen_molit: set[tuple] = set()
    for i, t in enumerate(b.get("molit_trades", "trades", []) or []):
        d = _parse_month(t.get("traded_month"))
        if not d or not t.get("price") or t.get("canceled"):
            continue
        age = _months_between(d, today)
        same_area = bool(area and t.get("area_m2") and abs(t["area_m2"] / area - 1) <= tol)
        if vc.get("unit_price_mode") and area and t.get("unit_price") and not same_area:
            val, how = int(t["unit_price"] * area), f"㎡당 {t['unit_price']:,}원 × {area}㎡"
        elif same_area or not area:
            val, how = int(t["price"]), ""
        else:
            continue
        base_w = vc.get("same_complex_weight", 1.5) if t.get("match") == "same_complex" else vc.get("same_dong_weight", 0.5)
        if base_w <= 0:
            continue
        if not same_area:
            base_w *= 0.6
        if same_area and age <= 12:
            molit_recent_same += 1
        seen_molit.add((t.get("traded_month"), t.get("floor"), int(t["price"])))
        anchors.append(Anchor(f"국토부 {t.get('traded_month')} {t.get('name') or t.get('dong') or ''} {t.get('floor') or ''}{'층' if t.get('floor') else ''}"
                              f"{' (단가 환산)' if how else ''}".strip(),
                              val, base_w * _decay(age), age,
                              Evidence("molit_trades", f"trades.{i}.price", t["price"]),
                              ("같은 단지" if t.get("match") == "same_complex" else "같은 동") + (f" · {how}" if how else "")))

    # 1) 개별 실거래(comparable_trades): 같은 면적(±5%)이면 가중치를 높게, 시점 감쇠 적용
    same_area_recent = 0
    for i, t in enumerate(b.get("get_market_value", "comparable_trades", []) or []):
        d = _parse_month(t.get("traded_month"))
        if not t.get("price"):
            continue
        undated = d is None
        age = _months_between(d, today) if d else 12.0  # 거래월 미상 → 1년 전 거래로 보수 가정
        same = bool(area and t.get("area_m2") and abs(t["area_m2"] / area - 1) <= max(0.05, tol))
        if (t.get("traded_month"), t.get("floor"), int(t["price"])) in seen_molit:
            continue  # 자체 수집 국토부 자료와 같은 거래 — 이중계산 방지
        if same and age <= 12 and not undated:
            same_area_recent += 1
        val, note = int(t["price"]), ""
        if not same and area and t.get("area_m2") and vc.get("unit_price_mode"):
            val, note = int(t["price"] / t["area_m2"] * area), f"㎡당 단가 × {area}㎡ 환산"
        label = t.get("traded_month") or (t.get("address") or "거래월 미상")
        w = (1.5 if same else 0.5) * _decay(age) * (0.7 if undated else 1.0)
        anchors.append(Anchor(f"실거래 {label} {str(t.get('floor', '')) + '층' if t.get('floor') else ''}{'' if same else ' (면적 다름)'}".strip(),
                              val, w, age, b.ev("get_market_value", f"comparable_trades.{i}.price"),
                              "; ".join(x for x in (note, "거래월 미상(12개월 전 가정)" if undated else "",
                                                    f"{t.get('distance_m')}m" if t.get("distance_m") else "") if x)))

    # 2) 실거래 평균(VX-C): 면적대가 넓고 편차가 크면, 또는 같은 면적 최근 거래가 따로 있으면 가중치를 낮춘다
    for j in b.get("get_market_value", "judgments", []) or []:
        if j.get("code") != "VX-C" or j.get("result") == "해당 자료 없음":
            continue
        facts = {f.get("label"): f.get("value") for f in j.get("facts", [])}
        avg = b.get("get_market_value", "estimate.real_trade_average") or _parse_manwon(facts.get("평균", ""))
        n = int(re.sub(r"\D", "", facts.get("표본", "0")) or 0)
        last = _parse_month(facts.get("최근 거래"))
        age = _months_between(last, today) if last else 6.0
        rng = [int(x.replace(",", "")) for x in re.findall(r"([\d,]+)\s*만원", facts.get("범위", ""))]
        spread = (max(rng) / min(rng)) if len(rng) == 2 and min(rng) > 0 else None
        w = 3.0 * min(n, 5) / 5 * _decay(age)
        notes = [f"표본 {n}건, 최근 거래 {facts.get('최근 거래')}, 면적대 {facts.get('면적대')}"]
        if spread and spread > 1.5:
            w *= 0.3
            notes.append(f"범위 {facts.get('범위')} 편차 커서 가중치 축소")
            flags.append({"code": "WIDE_TRADE_AVERAGE", "severity": "INFO",
                          "message": f"경매레이더 실거래 평균({facts.get('범위')}, 면적대 {facts.get('면적대')})은 편차가 커서 낮게 반영했습니다."})
        if same_area_recent >= 2:
            w *= 0.3
            notes.append("같은 면적 최근 거래가 따로 있어 축소")
        elif not (spread and spread > 1.5) and age <= 12:
            recent_trade_n = n
        if avg:
            anchors.append(Anchor("실거래 평균(경매레이더)", int(avg), w, age,
                                  b.ev("get_market_value", "estimate.real_trade_average"), "; ".join(notes)))
    recent_trade_n = max(recent_trade_n, same_area_recent, molit_recent_same + same_area_recent)

    # 3) 경매레이더 추정 시세
    est = b.get("get_market_value", "estimate.estimated_market_value")
    if est:
        est_asof = _parse_month(b.get("get_market_value", "estimate.as_of"))
        age = _months_between(est_asof, today) if est_asof else 1.0
        anchors.append(Anchor("경매레이더 추정 시세", int(est), 2.0 * _decay(age), age,
                              b.ev("get_market_value", "estimate.estimated_market_value")))

    # 3-1) 매도 호가(VX-N): 호가는 실거래보다 높게 형성된다. 경매레이더 실측 격차(오피스텔 약 12%)만큼 낮춰 약하게 반영
    ask = b.get("get_market_value", "estimate.asking_price_middle")
    vxn = next((j for j in b.get("get_market_value", "judgments", []) or [] if j.get("code") == "VX-N"), None)
    if ask and vxn and vxn.get("result") != "해당 자료 없음":
        gap = 0.12
        m = re.search(r"약\s*\+?(\d+)%", json_dumps(vxn))
        if m:
            gap = int(m.group(1)) / 100
        anchors.append(Anchor("매도 호가(격차 보정)", int(ask * (1 - gap)), 0.8, 0.5,
                              b.ev("get_market_value", "estimate.asking_price_middle"),
                              f"호가 중앙 {ask:,} − 경매레이더 실측 호가–실거래 격차 {gap:.0%}"))
        if not recent_trade_n:
            flags.append({"code": "ASKING_ONLY", "severity": "WARN",
                          "message": "실거래 없이 호가로만 가치를 추정했습니다. 현장 탐문으로 실제 거래 가능 가격을 확인하세요."})

    # 3-2) 자체 수집 매물 호가(raw/asking_listings.json): 유형별 호가–실거래 격차만큼 낮춰 약하게
    ss = b.get("asking_listings", "sale_summary", {}) or {}
    if b.get("asking_listings", "ok") and ss.get("median"):
        gap = vc.get("asking_gap", 0.10)
        val = ss["median"] if ss.get("scope") == "same_building" or not (area and ss.get("unit_median")) else int(ss["unit_median"] * area)
        anchors.append(Anchor(f"현재 호가 {ss['n']}건({'같은 건물' if ss.get('scope') == 'same_building' else '주변'})",
                              int(val * (1 - gap)), 0.6 if ss.get("scope") == "same_building" else 0.3, 0.2,
                              Evidence("asking_listings", "sale_summary.median", ss["median"]),
                              f"호가 중앙 {val:,} − 유형별 격차 가정 {gap:.0%}"))
        if not recent_trade_n and not ask:
            flags.append({"code": "ASKING_ONLY", "severity": "WARN",
                          "message": "실거래 없이 호가로만 가치를 추정했습니다. 현장 탐문으로 실제 거래 가능 가격을 확인하세요."})

    # 4) 감정가(법원 감정평가). 경매 진행 기간만큼 시점이 늦다
    appraisal = b.case.get("appraisal_price")
    if appraisal:
        started = _parse_month(b.get("get_court_records", "case_dates.auction_started"))
        age = _months_between(started, today) if started else 9.0
        anchors.append(Anchor("법원 감정가", int(appraisal), 1.0 * _decay(age), age,
                              b.ev("get_case", "case.appraisal_price"), "감정 시점 이후 시장 변화 미반영"))

    # 5) 공인중개사 agent 추가 앵커: 출처와 거래월이 있는 것만 받는다
    for i, x in enumerate(extra_anchors or []):
        d = _parse_month(x.get("traded_month"))
        if not d or not x.get("value") or not x.get("source"):
            flags.append({"code": "EXTRA_ANCHOR_REJECTED", "severity": "INFO",
                          "message": f"추가 앵커 {i} 거부: value·traded_month·source 필요"})
            continue
        age = _months_between(d, today)
        anchors.append(Anchor(f"[중개사] {x.get('name', '추가 실거래')}", int(x["value"]), 1.0 * _decay(age), age,
                              Evidence("opinions/broker", f"extra_anchors.{i}", x.get("source"))))

    if not anchors:
        return Valuation(None, None, None, "없음", None, [], [{"code": "NO_VALUE_DATA", "severity": "REVIEW",
                         "message": "가치 앵커가 하나도 없습니다. get_market_value 를 수집하세요."}])

    # 경매레이더 추정 시세가 다른 근거들과 크게 어긋나면(예: 대지지분 평당가로 낸 빌라 시세) 가중치를 낮춘다
    radar = next((a for a in anchors if a.name == "경매레이더 추정 시세"), None)
    others = [a.value for a in anchors if a is not radar]
    if radar and others:
        ref = sorted(others)[len(others) // 2]
        ratio = radar.value / ref if ref else 1.0
        if ratio > 1.6 or ratio < 0.6:
            radar.weight = round(radar.weight * 0.1, 4)
            radar.note = (radar.note + "; " if radar.note else "") + f"다른 근거 중앙 {ref:,}원의 {ratio:.0%} — 이상치로 보고 가중치 1/10"
            flags.append({"code": "RADAR_ESTIMATE_OUTLIER", "severity": "WARN",
                          "message": f"경매레이더 추정 시세 {radar.value:,}원이 다른 근거 중앙 {ref:,}원과 {ratio:.0%}로 어긋나 가중치를 낮췄습니다. 산정 근거(대지지분 단가 등)를 확인하세요."})

    vals = [a.value for a in anchors]
    ws = [a.weight for a in anchors]
    center = weighted_quantile(vals, ws, 0.5)
    low = weighted_quantile(vals, ws, 0.25)
    high = weighted_quantile(vals, ws, 0.75)
    dispersion = (high - low) / center if center else None

    recent = [a for a in anchors if a.age_months <= 12]
    # 경매레이더 추정시세가 같은 실거래에서 나왔다면 독립 증거가 아니다(이중계산 방지):
    # '높음'은 최근 실거래 표본 5건 이상일 때만 준다.
    if len(recent) >= 2 and dispersion is not None and dispersion <= 0.10 and recent_trade_n >= vc.get("min_trades_high_conf", 5):
        conf = "높음"
    elif len(recent) >= 1 and dispersion is not None and dispersion <= 0.25:
        conf = "보통"
    else:
        conf = "낮음"

    # --- 앵커 간 괴리 플래그
    if appraisal and center:
        gap = appraisal / center - 1
        if gap > 0.15:
            flags.append({"code": "APPRAISAL_ABOVE_MARKET", "severity": "WARN",
                          "message": f"감정가가 적정가치 중앙값보다 {gap:.0%} 높습니다. 최저가율(감정가 대비)만 보고 싸다고 판단하면 안 됩니다.",
                          "value": round(gap, 4)})
    inv_mv = b.get("get_investment_return", "market_value")
    if inv_mv and center and inv_mv / center - 1 > 0.10:
        flags.append({"code": "RETURN_CALC_BASIS_INFLATED", "severity": "WARN",
                      "message": (f"경매레이더 수익계산이 시장가치를 {inv_mv:,}원으로 잡았습니다"
                                  f"(적정가치 중앙값 {center:,}원보다 {inv_mv / center - 1:.0%} 높음). "
                                  "그 수익률을 그대로 믿지 말고 입찰상한 계산 결과를 보세요."),
                      "evidence": b.ev("get_investment_return", "market_value").to_dict()})
    if recent_trade_n and recent_trade_n < 5:
        flags.append({"code": "THIN_RECENT_TRADES", "severity": "INFO",
                      "message": f"최근 실거래 표본 {recent_trade_n}건. 경매레이더 추정시세도 같은 거래에서 나왔을 수 있어 독립 증거로 보지 않습니다."})
    if conf == "낮음":
        flags.append({"code": "LOW_VALUE_CONFIDENCE", "severity": "WARN",
                      "message": "최근 1년 내 가치 증거가 부족하거나 앵커 간 편차가 큽니다. 현장 호가·중개사 탐문으로 보강하세요."})

    # --- 유동성/감정가 신뢰도: 경매 낙찰사례(가치 앵커 아님)
    sold = b.get("get_sold_cases", "similar_sold", []) or []
    ratios = [s["sold_to_appraisal_pct"] for s in sold if s.get("sold_to_appraisal_pct")]
    fails = [s.get("fail_count_before_sale") for s in sold if s.get("fail_count_before_sale") is not None]
    liquidity = {
        "similar_sold_n": len(ratios),
        "similar_sold_ratio_median_pct": round(statistics.median(ratios), 1) if ratios else None,
        "similar_sold_ratio_min_pct": min(ratios) if ratios else None,
        "similar_sold_ratio_max_pct": max(ratios) if ratios else None,
        "similar_fail_count_median": statistics.median(fails) if fails else None,
        "this_round_sale_probability_pct": b.get("estimate_bid", "this_round_sale_probability.probability_pct"),
        "note": "낙찰사례 비율은 감정가 신뢰도·유동성 신호로만 씁니다. 이 비율로 이 물건의 낙찰 금액을 만들지 않습니다.",
    }
    area = b.case.get("area_m2")
    if area is not None and area < 20:
        flags.append({"code": "MICRO_UNIT_LIQUIDITY", "severity": "WARN",
                      "message": f"전용 {area}㎡ 초소형입니다. 매수층이 얇아 매도 유동성이 낮고, 담보가치·대출 조건이 불리할 수 있습니다."})
    if fails and statistics.median(fails) >= 3:
        flags.append({"code": "SEGMENT_CHRONIC_FAILS", "severity": "INFO",
                      "message": f"유사 물건이 보통 {statistics.median(fails)}회 유찰 뒤 매각됐습니다. 이 세그먼트는 감정가가 시장보다 높게 잡히는 경향이 있습니다."})

    # --- 임대 시세(자체 수집 전월세) → 전세가율
    rent = dict(b.get("molit_trades", "rent_summary", {}) or {})
    if rent.get("jeonse_median") and center:
        rent["jeonse_ratio"] = round(rent["jeonse_median"] / center, 3)
        if rent["jeonse_ratio"] >= 0.8:
            flags.append({"code": "JEONSE_RATIO_HIGH", "severity": "WARN",
                          "message": f"전세 중앙값이 적정가치의 {rent['jeonse_ratio']:.0%}입니다. 매매가와 전세가가 붙어 있어 하락 시 매도·임대 모두 어렵습니다."})
    if pt.name == "빌라" and recent_trade_n < 3:
        flags.append({"code": "VILLA_PRICE_OPACITY", "severity": "WARN",
                      "message": f"빌라 최근 실거래 {recent_trade_n}건 — 시세가 불투명합니다. 같은 동 유사 면적 단가와 현장 시세로 보강하세요."})
    hc = vc.get("liquidity_haircut", 0.0)
    liquidity["type_liquidity_haircut"] = hc
    return Valuation(int(center), int(low), int(high), conf, dispersion, anchors, flags, liquidity,
                     pt.to_dict(), rent)
