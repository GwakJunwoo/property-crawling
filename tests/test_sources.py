"""자체 크롤러(국토부 실거래·카카오 입지·네이버 호가)와 유형별 경로. 네트워크 없이 고정 응답으로 검증."""
import json
import shutil
from datetime import date
from pathlib import Path

from conftest import FIX, TODAY

from auction_pipeline.analysis import location, valuation
from auction_pipeline.bundle import CaseBundle
from auction_pipeline.decision import decide
from auction_pipeline.profile import InvestorProfile
from auction_pipeline.ptype import classify
from auction_pipeline.sources import kakao_local, molit, naver_land

XML = (FIX / "sources" / "molit_offi_trade.xml").read_text(encoding="utf-8")
C_DIR = FIX / "case_2026_501442"


def test_molit_parse_and_select():
    rows = molit.parse(XML, "오피스텔", "매매")
    assert len(rows) == 5 and rows[0]["price"] == 74_500_000 and rows[0]["traded_month"] == "2026-10"
    assert rows[2]["canceled"] and not rows[0]["canceled"]  # 해제 거래 표시
    sel = molit.select_comparables(rows, name="청라에일린의뜰", dong="청라동", area=32.5, tol=0.05)
    assert [r["price"] for r in sel] == [74_500_000, 71_000_000]  # 해제·면적다름·다른 동 제외
    assert all(r["match"] == "same_complex" for r in sel)


def test_molit_error_is_raised():
    bad = "<OpenAPI_ServiceResponse><cmmMsgHeader><errMsg>SERVICE ERROR</errMsg><returnAuthMsg>SERVICE_KEY_IS_NOT_REGISTERED_ERROR</returnAuthMsg></cmmMsgHeader></OpenAPI_ServiceResponse>"
    try:
        molit.parse(bad, "아파트", "매매")
        raise AssertionError("should raise")
    except RuntimeError as e:
        assert "인증" in str(e)


def test_molit_collect_with_fake_fetch():
    urls = []
    def fetch(u):
        urls.append(u)
        return XML if "202610" in u else "<response><header><resultCode>000</resultCode></header><body><items/></body></response>"
    c = molit.MolitClient("KEY", fetch=fetch, pause=0)
    case = {"address": "인천광역시 서구 청라동 162-22 청라에일린의뜰 3층318호", "area_m2": 32.5}
    r = molit.collect(case, "오피스텔", c, date(2026, 12, 7), months=3, tol=0.05)
    assert r["ok"] and r["query"]["lawd_cd"] == "28260" and r["query"]["name"] == "청라에일린의뜰"
    assert any("RTMSDataSvcOffiTrade" in u for u in urls) and any("RTMSDataSvcOffiRent" in u for u in urls)
    assert len(r["trades"]) == 2


def _case_c(tmp_path) -> Path:
    d = tmp_path / "c"
    shutil.copytree(C_DIR, d / "raw")
    return d


def test_valuation_uses_self_crawled_trades_without_double_count(tmp_path):
    d = _case_c(tmp_path)
    rows = molit.select_comparables(molit.parse(XML, "오피스텔", "매매"), name="청라에일린의뜰", dong="청라동", area=32.5, tol=0.05)
    (d / "raw" / "molit_trades.json").write_text(json.dumps({"ok": True, "trades": rows,
        "rent_summary": {"jeonse_n": 3, "jeonse_median": 65_000_000}}, ensure_ascii=False), encoding="utf-8")
    v = valuation.analyze(CaseBundle.load(d), TODAY)
    names = [a.name for a in v.anchors]
    assert sum(1 for n in names if n.startswith("국토부")) == 2
    # 경매레이더 비교사례 2026-10 11층 74,500,000 은 국토부 자료와 같은 거래 → 한 번만
    assert not any(n.startswith("실거래 2026-10 11층") for n in names)
    assert v.ptype["class"] == "오피스텔" and v.rent["jeonse_ratio"] > 0.8
    assert any(f["code"] == "JEONSE_RATIO_HIGH" for f in v.flags)


def test_asking_anchor_and_naver_parse():
    assert naver_land.manwon("3억 5,000") == 350_000_000 and naver_land.manwon(8500) == 85_000_000
    rows = [naver_land.normalize({"atclNm": "청라에일린의뜰", "spc2": "32.5", "prc": 8000, "flrInfo": "5/12"}, "오피스텔", "매매"),
            naver_land.normalize({"atclNm": "청라에일린의뜰", "spc2": "32.5", "prc": 8400}, "오피스텔", "매매"),
            naver_land.normalize({"atclNm": "옆건물", "spc2": "60", "prc": 15000}, "오피스텔", "매매")]
    s = naver_land.summarize(rows, name="청라에일린의뜰", area=32.5, tol=0.1)
    assert s["scope"] == "same_building" and s["n"] == 2 and s["median"] == 82_000_000


def test_naver_requires_opt_in(monkeypatch):
    monkeypatch.delenv("NAVER_LAND_OPT_IN", raising=False)
    try:
        naver_land.NaverLand.from_env()
        raise AssertionError
    except RuntimeError as e:
        assert "약관" in str(e)


def _kakao_fake(url, headers):
    assert headers["Authorization"].startswith("KakaoAK ")
    if "search/address" in url:
        return {"documents": [{"x": "126.64", "y": "37.53", "address_name": "인천 서구 청라동 162-22"}]}
    if "SW8" in url:
        return {"meta": {"total_count": 2, "is_end": True}, "documents": [
            {"place_name": "청라국제도시역", "category_name": "교통,수송 > 지하철,전철 > 공항철도", "distance": "850", "x": "126.63", "y": "37.55"}]}
    if "SC4" in url:
        return {"meta": {"total_count": 4, "is_end": True}, "documents": [
            {"place_name": "인천청라초등학교", "category_name": "교육 > 학교 > 초등학교", "distance": "400", "x": "1", "y": "1"}]}
    return {"meta": {"total_count": 0, "is_end": True}, "documents": []}


def test_kakao_self_location_fallback(tmp_path):
    d = _case_c(tmp_path)
    r = kakao_local.collect("인천광역시 서구 청라동 162-22 청라에일린의뜰 3층318호", kakao_local.KakaoLocal("K", fetch=_kakao_fake, pause=0))
    assert r["geo"]["lat"] == 37.53 and r["location"][0]["finding"] == "1.2km 내 전철역 2곳"
    (d / "raw" / "self_location.json").write_text(json.dumps(r, ensure_ascii=False), encoding="utf-8")
    loc = location.analyze(CaseBundle.load(d), "단기매도")
    assert loc.score is not None and loc.regime["source"] == "self_location"
    assert any("카카오" in n for n in loc.notes)


def test_property_type_paths():
    assert classify("오피스텔").cfg["housing"] == "maybe"
    assert classify("근린생활시설").name == "상가" and classify("답").name == "토지"


def test_type_risks_and_tax_path(tmp_path):
    d = _case_c(tmp_path)
    dec = decide(CaseBundle.load(d), InvestorProfile(cash_available=10**9, strategy="단기매도", target_return=0.0), {}, TODAY)
    codes = {f["code"] for f in dec.document_risk["findings"]}
    assert "OFFICETEL_HOUSING_USE" in codes and "HOUSING_COUNT" not in codes
    tp = dec.ceiling["tax_path"]
    assert tp["class"] == "오피스텔" and tp["housing_for_tax"] is True and tp["verified"]
    short = next(o for o in tp["options"] if o["name"] == "단기매도")
    assert "주택" in short["tax_basis"] and "주택 외" not in short["tax_basis"]
    assert "UNDERTAKING_PARTY_MISMATCH" in codes  # 확약: 주택도시보증공사 vs 등기 임차권자 성O경

    # 상가로 바꾸면 상가임대차 REVIEW 와 비주택 세율 경로
    cp = json.loads((d / "raw" / "get_case.json").read_text(encoding="utf-8"))
    cp["case"]["property_type"] = "근린생활시설"
    (d / "raw" / "get_case.json").write_text(json.dumps(cp, ensure_ascii=False), encoding="utf-8")
    dec = decide(CaseBundle.load(d), InvestorProfile(cash_available=10**9, strategy="단기매도", target_return=0.0), {}, TODAY)
    codes = {f["code"] for f in dec.document_risk["findings"]}
    assert "COMMERCIAL_LEASE" in codes
    short = next(o for o in dec.ceiling["tax_path"]["options"] if o["name"] == "단기매도")
    assert "주택 외" in short["tax_basis"]


def test_villa_lease_registry_and_party_mismatch():
    """실물건(인천 2026타경500042 만수동 빌라): 임차권 '인수' 표시는 KILL 이 아니라 REVIEW, 확약 주체 불일치 탐지."""
    b = CaseBundle.load(FIX / "case_2026_500042")
    # 방공제(최우선변제 4,800만)를 빼면 최저가에서도 필요현금이 2천만을 넘는다 → 패스(리뷰 P1-4 대출 현실화)
    d0 = decide(b, InvestorProfile(cash_available=20_000_000, loan_ltv=0.6, holding_months=6, strategy="단기매도"), {}, TODAY)
    assert d0.verdict == "패스" and any("필요 현금" in r for r in d0.reasons)
    assert "방공제" in d0.ceiling["cost_model"]["sources"]["loan"]
    # MCI 가입(방공제 없음)이 확정이면 조건부
    d = decide(b, InvestorProfile(cash_available=20_000_000, loan_ltv=0.6, holding_months=6, strategy="단기매도",
                                  loan_room_deduction=False), {}, TODAY)
    f = {x["code"]: x for x in d.document_risk["findings"]}
    assert f["REGISTRY_ASSUMED_RIGHT"]["severity"] == "REVIEW"
    assert "UNDERTAKING_PARTY_MISMATCH" in f and "LOAN_SMALL_DEPOSIT_DEDUCTION" in f
    assert d.verdict == "조건부" and d.ceiling["feasible"]
    assert all(r["agree"] for r in d.rights["rights"])  # 레이더 '인수' = 재계산 '인수후보'
    assert d.valuation["ptype"]["class"] == "빌라"
