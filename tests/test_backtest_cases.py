"""공개 경매 사례 사후검증(백테스트) 회귀 테스트.

실제 fixture(2026타경100172)를 '깨끗한 기준 물건'(임차인·규제·비고 제거)으로 만든 뒤, 판례·보도 사례의
사실관계를 경매레이더 응답 모양으로 덮어써 decide() 를 돌린다. 금액은 판례 원문에 없으면 기준 물건
(감정 1.36억·최저 6,963만) 크기에 맞춘 가정값이다. 판정의 방향을 고정하는 것이 목적이다.

여러 사례는 '경매레이더가 그 함정을 못 잡았다'고 가정한 스트레스 테스트다(독립 재계산이 버티는지).
보고서: https://claude.ai/artifact/NHxeJHE7FhvMTRZM8uF14J
"""
import copy

import pytest

from auction_pipeline.bidsheet import check, korean_won
from auction_pipeline.bundle import CaseBundle
from auction_pipeline.decision import decide
from auction_pipeline.profile import InvestorProfile

from conftest import CASE_DIR, TODAY


def _profile(**kw) -> InvestorProfile:
    p = InvestorProfile(cash_available=20_000_000, cash_stretch=40_000_000, loan_ltv=0.6, target_return=0.0,
                        strategy="단기매도")
    for k, v in kw.items():
        setattr(p, k, v)
    return p


def clean_raw() -> dict:
    r = copy.deepcopy(CaseBundle.load(CASE_DIR).raw)
    r["get_registry_summary"]["registry"] = [
        {"section": "갑구", "entries": [{"rank": "8", "date": "2026-01-26", "right": "임의경매개시결정", "mark": "소멸"}]},
        {"section": "을구", "entries": [{"rank": "3", "date": "2023-03-02", "right": "근저당권설정",
                                         "amount_won": 100_000_000, "mark": "말소기준"}]}]
    tb = r["get_tenant_burden"]
    tb["burden"] = {"verdict": "없음", "extinguish_base_date": "2023-03-02"}
    tb["assumed_amount"] = {"at_min_bid_price": 0, "at_appraisal_price": 0, "opposable_tenant": False,
                            "undeterminable": False, "burden_resolved": False, "senior_jeonse_assumed": None}
    tb["tenants"] = []
    tb["expected_distribution"] = {"tenants": [], "total_assumed_by_buyer": 0}
    tb["tenant_count"] = tb["opposable_count"] = 0
    r["get_court_records"]["sale_spec_remarks"] = []
    r["get_court_records"]["status_survey"] = {"occupancy": [{"relation": "소유자", "tenant_count": 0}]}
    r["get_nearby_risks"]["regulated_areas"] = []
    sc = r["get_safety_check"]["checks"]
    sc["occupancy"] = {"result": "소유자 점유"}
    sc["management_fee"] = {"result": "체납 없음"}
    r["get_building_register"]["violation"] = {"state": "위반 아님"}
    r["get_case"]["appraisal_points"] = {"items": [{"item": "이용상태", "text": "아파트로 이용 중"}]}
    for t in r.values():
        if isinstance(t, dict) and "as_of" in t:
            t["as_of"] = "2026-12-07 10:00"
    return r


def tenants(r, name, move_in, deposit, dividend, unpaid, assumed, **extra):
    t = {"name": name, "occupies": "전부", "deposit": deposit, "move_in_date": move_in, "fixed_date": move_in,
         "opposable": "있음", "occupancy_type": "주거 임차인", **extra}
    tb = r["get_tenant_burden"]
    tb["tenants"] = [t]
    tb["expected_distribution"] = {"tenants": [{"name": name, "deposit": deposit, "opposable": True,
                                                "expected_dividend": dividend, "not_covered_by_dividend": unpaid,
                                                "assumed_by_buyer": assumed}], "total_assumed_by_buyer": assumed}
    tb["assumed_amount"].update(at_min_bid_price=assumed, at_appraisal_price=assumed, opposable_tenant=True,
                                dividend_claimed=True)
    tb["tenant_count"] = tb["opposable_count"] = 1
    r["get_court_records"]["status_survey"] = {"occupancy": [{"relation": "임차인", "tenant_count": 1}]}
    r["get_safety_check"]["checks"]["occupancy"] = {"result": "임차인 점유"}
    return r


def senior_jeonse(r, amount, holder=None):
    r["get_registry_summary"]["registry"][1]["entries"].insert(
        0, {"rank": "2", "date": "2022-06-20", "right": "전세권설정", "amount_won": amount, "mark": "소멸",
            **({"holder": holder} if holder else {})})
    return r


def run(r, **pkw):
    d = decide(CaseBundle("bt", r, None, None), _profile(**pkw), today=TODAY)
    act = [f for f in d.document_risk["findings"] if not f["waived_by"]]
    return d, {f["code"] for f in act if f["severity"] == "KILL"}, {f["code"] for f in act if f["severity"] == "REVIEW"}


def test_clean_base_only_cash_flag():
    d, kills, reviews = run(clean_raw())
    assert d.verdict == "조건부" and not kills and not reviews
    assert d.ceiling["cash_tier"] == "확장"


def test_98da15545_dividend_shortfall_is_assumed():
    """대법원 98다15545: 배당요구한 선순위 임차인도 배당 부족분(판결 2,000만)은 매수인에게 대항."""
    d, kills, _ = run(tenants(clean_raw(), "A", "2022-06-22", 80_000_000, 60_000_000, 20_000_000, 20_000_000))
    assert d.verdict == "패스" and "ASSUMED_BURDEN" in kills


def test_2012taqyeong5005_late_dividend_demand_kills_even_if_radar_says_zero():
    """서울동부 2012타경5005: 종기 뒤 배당요구 → 보증금 전액 인수, 낙찰자 3회 잔금 미납."""
    r = tenants(clean_raw(), "B", "2022-06-22", 80_000_000, 80_000_000, 0, 0, dividend_demand_date="2026-05-10")
    d, kills, reviews = run(r)   # 종기 20260420(fixture)
    assert d.verdict == "패스"
    assert {"DIVIDEND_DEMAND_LATE", "ASSUMED_BURDEN"} <= kills and "RADAR_BURDEN_UNDERSTATED" in reviews
    assert d.rights["burden_scenarios"]["base"]["amount"] == 80_000_000


def test_late_dividend_demand_from_manual_file():
    r = tenants(clean_raw(), "B", "2022-06-22", 80_000_000, 80_000_000, 0, 0)
    r["dividend_demand_manual"] = {"tenants": [{"name": "B", "dividend_demand_date": "20260510"}]}
    _, kills, _ = run(r)
    assert "DIVIDEND_DEMAND_LATE" in kills


def test_unverified_dividend_demand_is_review_not_silent():
    """대법원 2016다248431형: 전액 배당 예상이지만 접수일 미확인 → 조용히 통과시키지 않는다."""
    d, kills, reviews = run(tenants(clean_raw(), "F", "2022-06-22", 60_000_000, 60_000_000, 0, 0))
    assert not kills and "DIVIDEND_DEMAND_UNVERIFIED" in reviews and "TAIL_EXCEEDS_CASH" in reviews
    assert d.verdict == "조건부"


def test_2010ma900_dual_status_residual_recomputed():
    """대법원 2010마900: 전세권으로 배당받고 남은 보증금은 임차인 지위로 대항. 경매레이더 0 판정이어도 재계산."""
    r = senior_jeonse(tenants(clean_raw(), "D", "2022-06-22", 90_000_000, 60_000_000, 30_000_000, 0), 90_000_000, "D")
    d, kills, reviews = run(r)
    assert d.verdict == "패스" and "ASSUMED_BURDEN" in kills and "RADAR_BURDEN_UNDERSTATED" in reviews
    # 같은 사람의 전세금과 임차보증금은 꼬리에서 한 번만
    assert d.rights["burden_scenarios"]["tail"]["amount"] == 90_000_000


def test_2009da40790_senior_jeonse_tail_flagged():
    """대법원 2009다40790: 임차인으로만 배당요구 → 최선순위 전세권 인수.
    리뷰 P0-1(더 나쁜 쪽 원칙): 재계산상 선순위 전세권은 경매레이더 '소멸' 표시여도 KILL. 사람 확인 파일로만 해소."""
    r = senior_jeonse(tenants(clean_raw(), "C", "2022-06-22", 90_000_000, 69_000_000, 0, 0), 90_000_000, "C")
    d, kills, reviews = run(r)
    assert d.verdict == "패스" and "RECOMPUTED_ASSUMED_RIGHT" in kills
    assert {"RIGHT_MARK_DISAGREE", "DIVIDEND_DEMAND_UNVERIFIED"} <= reviews
    # 사람이 원문으로 '소멸'을 확인해 기록하면 KILL 이 풀리고 조건부로 돌아온다
    r["rights_manual"] = {"rights": [{"date": "2022-06-20", "right": "전세권", "conclusion": "소멸",
                                      "basis": "전세권자로서 배당요구", "document": "문건접수내역 2026-03-02"}]}
    d2, kills2, _ = run(r)
    assert "RECOMPUTED_ASSUMED_RIGHT" not in kills2 and d2.verdict == "조건부"


def test_hug_subrogated_fraud_villa_killed():
    """매일경제 2024-10: 감정 1.5억 빌라 226만원 낙찰, 낙찰자가 HUG 대위변제금 상환 의무."""
    r = tenants(clean_raw(), "주택도시보증공사", "2021-03-02", 150_000_000, 0, 150_000_000, 150_000_000)
    d, kills, _ = run(r)
    assert d.verdict == "패스" and "ASSUMED_BURDEN" in kills


def test_small_deposit_deduction_ltv_flips_verdict():
    """한경 밸류업: 방공제로 80% → 35% 수준. 같은 물건도 LTV 35%면 현금 초과로 패스."""
    assert run(clean_raw())[0].verdict == "조건부"
    assert run(clean_raw(), loan_ltv=0.35)[0].verdict == "패스"


@pytest.mark.parametrize("flag,code", [("유치권 신고 있음", "LIEN"), ("법정지상권 성립 여지", "STATUTORY_SUPERFICIES")])
def test_special_rights_killed_for_small_cash_profile(flag, code):
    r = clean_raw()
    r["get_case"]["risk_flags"] = [flag]
    d, kills, _ = run(r)
    assert d.verdict == "패스" and code in kills


# ---------------- 입찰표 검증 게이트 ----------------
def _decision(verdict="조건부", ceiling=88_700_000, min_bid=69_632_000, re_auction=False):
    return {"verdict": verdict, "ceiling": {"ceiling": ceiling}, "open_checks": [],
            "document_risk": {"findings": [{"code": "RE_AUCTION"}] if re_auction else []},
            "meta": {"case_no": "2026타경100172", "court": "서울중앙지방법원", "item_no": 1,
                     "sale_date": "2026-12-15", "min_bid_price": min_bid, "radar_risk_flags": []}}


def test_korean_won():
    assert korean_won(17_296_000_000) == "172억9,600만원"
    assert korean_won(152_300_000) == "1억5,230만원"


def test_bidsheet_extra_zero_blocked():
    """서울남부지법 영등포아트자이(2026-06 보도): 17억2,960만원 → 172억9,600만원."""
    d = _decision(ceiling=1_750_000_000, min_bid=1_504_000_000)
    r = check(d, 17_296_000_000, 150_400_000)
    assert not r["ok"] and any("자릿수" in e for e in r["errors"])
    assert check(d, 1_729_600_000, 150_400_000)["ok"]


def test_bidsheet_over_ceiling_and_short_deposit():
    r = check(_decision(), 90_000_000, 6_000_000)
    assert not r["ok"]
    assert any("실행상한" in e for e in r["errors"]) and any("보증금" in e for e in r["errors"])


def test_bidsheet_re_auction_needs_20pct():
    r = check(_decision(re_auction=True), 80_000_000, 6_963_200)
    assert not r["ok"] and r["deposit_required"] == 13_926_400


def test_bidsheet_pass_verdict_blocked_and_verify_call():
    r = check(_decision(verdict="패스", ceiling=None), 70_000_000, 6_963_200)
    assert not r["ok"]
    assert r["verify"]["tool"] == "check_bid_sheet" and r["verify"]["args"]["bid_amount"] == 70_000_000
