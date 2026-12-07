"""전체 리뷰(2026-12-07)에서 재현한 버그 B1~B6 회귀 테스트.

리뷰 문서: https://claude.ai/artifact/RagoZHwrkScNAeY1sqqQrQ
fixture 는 2026타경501442(청라 오피스텔). 확약 해소를 끄고 경매레이더 표시를 조금씩 틀리게 바꿔
'더 나쁜 쪽' 원칙이 버티는지 본다.
"""
import copy

from auction_pipeline.analysis import rights
from auction_pipeline.analysis.exit_plan import gain_tax, regulated_status
from auction_pipeline.bundle import CaseBundle

from conftest import FIX

B501442 = FIX / "case_2026_501442"


def _unresolved():
    b = CaseBundle.load(B501442)
    raw = copy.deepcopy(b.raw)
    tb = raw["get_tenant_burden"]
    tb["assumed_amount"]["burden_resolved"] = False
    tb["expected_distribution"]["tenants"][0]["waived_by_undertaking"] = 0
    return b, raw


def _run(b, raw):
    return rights.analyze(CaseBundle(b.case_key, raw, None, b.root))


def test_b1_radar_says_not_opposable_but_recompute_says_opposable():
    """B1: 경매레이더가 대항력 '없음'으로 잘못 표시해도 꼬리에 보증금 1억 700만원이 들어간다."""
    b, raw = _unresolved()
    raw["get_tenant_burden"]["tenants"][0]["opposable"] = "없음"
    r = _run(b, raw)
    assert r.burden_scenarios["tail"]["amount"] >= 107_000_000
    assert r.burden_scenarios["base"]["amount"] >= 61_126_632     # 미배당액도 기본 인수액에
    assert {"OPPOSABILITY_DISAGREE", "RADAR_BURDEN_UNDERSTATED"} <= {i["code"] for i in r.issues}


def test_b2_masked_name_mismatch_still_matches_or_assumes_full():
    b, raw = _unresolved()
    raw["get_tenant_burden"]["expected_distribution"]["tenants"][0]["name"] = "성○경"   # 다른 가림 문자
    r = _run(b, raw)
    assert r.burden_scenarios["base"]["amount"] == 61_126_632       # 마스킹 허용 매칭
    raw["get_tenant_burden"]["expected_distribution"]["tenants"][0].update(name="김O수", deposit=1)
    r2 = _run(b, raw)
    assert r2.burden_scenarios["base"]["amount"] == 107_000_000      # 매칭 실패 → 보증금 전액
    assert "DISTRIBUTION_UNMATCHED" in {i["code"] for i in r2.issues}


def test_b3_radar_dividend_claim_date_is_used():
    b, raw = _unresolved()
    raw["get_tenant_burden"]["tenants"][0]["dividend_claim_date"] = "2026-05-30"    # 종기 2026-04-27 뒤
    r = _run(b, raw)
    assert "DIVIDEND_DEMAND_LATE" in {i["code"] for i in r.issues}
    assert r.burden_scenarios["base"]["amount"] == 107_000_000


def test_b5_baseline_date_format_is_not_a_mismatch():
    b, raw = _unresolved()
    raw["get_registry_summary"]["baseline"]["date"] = "2022.08.26"
    r = _run(b, raw)
    assert r.baseline_agree and "BASELINE_MISMATCH" not in {i["code"] for i in r.issues}


def test_b6_dual_status_by_holder_not_amount():
    """B6: 다른 사람의 선순위 전세권이 임차인 보증금과 금액만 같아도 꼬리에서 빠지면 안 된다."""
    b, raw = _unresolved()
    raw["get_registry_summary"]["registry"][1]["entries"].insert(
        0, {"rank": "2", "date": "2021-01-05", "right": "전세권설정", "holder": "이O민", "amount_won": 107_000_000, "mark": "소멸"})
    r = _run(b, raw)
    assert r.burden_scenarios["tail"]["amount"] >= 214_000_000
    assert "RECOMPUTED_ASSUMED_RIGHT" in {i["code"] for i in r.issues}


def test_statutory_tax_rates_and_one_house_exemption():
    # 1년 미만 주택: (1,000만-250만)×70%×1.1
    assert gain_tax(10_000_000, 8, True, False)["tax"] == int(7_500_000 * 0.70 * 1.1)
    # 1~2년 주택 외: 40%
    assert gain_tax(10_000_000, 15, False, False)["tax"] == int(7_500_000 * 0.40 * 1.1)
    # 2년 이상: 기본세율 6%
    assert gain_tax(10_000_000, 25, True, False)["tax"] == int(7_500_000 * 0.06 * 1.1)
    assert gain_tax(10_000_000, 25, True, True)["tax"] == 0


def test_regulated_area_table():
    assert regulated_status("서울특별시 관악구 신림동 1421-1")[0] is True
    assert regulated_status("인천광역시 서구 청라동 162-22")[0] is False
    assert regulated_status("대구광역시 수성구 황금동 1")[0] is False
    designated, _, known = regulated_status("경기도 성남시 분당구 정자동 1")
    assert designated and not known      # 모르면 보수적으로 지정 취급


def test_crawler_status_normalized_and_compared():
    from auction_pipeline.sources.court_crawler import normalize_status
    assert normalize_status("유찰") == "진행 중" and normalize_status("취하") == "중단" and normalize_status("??") is None
    b = CaseBundle.load(B501442)
    b.crawler = {"status": "중단"}
    assert any(i["field"] == "status" for i in b.reconcile())


def test_raw_hashes_recorded():
    b = CaseBundle.load(B501442)
    assert len(b.raw_sha256["get_case"]) == 64
