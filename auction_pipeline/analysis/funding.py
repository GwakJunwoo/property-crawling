"""자금계획 + 입찰상한(내가 쓸 수 있는 최대 입찰가) 솔버.

이 값은 '예상낙찰가'가 아니다. 본인 자금·요구수익률·리스크 프리미엄을 만족하는
입찰가의 최댓값이다. 예상낙찰가는 경매레이더 estimate_bid 범위를 받은 그대로 쓰고,
그 범위와 상한을 나란히 비교만 한다.

비용 구조는 경매레이더 get_investment_return 이 낸 항목(취득세 실효세율·명도비·
미납관리비)을 그대로 가져온다. 세율을 우리가 새로 만들지 않는다. 다주택·법인 등으로
세율이 다르면 profile.extras.acq_tax_rate 로 덮어쓰고, 최종 상한은
get_investment_return(bid_amount=상한)으로 다시 불러 검증하도록 지시한다.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace

from ..bundle import CaseBundle
from ..profile import InvestorProfile
from ..ptype import classify
from . import exit_plan
from .document_risk import DocumentRisk
from .valuation import Valuation

RISK_PREMIUM = {"WARN": 0.01, "REVIEW": 0.03}
RISK_PREMIUM_CAP = 0.15
STEP = 1_000  # 입찰가 탐색 단위(원)


@dataclass
class CostModel:
    acq_tax_rate: float
    eviction: int
    mgmt_arrears: int
    assumed_burden: int
    repair: int
    misc_rate: float
    loan_ltv: float
    loan_cap: int | None
    loan_rate: float
    holding_months: int            # 단기매도 보유(잔금~양도): 프로필 보유 + 명도 + 환금성 지연
    exit_value: int
    exit_cost: int
    gain_tax_rate: float = 0.0     # 세무사 agent 가 검증된 인용으로 준 실효세율(있으면 법정 계산 대신 사용)
    appraisal: int = 0
    appraisal_ltv_cap: float = 0.70
    room_deduction: int = 0        # 방공제(소액임차 최우선변제액 × 방 수)
    loan_preapproved: int | None = None
    exit_ctx: exit_plan.ExitContext | None = None
    sources: dict = field(default_factory=dict)

    def loan(self, bid: int) -> int:
        """경락잔금대출 한도 = min(낙찰가×LTV, 감정가×감정가 한도) − 방공제, 은행 사전한도·절대한도로 캡."""
        amt = int(bid * self.loan_ltv)
        if self.appraisal:
            amt = min(amt, int(self.appraisal * self.appraisal_ltv_cap))
        amt = max(amt - self.room_deduction, 0)
        if self.loan_preapproved is not None:
            amt = min(amt, self.loan_preapproved)
        return min(amt, self.loan_cap) if self.loan_cap is not None else amt

    def fixed_costs(self, bid: int) -> dict:
        return {
            "취득세(실효세율)": int(bid * self.acq_tax_rate),
            "명도비": self.eviction,
            "미납관리비": self.mgmt_arrears,
            "인수금액": self.assumed_burden,
            "수리비": self.repair,
            "기타(법무·등기 등)": int(bid * self.misc_rate),
        }

    def costs(self, bid: int) -> dict:
        c = self.fixed_costs(bid)
        c["보유기간 이자"] = int(self.loan(bid) * self.loan_rate * self.holding_months / 12)
        return c

    def total_investment(self, bid: int) -> int:
        return bid + sum(self.costs(bid).values())

    def pre_tax_profit(self, bid: int) -> int:
        """단기매도 기준 세전 차익(손익분기 참고용)."""
        return self.exit_value - self.exit_cost - self.total_investment(bid)

    def exit_options(self, bid: int) -> list[exit_plan.ExitOption]:
        ctx = self.exit_ctx
        if ctx is None:   # 출구 정보 없이 만든 모델(테스트·민감도): 단기매도 + 평면 세율
            ctx = exit_plan.ExitContext(self.exit_value, self.exit_cost / self.exit_value if self.exit_value else 0,
                                        self.loan_rate, self.holding_months, 0, 0, self.holding_months, True, False, False,
                                        gain_tax_override=self.gain_tax_rate, holding_cost_rate_annual=0.0)
        fc = self.fixed_costs(bid)
        deductible = fc["취득세(실효세율)"] + fc["기타(법무·등기 등)"] + fc["인수금액"]
        return exit_plan.evaluate(bid, fc, deductible, self.loan(bid), ctx)

    def best_exit(self, bid: int) -> exit_plan.ExitOption:
        return exit_plan.best(self.exit_options(bid))

    def profit(self, bid: int) -> int:
        """세후 이익(출구 전략 중 최선)."""
        return self.best_exit(bid).after_tax_profit

    def own_cash(self, bid: int) -> int:
        """잔금 시점 최대 필요현금(임대 전). 보유 이자도 현금으로 낸다고 보고 단기매도 보유기간 이자를 포함."""
        return self.total_investment(bid) - self.loan(bid)


@dataclass
class BidCeiling:
    feasible: bool
    ceiling: int | None
    binding: str | None
    break_even_bid: int | None
    required_return: float
    risk_premium: float
    cost_model: CostModel | None
    at_ceiling: dict = field(default_factory=dict)
    vs_estimate: dict = field(default_factory=dict)
    deposit: dict = field(default_factory=dict)
    reasons: list[str] = field(default_factory=list)
    verify: list[dict] = field(default_factory=list)
    sensitivity: list[dict] = field(default_factory=list)
    rights_scenarios: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        cm = self.cost_model
        return {
            "feasible": self.feasible,
            "ceiling": self.ceiling,
            "binding_constraint": self.binding,
            "break_even_bid": self.break_even_bid,
            "required_return": round(self.required_return, 4),
            "risk_premium": round(self.risk_premium, 4),
            "cost_model": None if cm is None else {
                k: (v.__dict__ if k == "exit_ctx" and v is not None else v) for k, v in cm.__dict__.items()
            },
            "min_after_tax_profit": getattr(self, "min_after_tax_profit", None),
            "at_ceiling": self.at_ceiling,
            "vs_estimate": self.vs_estimate,
            "deposit": self.deposit,
            "reasons": self.reasons,
            "verify": self.verify,
            "sensitivity": self.sensitivity,
            "rights_scenarios": self.rights_scenarios,
            "disclaimer": "입찰상한은 본인 조건으로 역산한 최대 입찰가(세후 이익 기준)이며 예상낙찰가가 아닙니다. 낙찰·수익을 보장하지 않습니다.",
        }


def _cost_item(b: CaseBundle, name: str) -> int:
    for c in b.get("get_investment_return", "costs", []) or []:
        if c.get("item") == name:
            return int(c.get("won") or 0)
    return 0


def _region_regulated(b: CaseBundle, p: InvestorProfile) -> tuple[bool, str, bool]:
    return exit_plan.regulated_status(b.case.get("address"), b.raw.get("regulated_manual") or None)


def build_cost_model(b: CaseBundle, p: InvestorProfile, v: Valuation, rights=None,
                     scenario: str = "base", eviction_case: str = "months_base", liquidity: dict | None = None) -> CostModel:
    """rights 가 있으면 인수금액은 권리분석 시나리오에서, 보유기간은 프로필 보유기간 + 명도기간(+환금성 지연)으로 잡는다."""
    sources: dict = {}
    bid_used = b.get("get_investment_return", "bid_used.value")
    tax = _cost_item(b, "취득세")
    if "acq_tax_rate" in p.extras:
        rate = float(p.extras["acq_tax_rate"])
        sources["acq_tax_rate"] = p.extras.get("acq_tax_rate_basis", "profile.extras.acq_tax_rate")
    elif bid_used and tax:
        rate = tax / bid_used
        sources["acq_tax_rate"] = f"경매레이더 get_investment_return 취득세 {tax:,} / 기준입찰가 {bid_used:,} ({b.get('get_investment_return', 'costs.0.note')})"
    else:
        rate = 0.046  # 자료 없을 때 보수적 가정(주택 외 일반 취득세율 수준). 반드시 검증
        sources["acq_tax_rate"] = "기본 보수 가정 4.6% — 검증 필요"
    burden = max(b.get("get_tenant_burden", "assumed_amount.at_min_bid_price") or 0,
                 b.get("get_tenant_burden", "assumed_amount.at_appraisal_price") or 0)
    em = 0
    holding = p.holding_months
    if rights is not None:
        sc = rights.burden_scenarios.get(scenario) or rights.burden_scenarios["base"]
        burden = sc["amount"]
        sources["assumed_burden"] = f"권리분석 시나리오 '{scenario}': {sc['basis']}"
        em = int(rights.eviction.get(eviction_case) or 0)
        holding = p.holding_months + em
        sources["holding_months"] = f"프로필 {p.holding_months}개월 + 명도 {em}개월({eviction_case}, {rights.eviction.get('hardest')})"
    # 환금성이 약하면 매도에 더 오래 걸린다(가정: REVIEW +3개월, WARN +1개월)
    gate = (liquidity or {}).get("gate")
    slow = {"KILL": 6, "REVIEW": 3, "WARN": 1}.get(gate, 0)
    if slow:
        holding += slow
        sources["holding_months"] = sources.get("holding_months", f"프로필 {p.holding_months}개월") + f" + 매도 지연 {slow}개월(환금성 {gate}, 가정)"

    # 매도가: 신뢰도 '높음'이 아니면 가중 25% 분위값(중앙값은 단기매도에 낙관적이다)
    base_value = v.fair_value or 0
    if v.confidence != "높음" and v.low:
        base_value = v.low
        sources["exit_value"] = f"적정가치 신뢰도 '{v.confidence}' → 가중 25% 분위값 사용(보수적)"
    else:
        sources["exit_value"] = "적정가치 가중 중앙값(신뢰도 높음)"
    type_hc = float((v.liquidity or {}).get("type_liquidity_haircut") or 0.0)
    exit_value = int(base_value * (1 - p.value_haircut) * (1 - type_hc))
    if type_hc:
        sources["exit_value"] += f" × 유형 유동성 할인 {type_hc:.0%}({(v.ptype or {}).get('class')})"

    # 대출: 감정가 한도·방공제·은행 사전한도
    pt = classify(b.case.get("property_type"))
    housing = pt.cfg.get("housing") is True or (pt.cfg.get("housing") == "maybe" and bool(b.get("get_tenant_burden", "tenants")))
    sdp = b.get("get_tenant_burden", "assumed_amount.small_deposit_priority") or 0
    room = int(sdp * p.loan_rooms) if (housing and p.loan_room_deduction) else 0
    sources["loan"] = (f"min(낙찰가×{p.loan_ltv:.0%}, 감정가×{p.appraisal_ltv_cap:.0%})"
                       + (f" − 방공제 {room:,}원(최우선변제 {sdp:,}×{p.loan_rooms}, MCI 미가입 가정)" if room else
                          (" (방공제 자료 없음 — 은행 확인)" if housing and p.loan_room_deduction else ""))
                       + (f", 은행 사전한도 {p.loan_preapproved:,}원" if p.loan_preapproved else ""))

    # 출구(단기매도 vs 임대 보유): 세법 규칙은 rules/tax_rules.yaml
    rent = v.rent or {}
    jeonse = rent.get("jeonse_median")
    wd, wr = rent.get("wolse_deposit_median"), rent.get("wolse_rent_median")
    rsrc = "국토부 전월세 중앙값" if (jeonse or wr) else ""
    if not wr and b.get("get_investment_return", "rental_scenario.monthly_rent"):
        wd = b.get("get_investment_return", "rental_scenario.rent_deposit")
        wr = b.get("get_investment_return", "rental_scenario.monthly_rent")
        rsrc = (rsrc + " + " if rsrc else "") + "경매레이더 rental_scenario(월세)"
    regulated, reg_basis, _ = _region_regulated(b, p)
    exit_value_for_tax = exit_value
    one_house = (housing and p.houses_owned == 0 and not regulated
                 and exit_value_for_tax <= exit_plan.tax_rules()["one_house_exemption"]["high_value_threshold"])
    override = float(p.extras["gain_tax_rate"]) if "gain_tax_rate" in p.extras else None
    ctx = exit_plan.ExitContext(
        exit_value=exit_value, exit_cost_rate=p.exit_cost_rate, loan_rate=p.loan_rate,
        short_hold_months=holding, eviction_months=em, lease_up_months=p.lease_up_months,
        max_hold_months=p.max_hold_months, housing=housing, one_house_eligible=one_house,
        allow_rent=p.allow_rent_hold, jeonse=jeonse, wolse_deposit=wd, wolse_rent=wr, rent_source=rsrc,
        tenant_sale_discount=p.tenant_sale_discount, holding_cost_rate_annual=p.holding_cost_rate_annual,
        gain_tax_override=override)
    sources["exit_plan"] = (f"세법: rules/tax_rules.yaml(TaxDoctor 원문 {exit_plan.tax_rules()['checked_on']})"
                            + (f" · 세무사 agent 실효세율 {override:.0%}" if override is not None else "")
                            + f" · 조정대상지역 {'예' if regulated else '아니오'}({reg_basis})"
                            + f" · 1세대1주택 비과세 가능 {'예' if one_house else '아니오'}(2년 보유 시)"
                            + f" · 임대 근거: {rsrc or '없음(임대 출구 계산 안 함)'}")
    return CostModel(
        acq_tax_rate=rate,
        eviction=_cost_item(b, "명도비"),
        mgmt_arrears=_cost_item(b, "미납관리비"),
        assumed_burden=int(burden),
        repair=p.repair_cost,
        misc_rate=p.misc_cost_rate,
        loan_ltv=p.loan_ltv,
        loan_cap=p.loan_cap,
        loan_rate=p.loan_rate,
        holding_months=holding,
        exit_value=exit_value,
        exit_cost=int(exit_value * p.exit_cost_rate),
        gain_tax_rate=float(p.extras.get("gain_tax_rate", 0.0)),
        appraisal=int(b.case.get("appraisal_price") or 0),
        appraisal_ltv_cap=p.appraisal_ltv_cap,
        room_deduction=room,
        loan_preapproved=p.loan_preapproved,
        exit_ctx=ctx,
        sources={**sources, "gain_tax_rate": p.extras.get("gain_tax_rate_basis", "법정 세율 계산(rules/tax_rules.yaml)")},
    )


def risk_premium(dr: DocumentRisk) -> float:
    prem = sum(RISK_PREMIUM.get(f.severity, 0.0) for f in dr.findings if not f.waived_by)
    return min(prem, RISK_PREMIUM_CAP)


def _max_bid(lo: int, hi: int, ok) -> int | None:
    """ok(bid) 가 단조(작을수록 참)일 때 ok 를 만족하는 최대 bid (STEP 단위 내림)."""
    lo = (lo + STEP - 1) // STEP * STEP
    hi = hi // STEP * STEP
    if lo > hi or not ok(lo):
        return None
    while hi - lo > STEP:
        mid = (lo + hi) // 2 // STEP * STEP
        if ok(mid):
            lo = mid
        else:
            hi = mid
    return hi if ok(hi) else lo


SCENARIOS = (("base", "months_base", "기본: 경매레이더 인수액 · 기본 명도기간"),
             ("base", "months_pessimistic", "명도 지연: 기본 인수액 · 비관 명도기간"),
             ("undertaking_fails", "months_pessimistic", "확약 실패: 미배당 보증금 인수 · 비관 명도기간"),
             ("tail", "months_pessimistic", "꼬리: 대항력 보증금 전액+선순위 권리 인수 · 비관 명도기간"))


def rights_scenarios(b: CaseBundle, p: InvestorProfile, v: Valuation, rights, liquidity: dict | None = None) -> list[dict]:
    """권리분석 시나리오별 '손실 없는(세후 차익 ≥ 0) 최대 입찰가'와 최저가 기준 필요현금.

    입찰가를 권리 리스크와 직접 연결하는 표: 확약이 깨지거나 명도가 늦어져도 손실이 없으려면
    얼마 이하로 써야 하는지 보여준다(요구수익률 0, 현금 제약은 따로 표시)."""
    min_bid = b.case.get("min_bid_price") or 0
    out = []
    for sc, em, label in SCENARIOS:
        if not rights.burden_scenarios.get(sc):
            continue
        cm = build_cost_model(b, p, v, rights, sc, em, liquidity)
        upper = max(cm.exit_value * 2, min_bid * 2, STEP * 2)
        nl = _max_bid(STEP, upper, lambda x: cm.profit(x) >= 0)
        out.append({"scenario": sc, "eviction": em, "label": label,
                    "assumed_burden": cm.assumed_burden, "holding_months": cm.holding_months,
                    "no_loss_ceiling": nl,
                    "no_loss_vs_min_bid": None if nl is None else nl - min_bid,
                    "own_cash_at_min_bid": cm.own_cash(min_bid) if min_bid else None,
                    "cash_ok_at_min_bid": (cm.own_cash(min_bid) <= p.cash_available) if min_bid else None})
    return out


def solve(b: CaseBundle, p: InvestorProfile, v: Valuation, dr: DocumentRisk,
          extra_premium: float = 0.0, with_sensitivity: bool = True, rights=None) -> BidCeiling:
    bc = _solve(b, p, v, dr, extra_premium, rights)
    if rights is not None and v.fair_value:
        bc.rights_scenarios = rights_scenarios(b, p, v, rights, getattr(dr, "liquidity", None))
    if with_sensitivity:
        grid = []
        for cash in sorted({p.cash_available, *(p.tier_bounds() or (20_000_000, 30_000_000, 50_000_000))}):
            for ltv in (0.4, 0.5, 0.6, 0.7, 0.8):
                r = _solve(b, replace(p, cash_available=cash, loan_ltv=ltv), v, dr, extra_premium, rights)
                grid.append({"cash": cash, "ltv": ltv, "ceiling": r.ceiling, "binding": r.binding,
                             "own_cash_at_min_bid": r.cost_model.own_cash(b.case.get("min_bid_price") or 0) if r.cost_model else None})
        bc.sensitivity = grid
    return bc


def _solve(b: CaseBundle, p: InvestorProfile, v: Valuation, dr: DocumentRisk,
           extra_premium: float = 0.0, rights=None) -> BidCeiling:
    """extra_premium: 리스크 관리자 agent 가 근거와 함께 요구한 추가 수익률(0~0.10)."""
    min_bid = b.case.get("min_bid_price")
    if not min_bid or not v.fair_value:
        return BidCeiling(False, None, None, None, p.target_return, 0.0, None,
                          reasons=["최저가 또는 적정가치가 없어 상한을 계산할 수 없습니다."])
    cm = build_cost_model(b, p, v, rights, liquidity=getattr(dr, "liquidity", None))
    prem = min(risk_premium(dr) + max(0.0, min(extra_premium, 0.10)), RISK_PREMIUM_CAP + 0.10)
    req = p.target_return + prem
    floor = p.min_after_tax_profit

    def ret_ok(bid: int) -> bool:
        # 세후 이익 ≥ max(최소 세후 이익, (목표+리스크 프리미엄) × 총투자)
        return cm.profit(bid) >= max(floor, req * cm.total_investment(bid))

    def cash_ok(bid: int) -> bool:
        return cm.own_cash(bid) <= p.cash_available

    # 입찰보증금: 기본 최저가 10%, 재매각/특별매각조건이면 20% 가정
    special = any(f.code in ("RE_AUCTION", "SPECIAL_SALE_CONDITION") for f in dr.findings)
    dep_rate = 0.20 if special else 0.10
    deposit = {"rate": dep_rate, "amount": int(min_bid * dep_rate),
               "basis": "재매각·특별매각조건 → 20% 가정(명세서로 확인)" if special else "일반 10%(명세서로 확인)"}

    upper = max(cm.exit_value * 2, min_bid * 2)
    be = _max_bid(STEP, upper, lambda x: cm.profit(x) >= 0)
    c_ret = _max_bid(min_bid, upper, ret_ok)
    c_cash = _max_bid(min_bid, upper, cash_ok)

    reasons = []
    if deposit["amount"] > p.cash_available:
        reasons.append(f"입찰보증금 {deposit['amount']:,}원이 가용현금 {p.cash_available:,}원보다 큽니다.")
    if c_ret is None:
        reasons.append(f"최저가 {min_bid:,}원에서도 세후 이익 기준(최소 {floor:,}원, 요구수익률 {req:.1%} = 목표 {p.target_return:.0%} + 리스크 프리미엄 {prem:.0%})을 못 맞춥니다"
                       f"(최저가 세후 이익 {cm.profit(min_bid):,}원, 최선 출구 '{cm.best_exit(min_bid).name}').")
    if c_cash is None:
        reasons.append(f"최저가 {min_bid:,}원에서도 필요 현금 {cm.own_cash(min_bid):,}원이 가용현금 {p.cash_available:,}원을 넘습니다.")

    if reasons:
        return BidCeiling(False, None, None, be, req, prem, cm, deposit=deposit, reasons=reasons)

    ceiling = min(c_ret, c_cash)
    binding = "요구수익률" if c_ret <= c_cash else "가용현금"
    opts = cm.exit_options(ceiling)
    bx = exit_plan.best(opts)
    at = {
        "bid": ceiling,
        "costs": cm.costs(ceiling),
        "total_investment": cm.total_investment(ceiling),
        "loan": cm.loan(ceiling),
        "own_cash": cm.own_cash(ceiling),
        "exit_value": cm.exit_value,
        "pre_tax_profit_short": cm.pre_tax_profit(ceiling),
        "profit": bx.after_tax_profit,
        "return": round(bx.after_tax_profit / cm.total_investment(ceiling), 4),
        "best_exit": bx.name,
        "exit_options": [o.to_dict() for o in opts],
    }
    lo = b.get("estimate_bid", "expected_range.low")
    hi = b.get("estimate_bid", "expected_range.high")
    if lo and hi:
        pos = "below_range" if ceiling < lo else "above_range" if ceiling > hi else "in_range"
        text = {
            "below_range": "내 상한이 경매레이더 예상 범위 하단보다 낮음 → 이번 회차 낙찰 가능성 낮음. 유찰 후 다음 회차 재검토 후보",
            "in_range": "내 상한이 경매레이더 예상 범위 안 → 경쟁 가능 구간. 상한을 넘겨 쓰지 않는 것이 원칙",
            "above_range": "내 상한이 경매레이더 예상 범위 상단보다 높음 → 상한까지 쓸 필요는 없을 수 있음(입찰가는 본인 결정)",
        }[pos]
        vs = {"position": pos, "text": text, "estimate_range": b.get("estimate_bid", "expected_range.text"),
              "expected_bidders": b.get("estimate_bid", "expected_bidders.text")}
    else:
        vs = {"position": "no_estimate", "text": "경매레이더 예상 범위 없음(특수물건 또는 미수집)"}

    verify = [{"tool": "get_investment_return", "args": {"case_no": b.case_no, "court": b.case.get("court"),
               "item_no": b.case.get("item_no"), "bid_amount": ceiling},
               "why": "상한 가격에서 취득세 구간·대출·비용을 경매레이더 계산으로 재확인"}]
    bc = BidCeiling(True, ceiling, binding, be, req, prem, cm, at, vs, deposit, [], verify)
    bc.min_after_tax_profit = floor
    return bc
