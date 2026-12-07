"""출구 전략 비교: 단기매도 vs 전세·월세 보유 후 매도(최대 25개월 ≈ 2.1년).

사용자 결정(2026-12-07): 기본은 단기매도. 다만 전세·월세를 놓고 보유하는 편이 세후로 우월하면
최대 2.1년까지 보유할 수 있다. 그래서 입찰가마다 아래 출구를 모두 계산하고 세후 이익이 가장 큰 것을 고른다.

  - 단기매도: 명도 후 바로 매도(보유 = 프로필 보유 + 명도 + 환금성 지연)
  - 전세 후 매도: 명도·임차인 구하기 뒤 전세 보증금으로 대출 상환, 13개월(1~2년 세율) 또는 25개월(2년+)에 임차인 낀 채 매도
  - 월세 후 매도: 보증금으로 대출 일부 상환, 월세 수입, 같은 두 시점에 매도

세금은 rules/tax_rules.yaml(TaxDoctor 원문 확인)을 그대로 쓴다.
  - 양도차익 = 매도가 - (낙찰가 + 취득세 + 법무·등기 + 인수 보증금 + 매도 중개보수). 명도비·관리비·이자·보유비는 필요경비 아님(보수적).
  - 보유 1년 미만·1~2년은 단기세율(주택 70%/60%, 주택 외 50%/40%)과 기본세율 중 큰 것, 2년 이상은 기본세율.
  - 1세대1주택 비과세: 무주택에서 이 집 하나를 사고(houses_owned=0) 2년 이상 보유, 취득 당시 비조정지역, 매도가 12억 이하.
    조정대상지역이면 2년 거주가 필요해 임대 보유로는 비과세가 안 된다.
  - 지방소득세 = 국세의 10%.
임대료·전세가는 국토부 전월세(자체 수집) 중앙값, 없으면 경매레이더 rental_scenario. 근거가 없으면 그 출구는 계산하지 않는다.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import yaml

TAX_RULES = Path(__file__).resolve().parent.parent / "rules" / "tax_rules.yaml"


@lru_cache(maxsize=1)
def tax_rules() -> dict:
    return yaml.safe_load(TAX_RULES.read_text(encoding="utf-8"))


def regulated_status(address: str | None, manual: dict | None = None) -> tuple[bool, str, bool]:
    """(조정대상지역 여부, 근거, 확인됨 여부). 모르면 보수적으로 지정 취급."""
    if manual and manual.get("designated") is not None:
        return bool(manual["designated"]), f"사람 확인: {manual.get('basis', '')}", True
    ra = tax_rules()["regulated_areas"]
    addr = (address or "").strip()
    for k, v in (ra.get("verified_examples") or {}).items():
        if k in addr:
            return bool(v["designated"]), v["basis"], True
    if any(addr.startswith(x) for x in ra.get("designated_prefixes", [])):
        return True, f"서울 전역 지정(규칙표 {ra['as_of']})", True
    if any(addr.startswith(x) for x in ra.get("not_designated_prefixes", [])):
        return False, f"지방 광역시·도 해제(규칙표 {ra['as_of']})", True
    return True, "규칙표에 없음 → 보수적으로 조정대상지역 취급", False


def _progressive(base: float) -> float:
    """기본세율. 표는 [구간 상한, 구간 시작까지의 누적세액, 구간 세율]."""
    rows = tax_rules()["progressive"]
    lo = 0
    for cap, fixed, rate in rows:
        if cap is None or base <= cap:
            return fixed + (base - lo) * rate
        lo = cap
    return 0.0


def gain_tax(gain: float, holding_months: int, housing: bool, one_house_exempt: bool,
             flat_override: float | None = None) -> dict:
    """양도소득세 + 지방소득세. flat_override 는 세무사 agent 가 검증된 인용으로 준 실효세율(차익 대비)."""
    tr = tax_rules()
    if gain <= 0:
        return {"tax": 0, "basis": "차익 없음"}
    if one_house_exempt:
        return {"tax": 0, "basis": "1세대1주택 비과세(2년 보유·비조정·12억 이하)"}
    if flat_override is not None:
        return {"tax": int(gain * flat_override), "basis": f"세무사 agent 실효세율 {flat_override:.0%}"}
    base = max(gain - tr["basic_deduction"], 0)
    prog = _progressive(base)
    kind = "housing" if housing else "non_housing"
    if holding_months < 12:
        short = base * tr["short_rates"][kind]["lt12"]
        nat, why = max(short, prog), f"보유 {holding_months}개월(1년 미만) {'주택' if housing else '주택 외'} {tr['short_rates'][kind]['lt12']:.0%}"
    elif holding_months < 24:
        short = base * tr["short_rates"][kind]["lt24"]
        nat, why = max(short, prog), f"보유 {holding_months}개월(1~2년) {'주택' if housing else '주택 외'} {tr['short_rates'][kind]['lt24']:.0%}"
    else:
        nat, why = prog, f"보유 {holding_months}개월(2년 이상) 기본세율"
    total = nat * (1 + tr["local_income_tax_ratio"])
    return {"tax": int(total), "basis": f"{why} + 지방소득세 10%, 기본공제 {tr['basic_deduction']:,}원"}


@dataclass
class ExitContext:
    """입찰가와 무관한 출구 조건(입찰가마다 다시 만들지 않는다)."""
    exit_value: int                 # 보수적 매도가(임차인 없는 상태)
    exit_cost_rate: float
    loan_rate: float
    short_hold_months: int          # 단기매도 보유(잔금~양도)
    eviction_months: int
    lease_up_months: int
    max_hold_months: int
    housing: bool
    one_house_eligible: bool        # 무주택→1주택·비조정·12억 이하(보유기간 제외 요건)
    allow_rent: bool
    jeonse: int | None = None
    wolse_deposit: int | None = None
    wolse_rent: int | None = None
    rent_source: str = ""
    tenant_sale_discount: float = 0.03
    holding_cost_rate_annual: float = 0.002
    prepay_fee_rate: float = 0.012
    lease_fee_rate: float = 0.004
    gain_tax_override: float | None = None
    notes: list[str] = field(default_factory=list)


@dataclass
class ExitOption:
    name: str
    holding_months: int
    feasible: bool
    pre_tax_profit: int = 0
    taxable_gain: int = 0
    tax: int = 0
    after_tax_profit: int = 0
    rent_income: int = 0
    interest: int = 0
    cash_released: int = 0
    tax_basis: str = ""
    why_not: str = ""

    def to_dict(self) -> dict:
        return self.__dict__.copy()


def evaluate(bid: int, fixed_costs: dict, deductible_extra: int, loan: int, ctx: ExitContext) -> list[ExitOption]:
    """fixed_costs: 입찰가 기준 비용(이자 제외) 항목. deductible_extra: 취득세+법무·등기+인수 보증금(필요경비)."""
    base_cost = bid + sum(fixed_costs.values())
    out: list[ExitOption] = []

    def finish(o: ExitOption, sale: int, interest: int, extra: int, rent: int) -> ExitOption:
        exit_cost = int(sale * ctx.exit_cost_rate)
        hold = int(ctx.exit_value * ctx.holding_cost_rate_annual * o.holding_months / 12)
        o.interest = interest
        o.rent_income = rent
        o.pre_tax_profit = int(sale - exit_cost - base_cost - interest - hold - extra + rent)
        o.taxable_gain = int(sale - exit_cost - bid - deductible_extra)
        exempt = ctx.one_house_eligible and o.holding_months >= tax_rules()["one_house_exemption"]["min_holding_months"]
        t = gain_tax(o.taxable_gain, o.holding_months, ctx.housing, exempt, ctx.gain_tax_override)
        o.tax, o.tax_basis = t["tax"], t["basis"]
        o.after_tax_profit = o.pre_tax_profit - o.tax
        return o

    # 1) 단기매도
    h = ctx.short_hold_months
    out.append(finish(ExitOption("단기매도", h, True), ctx.exit_value, int(loan * ctx.loan_rate * h / 12), 0, 0))
    if not ctx.allow_rent or not ctx.housing:
        return out

    t_lease = ctx.eviction_months + ctx.lease_up_months   # 임대 시작 시점(잔금 기준 개월)
    sale_tenanted = int(ctx.exit_value * (1 - ctx.tenant_sale_discount))
    for H in sorted({13, ctx.max_hold_months}):
        if H > ctx.max_hold_months or H <= t_lease:
            continue
        # 2) 전세 후 매도: 전세금으로 대출 전액 상환이 전제(선순위 대출 있는 전세는 임차인이 받지 않는다)
        if ctx.jeonse:
            o = ExitOption(f"전세 후 {H}개월 매도", H, True)
            if ctx.jeonse < loan:
                o.feasible, o.why_not = False, f"전세 {ctx.jeonse:,}원 < 대출 {loan:,}원 — 대출 상환 불가"
                out.append(o)
            else:
                interest = int(loan * ctx.loan_rate * t_lease / 12)
                extra = int(loan * ctx.prepay_fee_rate) + int(ctx.jeonse * ctx.lease_fee_rate)
                o.cash_released = ctx.jeonse - loan
                out.append(finish(o, sale_tenanted, interest, extra, 0))
        # 3) 월세 후 매도: 보증금으로 대출 일부 상환
        if ctx.wolse_rent:
            o = ExitOption(f"월세 후 {H}개월 매도", H, True)
            dep = ctx.wolse_deposit or 0
            repay = min(dep, loan)
            rest = loan - repay
            interest = int(loan * ctx.loan_rate * t_lease / 12 + rest * ctx.loan_rate * (H - t_lease) / 12)
            extra = int(repay * ctx.prepay_fee_rate) + int((dep + ctx.wolse_rent * 100) * ctx.lease_fee_rate)
            o.cash_released = max(dep - loan, 0)
            out.append(finish(o, sale_tenanted, interest, extra, int(ctx.wolse_rent * (H - t_lease))))
    return out


def best(options: list[ExitOption]) -> ExitOption:
    ok = [o for o in options if o.feasible]
    return max(ok, key=lambda o: o.after_tax_profit)
