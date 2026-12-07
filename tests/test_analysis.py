import json

import pytest
from conftest import FIX, TODAY

from auction_pipeline.analysis import document_risk, funding, location, valuation
from auction_pipeline.analysis.funding import STEP
from auction_pipeline.bundle import CaseBundle
from auction_pipeline.profile import InvestorProfile
from auction_pipeline.screen import screen


# ---------------------------------------------------------------- bundle
def test_bundle_loads_all_case_tools(bundle):
    assert bundle.case_no == "2026타경100172"
    assert bundle.missing_tools() == []
    assert bundle.get("estimate_bid", "expected_range.low") == 80240000
    assert bundle.get("get_market_value", "comparable_trades.0.price") == 126500000
    assert bundle.get("nope", "a.b") is None


def test_reconcile_clean_then_detects_crawler_mismatch(mutable_bundle):
    assert mutable_bundle.reconcile() == []
    mutable_bundle.crawler = {"min_bid_price": 87040000, "sale_date": "2026-12-15"}
    issues = mutable_bundle.reconcile()
    assert [i["field"] for i in issues] == ["min_bid_price"]
    assert issues[0]["values"]["court_crawler"] == 87040000


# ---------------------------------------------------------------- valuation
def test_weighted_quantile():
    assert valuation.weighted_quantile([1, 2, 3], [1, 1, 1], 0.5) == 2
    assert valuation.weighted_quantile([1, 2, 3], [10, 1, 1], 0.5) == 1


def test_valuation_prefers_recent_evidence_over_appraisal(bundle):
    v = valuation.analyze(bundle, TODAY)
    # 최근 실거래(1.127억)·추정시세(1.1435억)가 지배하고 감정가(1.36억)·4년 전 거래는 밀린다
    assert 112_730_000 <= v.fair_value <= 114_350_000
    assert v.confidence == "보통"  # 최근 실거래 3건뿐 → '높음' 금지
    codes = {f["code"] for f in v.flags}
    assert {"APPRAISAL_ABOVE_MARKET", "RETURN_CALC_BASIS_INFLATED", "MICRO_UNIT_LIQUIDITY", "THIN_RECENT_TRADES"} <= codes


def test_valuation_rejects_unsourced_extra_anchor(bundle):
    v = valuation.analyze(bundle, TODAY, [{"name": "x", "value": 200_000_000, "traded_month": "2026-11"}])
    assert any(f["code"] == "EXTRA_ANCHOR_REJECTED" for f in v.flags)
    assert not any(a.name.startswith("[중개사]") for a in v.anchors)


def test_liquidity_never_becomes_price_anchor(bundle):
    v = valuation.analyze(bundle, TODAY)
    assert not any("낙찰" in a.name for a in v.anchors)
    assert v.liquidity["similar_sold_n"] == 8


# ---------------------------------------------------------------- location
def test_location_score_and_motel_penalty(bundle):
    r = location.analyze(bundle, "임대")
    assert 0 <= r.score <= 100
    assert r.penalties and all("모텔" in p["kind"] or "여관" in p["kind"] for p in r.penalties)
    family = location.analyze(bundle, "실거주")
    # 실거주는 숙박업소 감점 가중치가 더 크다
    assert sum(p["points"] for p in family.penalties) > sum(p["points"] for p in r.penalties)
    assert "토지거래허가구역" in r.regime["regulated_areas"]


def test_location_missing_data(bundle):
    b = CaseBundle("x", {k: v for k, v in bundle.raw.items() if k != "get_location"})
    assert location.analyze(b).score is None


# ---------------------------------------------------------------- document risk
def test_fixture_risk_is_review_not_kill(bundle, profile):
    dr = document_risk.analyze(bundle, profile, TODAY)
    codes = {f.code for f in dr.findings}
    assert dr.worst == "REVIEW"
    assert "BURDEN_RESOLVED_BY_UNDERTAKING" in codes  # LH 대항력 임차인 + 확약서
    assert "LAND_PERMIT_ZONE" in codes
    assert {"MGMT_FEE_UNKNOWN", "OCCUPANCY_UNKNOWN", "BUILDING_VIOLATION_UNKNOWN"} <= codes
    f = next(f for f in dr.findings if f.code == "BURDEN_RESOLVED_BY_UNDERTAKING")
    assert "46,441,940" in f.detail and "명세서 기재: 있음" in f.detail


def test_assumed_burden_over_limit_kills(mutable_bundle, profile):
    mutable_bundle.raw["get_tenant_burden"]["assumed_amount"]["at_min_bid_price"] = 30_000_000
    mutable_bundle.raw["get_tenant_burden"]["assumed_amount"]["burden_resolved"] = False
    dr = document_risk.analyze(mutable_bundle, profile, TODAY)
    assert dr.worst == "KILL"
    lenient = InvestorProfile(max_assumed_burden=50_000_000)
    dr2 = document_risk.analyze(mutable_bundle, lenient, TODAY)
    assert next(f for f in dr2.findings if f.code == "ASSUMED_BURDEN").severity == "WARN"


def test_unexplained_flag_is_never_dropped(mutable_bundle, profile):
    mutable_bundle.raw["get_case"]["risk_flags"] = ["처음 보는 이상한 위험 표시"]
    dr = document_risk.analyze(mutable_bundle, profile, TODAY)
    assert any(f.code == "UNEXPLAINED_FLAG" for f in dr.findings)


def test_share_sale_waivable_only_by_profile(mutable_bundle):
    mutable_bundle.raw["get_case"]["risk_flags"] = ["지분 매각"]
    assert document_risk.analyze(mutable_bundle, InvestorProfile(), TODAY).worst == "KILL"
    dr = document_risk.analyze(mutable_bundle, InvestorProfile(allow_share_sale=True), TODAY)
    assert next(f for f in dr.findings if f.code == "SHARE_SALE").waived_by


def test_sale_date_passed_and_stale(bundle, profile):
    from datetime import date
    dr = document_risk.analyze(bundle, profile, date(2026, 12, 20))
    codes = {f.code for f in dr.findings}
    assert {"SALE_DATE_PASSED", "DATA_STALE"} <= codes


def test_screen_kills_jeonse_fraud_style_villas():
    data = json.loads((FIX / "search_mixed.json").read_text(encoding="utf-8"))
    rows = {r["case_no"]: r for r in screen(data, InvestorProfile())}
    assert rows["2024타경61871"]["screen"] == "탈락"   # 인수 2.8억 + 선순위 전세권
    assert rows["2024타경84034"]["screen"] == "탈락"   # 인수 2.4억
    assert rows["2023타경2977"]["screen"] == "탈락"    # 대항력 판별 불가
    assert rows["2026타경5653"]["screen"] == "정밀분석"


# ---------------------------------------------------------------- funding
def _solve(bundle, profile, **kw):
    v = valuation.analyze(bundle, TODAY)
    dr = document_risk.analyze(bundle, profile, TODAY)
    return funding.solve(bundle, profile, v, dr, **kw), v, dr


def test_ceiling_is_the_max_bid_satisfying_constraints(bundle, profile):
    bc, v, dr = _solve(bundle, profile)
    assert bc.feasible
    cm = bc.cost_model
    c = bc.ceiling
    assert c >= bundle.case["min_bid_price"]
    ok = lambda x: cm.profit(x) >= bc.required_return * cm.total_investment(x) and cm.own_cash(x) <= profile.cash_available
    assert ok(c) and not ok(c + STEP)
    # 비용 구조는 경매레이더 응답에서 왔다
    assert abs(cm.acq_tax_rate - 765952 / 69632000) < 1e-9
    assert cm.eviction == 466560


def test_ceiling_binding_switches_with_cash(bundle):
    rich, _, _ = _solve(bundle, InvestorProfile(cash_available=10**10))
    poor, _, _ = _solve(bundle, InvestorProfile(cash_available=48_000_000))
    assert rich.binding == "요구수익률"
    assert poor.binding == "가용현금"
    assert poor.ceiling < rich.ceiling


def test_infeasible_when_cash_too_small(bundle):
    bc, _, _ = _solve(bundle, InvestorProfile(cash_available=5_000_000))
    assert not bc.feasible and bc.reasons


def test_risk_premium_lowers_ceiling(bundle):
    p = InvestorProfile(cash_available=10**10)
    base, _, _ = _solve(bundle, p)
    stressed, _, _ = _solve(bundle, p, extra_premium=0.05)
    assert stressed.ceiling < base.ceiling
    assert stressed.required_return == pytest.approx(base.required_return + 0.05)


def test_gain_tax_lowers_ceiling(bundle):
    """세무사 agent 실효세율 덮어쓰기: 세율이 높을수록 세후 상한이 낮다(또는 불성립)."""
    low, _, _ = _solve(bundle, InvestorProfile(cash_available=10**10, extras={"gain_tax_rate": 0.20}))
    high, _, _ = _solve(bundle, InvestorProfile(cash_available=10**10, extras={"gain_tax_rate": 0.77}))
    assert low.feasible and (not high.feasible or high.ceiling < low.ceiling)


def test_statutory_tax_always_in_official_ceiling(bundle):
    """리뷰 P0-4: 공식 상한은 세후. 서울(조정대상지역) 주택 단기매도는 70%+지방세 10%로 계산된다."""
    bc, _, _ = _solve(bundle, InvestorProfile(cash_available=10**10, allow_rent_hold=False))
    short = bc.at_ceiling["exit_options"][0]
    assert short["name"] == "단기매도" and short["tax"] > 0 and "지방소득세" in short["tax_basis"]
    assert bc.at_ceiling["profit"] >= 3_000_000   # 최소 세후 이익 기본값
    assert bc.at_ceiling["profit"] < bc.at_ceiling["pre_tax_profit_short"]


def test_position_vs_estimate_range(bundle, profile):
    bc, _, _ = _solve(bundle, profile)
    lo, hi = 80240000, 96560000
    expect = "below_range" if bc.ceiling < lo else "above_range" if bc.ceiling > hi else "in_range"
    assert bc.vs_estimate["position"] == expect
    assert bc.verify[0]["args"]["bid_amount"] == bc.ceiling


def test_complex_ownership_rules(mutable_bundle, profile):
    reg = mutable_bundle.raw["get_registry_summary"]["registry"]
    reg[0]["entries"].append({"date": "2022-01-01", "right": "소유권이전청구권가등기", "mark": "인수"})
    reg[0]["entries"].append({"date": "2024-01-01", "right": "가처분", "mark": "소멸"})
    mutable_bundle.raw["get_court_records"]["sale_spec_remarks"].append({"text": "대지권미등기이며 토지별도등기 있음. 제시외 건물 매각 제외"})
    dr = document_risk.analyze(mutable_bundle, profile, TODAY)
    codes = {f.code for f in dr.findings}
    assert {"PROVISIONAL_REGISTRATION", "INJUNCTION_REGISTRATION", "LAND_RIGHT_UNREGISTERED",
            "SEPARATE_LAND_REGISTRY", "PARTIAL_OBJECT_SALE", "REGISTRY_ASSUMED_RIGHT"} <= codes
    assert dr.worst == "KILL"  # 인수 표시된 가등기


def test_non_opposable_occupant_flagged(mutable_bundle, profile):
    mutable_bundle.raw["get_tenant_burden"]["tenants"].append({"name": "김O진", "move_in_date": "2025-12-26", "opposable": "없음"})
    dr = document_risk.analyze(mutable_bundle, profile, TODAY)
    assert any(f.code == "NON_OPPOSABLE_OCCUPANT" for f in dr.findings)


def test_rights_independent_recheck_flags_disagreements(mutable_bundle):
    from auction_pipeline.analysis import rights
    raw = mutable_bundle.raw
    t = raw["get_tenant_burden"]["tenants"][0]
    t["opposable"] = "있음"
    t["move_in_date"] = "2099-01-01"  # 말소기준보다 늦은 전입인데 레이더는 '있음'
    raw["get_registry_summary"]["baseline"]["date"] = "1999-01-01"  # 등기와 다른 말소기준
    r = rights.analyze(mutable_bundle)
    codes = {i["code"] for i in r.issues}
    assert "BASELINE_MISMATCH" in codes
    assert "OPPOSABILITY_DISAGREE" in codes
