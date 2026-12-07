import io
import json

import pytest
from conftest import TODAY, write_opinion

from auction_pipeline import ledger
from auction_pipeline.bundle import CaseBundle
from auction_pipeline.cli import main
from auction_pipeline.decision import decide, load_opinions
from auction_pipeline.profile import InvestorProfile
from auction_pipeline.sources import court_crawler
from auction_pipeline.sources.mcp_client import MCPClient

V = {"verified": True}
GO = lambda agent, **kw: {"agent": agent, "verdict": "GO", "summary": "ok", "findings": [], **kw}


# 권리분석 엔진이 임차권등기를 독립 재계산해 RIGHT_MARK_DISAGREE 를 올리므로 변호사가 함께 확정해야 GO
LAWYER_RESOLVES = ("BURDEN_RESOLVED_BY_UNDERTAKING", "LAND_PERMIT_ZONE", "RIGHT_MARK_DISAGREE")


def _resolve(code):
    return {"code": code, "basis": "원문 확인", "citations": [{"id": "x", **V}]}


def test_fixture_decision_is_conditional(bundle, profile):
    d = decide(bundle, profile, {}, TODAY)
    assert d.verdict == "조건부"
    assert any("확약서" in r for r in d.reasons)
    assert d.ceiling["feasible"]


def _verified(b, *ids):
    b.raw["citation_checks"] = {"checks": [{"id": i, "ok": True, "tool": "korean-law verify_citations"} for i in ids]}


def _human(b, *codes):
    b.raw["human_checks"] = {"resolved": [{"code": c, "basis": "원문 확인", "document": "매각물건명세서·확약서 원본",
                                           "checked_by": "준우", "checked_on": "2026-12-08"} for c in codes]}


def test_full_go_only_after_reviews_resolved_and_all_agents(mutable_bundle, profile):
    b = mutable_bundle
    _verified(b, "x")
    _human(b, "BURDEN_RESOLVED_BY_UNDERTAKING", "RIGHT_MARK_DISAGREE")
    ops = {
        "lawyer": GO("lawyer", resolved_findings=[_resolve("LAND_PERMIT_ZONE")]),
        "broker": GO("broker"),
        "risk_manager": GO("risk_manager"),
    }
    d = decide(b, profile, ops, TODAY)
    assert d.verdict == "조건부" and any("tax" in r for r in d.reasons)  # 세무사 의견 누락
    ops["tax"] = GO("tax")
    d = decide(b, profile, ops, TODAY)
    assert d.verdict in ("입찰", "조건부")
    if d.verdict == "조건부":   # 남는 이유는 임대 출구 전제뿐이어야 한다
        assert any("임대 보유 출구" in r for r in d.reasons) and not d.document_risk["worst"] in ("KILL", "REVIEW")
    assert {r["agent"] for r in d.resolved} == {"human", "lawyer"}


def test_agent_cannot_resolve_human_only_or_without_citation(mutable_bundle, profile):
    """리뷰 P0-3: 인용 0건 해소 거부, 자기신고 verified 거부, 권리 계열은 사람만."""
    b = mutable_bundle
    no_cite = {"code": "LAND_PERMIT_ZONE", "basis": "괜찮음"}
    self_report = {"code": "LAND_PERMIT_ZONE", "basis": "원문", "citations": [{"id": "부동산거래신고법 제14조", "verified": True}]}
    human_only = _resolve("RIGHT_MARK_DISAGREE")
    _verified(b, "x")
    d = decide(b, profile, {"lawyer": GO("lawyer", resolved_findings=[no_cite, self_report, human_only])}, TODAY)
    why = [r["rejected_because"] for r in d.rejected_resolutions]
    assert any("인용 0건" in w for w in why)
    assert any("검증 기록" in w for w in why)
    assert any("사람 확인" in w for w in why)
    assert not d.resolved


def test_agent_conflict_detected(bundle, profile):
    ops = {"lawyer": GO("lawyer", rights_conclusions=[{"right": "2023-09-18 임차권설정", "conclusion": "소멸"}]),
           "risk_manager": GO("risk_manager", findings=[{"claim": "확약 무효 가능", "right": "2023.09.18 임차권", "conclusion": "인수"}])}
    d = decide(bundle, profile, ops, TODAY)
    f = [x for x in d.document_risk["findings"] if x["code"] == "AGENT_CONFLICT"]
    assert f and "lawyer=소멸" in f[0]["detail"] and "risk_manager=인수" in f[0]["detail"]
    assert d.verdict != "입찰"


def test_unverified_citation_cannot_resolve(bundle, profile):
    bad = {"code": "LAND_PERMIT_ZONE", "basis": "기억상 면제", "citations": [{"id": "x", "verified": False}]}
    d = decide(bundle, profile, {"lawyer": GO("lawyer", resolved_findings=[bad])}, TODAY)
    assert d.verdict == "조건부"
    assert d.rejected_resolutions and "검증 안 된 인용" in d.rejected_resolutions[0]["rejected_because"]


def test_kill_cannot_be_resolved_by_agent(mutable_bundle, profile):
    mutable_bundle.raw["get_case"]["risk_flags"] = ["유치권 신고 있음"]
    ops = {a: GO(a, resolved_findings=[_resolve("LIEN")]) for a in ("lawyer", "broker", "risk_manager", "tax")}
    d = decide(mutable_bundle, profile, ops, TODAY)
    assert d.verdict == "패스"
    assert d.rejected_resolutions


def test_any_stop_passes(bundle, profile):
    d = decide(bundle, profile, {"risk_manager": {"agent": "risk_manager", "verdict": "STOP", "summary": "최악 현금 부족"}}, TODAY)
    assert d.verdict == "패스"


def test_tax_override_needs_verified_citation(mutable_bundle):
    bundle = mutable_bundle
    _verified(bundle, "지방세법 제13조의2")
    p = InvestorProfile(cash_available=10**10)
    base = decide(bundle, p, {}, TODAY).ceiling["ceiling"]
    good = {"cost_overrides": {"acq_tax_rate": {"value": 0.084, "basis": "2주택 조정지역 중과", "citations": [{"id": "지방세법 제13조의2", **V}]}}}
    d = decide(bundle, p, {"tax": GO("tax", **good)}, TODAY)
    assert d.ceiling["ceiling"] < base
    assert "세무사 agent" in d.ceiling["cost_model"]["sources"]["acq_tax_rate"]
    bad = {"cost_overrides": {"acq_tax_rate": {"value": 0.001, "basis": "추측", "citations": [{"id": "?", "verified": False}]}}}
    d2 = decide(bundle, p, {"tax": GO("tax", **bad)}, TODAY)
    assert d2.ceiling["ceiling"] == base
    assert d2.rejected_resolutions


def test_short_term_strategy_uses_statutory_tax(bundle):
    """양도세는 세무사 의견 없이도 법정 세율(TaxDoctor 원문 확인 규칙)로 공식 상한에 들어간다."""
    import copy
    b = copy.deepcopy(bundle)  # 환금성 확인된 물건으로 가정(최근 같은 건물 거래)
    b.raw["liquidity_manual"] = {"same_building_last_trade": "2026-10", "nearby_trades_12m": 5, "source": "test"}
    p = InvestorProfile(cash_available=10**10, strategy="단기매도")
    d = decide(b, p, {}, TODAY)
    tp = d.ceiling["tax_path"]
    assert tp["verified"] and "소득세법 제104조" in tp["verified_basis"]
    assert any(r.startswith("[출구]") for r in d.reasons)
    assert d.pre_balance_gate["max_loss_before_balance"] == d.ceiling["deposit"]["amount"]


def test_opinion_schema_enforced(run_dir):
    write_opinion(run_dir, "lawyer", {"verdict": "MAYBE", "summary": "?"})
    with pytest.raises(ValueError, match="lawyer"):
        load_opinions(run_dir)


def test_cli_end_to_end(run_dir, tmp_path):
    write_opinion(run_dir, "broker", GO("broker"))
    led = tmp_path / "ledger.jsonl"
    assert main(["--profile", str(tmp_path / "none.yaml"), "decide", str(run_dir), "--today", "2026-12-07", "--record", "--ledger", str(led)]) == 0
    d = json.loads((run_dir / "decision.json").read_text(encoding="utf-8"))
    report = (run_dir / "report.md").read_text(encoding="utf-8")
    assert d["verdict"] == "조건부"
    assert "80,240,000원 ~ 96,560,000원" in report and "예상이며 낙찰가를 보장하지 않습니다" in report
    assert "내 입찰상한" in report
    assert len(ledger.read(led)) == 1


# ---------------------------------------------------------------- ledger
def test_ledger_scoring():
    p = {"type": "prediction", "recorded_at": "2026-12-07T10:00:00", "case_no": "A", "court": "c", "item_no": 1,
         "sale_date": "2026-12-15", "verdict": "조건부", "ceiling": 90_000_000, "range_low": 80_000_000,
         "range_high": 96_000_000, "sale_probability_pct": 40}
    late = {**p, "case_no": "B", "recorded_at": "2026-12-16T09:00:00"}  # 기일 후 기록 → 채점 제외
    o = ledger.outcome("A", True, 85_000_000, "c", 1)
    ob = ledger.outcome("B", True, 85_000_000, "c", 1)
    s = ledger.score([p, late, o, ob])
    assert s["n_scored"] == 1
    r = s["rows"][0]
    assert r["range_hit"] is True and r["would_win"] is True
    assert r["sale_brier"] == pytest.approx((0.4 - 1) ** 2)
    s2 = ledger.score([p, ledger.outcome("A", False, None, "c", 1)])
    assert s2["rows"][0]["sale_brier"] == pytest.approx(0.16)


# ---------------------------------------------------------------- sources
class _Resp(io.BytesIO):
    def __init__(self, body: str, ctype: str, sid=None):
        super().__init__(body.encode())
        self.headers = {"Content-Type": ctype, **({"Mcp-Session-Id": sid} if sid else {})}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_mcp_client_handles_sse_and_session():
    sent = []

    def opener(req, timeout):
        msg = json.loads(req.data)
        sent.append((msg.get("method"), req.headers.get("Mcp-session-id")))
        if msg.get("method") == "initialize":
            return _Resp(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {"serverInfo": {}}}), "application/json", "S1")
        if msg.get("method") == "tools/call":
            payload = {"jsonrpc": "2.0", "id": msg["id"],
                       "result": {"content": [{"type": "text", "text": json.dumps({"ok": True, "case_no": "X"})}]}}
            return _Resp("event: message\ndata: " + json.dumps(payload) + "\n\n", "text/event-stream")
        return _Resp("", "application/json")

    c = MCPClient("https://example.invalid/mcp", opener=opener)
    c.initialize()
    out = c.call("get_case", {"case_no": "X", "court": None})
    assert out == {"ok": True, "case_no": "X"}
    assert sent[-1] == ("tools/call", "S1")


def test_court_crawler_row(tmp_path):
    csv_path = tmp_path / "auction_df.csv"
    csv_path.write_text("court,case_no,item_no,appraisal_price,min_bid_price,sale_date,status\n"
                        "서울중앙지방법원,2026타경100172,1,\"136,000,000\",\"69,632,000\",2026.12.15,유찰 3회\n",
                        encoding="utf-8-sig")
    row = court_crawler.find_row(csv_path, "2026타경100172", 1)
    assert row["appraisal_price"] == 136000000 and row["sale_date"] == "2026-12-15"
    b = CaseBundle.load(__import__("conftest").CASE_DIR)
    b.crawler = row
    assert b.reconcile() == []


def test_rights_engine_is_central(bundle, profile):
    d = decide(bundle, profile, {}, TODAY)
    r = d.rights
    assert r["baseline_agree"]
    lease = [x for x in r["rights"] if "임차권" in x["right"]][0]
    assert lease["our_mark"] == "인수후보" and not lease["agree"]  # 레이더 '소멸'은 확약에 의존
    codes = {f["code"] for f in d.document_risk["findings"]}
    assert {"RIGHT_MARK_DISAGREE", "EVICTION_HARD"} <= codes
    sc = {(x["scenario"], x["eviction"]): x for x in d.ceiling["rights_scenarios"]}
    base, fails = sc[("base", "months_base")], sc[("undertaking_fails", "months_pessimistic")]
    assert fails["assumed_burden"] > base["assumed_burden"]
    assert (fails["no_loss_ceiling"] or 0) < base["no_loss_ceiling"]  # 확약이 깨지면 써도 되는 금액이 줄어든다
    # 보유기간 = 프로필 + 명도기간
    assert d.ceiling["cost_model"]["holding_months"] == profile.holding_months + r["eviction"]["months_base"]


def test_undertaking_tail_vs_cash(bundle):
    small = decide(bundle, InvestorProfile(cash_available=20_000_000), {}, TODAY)
    big = decide(bundle, InvestorProfile(cash_available=10**10), {}, TODAY)
    has = lambda d: any(f["code"] == "UNDERTAKING_TAIL_EXCEEDS_CASH" for f in d.document_risk["findings"])
    assert has(small) and not has(big)


def test_real_case_cheongna_rights_and_cash(profile):
    """실물건(인천 2026타경501442): HUG 확약에 의존한 임차권 소멸 판정 + 가용현금 2천만 → 패스."""
    from conftest import FIX
    b = CaseBundle.load(FIX / "case_2026_501442")
    p = InvestorProfile(cash_available=20_000_000, loan_ltv=0.6, holding_months=6, strategy="단기매도")
    d = decide(b, p, {}, TODAY)
    assert d.verdict == "패스" and not d.ceiling["feasible"]
    names = {o["name"] for o in d.rights["occupants"]}
    assert len(names) >= 2
    sc = {x["scenario"]: x for x in d.ceiling["rights_scenarios"]}
    assert sc["undertaking_fails"]["assumed_burden"] == 61_126_632


def test_web_build(tmp_path):
    import shutil as sh
    from conftest import FIX
    from auction_pipeline.web import build as web
    run = tmp_path / "runs" / "인천지방법원_2026타경501442_1"
    sh.copytree(FIX / "case_2026_501442", run / "raw")
    (run / "geo.json").write_text('{"lat": 37.53, "lng": 126.64}', encoding="utf-8")
    (run / "images").mkdir()
    (run / "images" / "외관.png").write_bytes(b"\x89PNG\r\n")
    p = InvestorProfile(cash_available=20_000_000)
    d = decide(CaseBundle.load(run), p, {}, TODAY).to_dict()
    (run / "decision.json").write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    recs = web.build(tmp_path / "runs", tmp_path / "site", None)
    assert len(recs) == 1 and recs[0]["geo"]["lat"] == 37.53
    assert recs[0]["images"][0]["src"].endswith("외관.png") and (tmp_path / "site" / recs[0]["images"][0]["src"]).exists()
    assert recs[0]["rights"]["rights"] and recs[0]["scenarios"]
    assert (tmp_path / "site" / "vendor" / "leaflet" / "leaflet.js").exists()
    assert '"provider": "leaflet"' in (tmp_path / "site" / "config.js").read_text()
    web.build(tmp_path / "runs", tmp_path / "site2", "KEY")
    assert '"provider": "naver"' in (tmp_path / "site2" / "config.js").read_text()


def test_cash_stretch_tier_flags_instead_of_pass():
    """기본 현금(2천)으로 안 되지만 고려대상(4천) 안이면 패스 대신 '현금 추가 필요' 조건부."""
    from pathlib import Path
    b = CaseBundle.load(Path(__file__).parent / "fixtures" / "case_2026_501442")
    base = InvestorProfile(cash_available=20_000_000, loan_ltv=0.6, holding_months=6, target_return=0.0,
                           strategy="단기매도")
    d1 = decide(b, base, {}, TODAY)
    assert d1.verdict == "패스" and d1.ceiling["cash_tier"] == "초과"
    from dataclasses import replace
    d2 = decide(b, replace(base, cash_stretch=40_000_000), {}, TODAY)
    assert d2.ceiling["cash_tier"] == "확장" and d2.verdict == "조건부"
    assert any(r.startswith("[현금 추가 필요]") for r in d2.reasons)


def test_undertaking_party_regex_with_registry_phrase():
    import re
    from auction_pipeline.analysis import document_risk
    src = __import__("inspect").getsource(document_risk)
    pat = re.search(r're\.search\(r"(.+?)", rem\)', src).group(1)
    m = re.search(pat, "서울보증보험 주식회사의 임차권등기 말소동의 확약서가 제출됨")
    assert m.group(1) == "서울보증보험 주식회사"


def test_source_texts_verbatim_with_plain_explanation():
    """명세서 비고·현황조사 원문은 글자 그대로 싣고, 쉬운 말 해석과 리포트 섹션이 붙는다."""
    from conftest import FIX
    from auction_pipeline.analysis import source_texts
    from auction_pipeline.report import render
    b = CaseBundle.load(FIX / "case_2026_501442")
    st = source_texts.build(b, {"lawyer": {"findings": [{"claim": "확약 제출자와 등기 임차권자가 다르다"}]}})
    spec = [t for t in st["texts"] if t["source"] == "매각물건명세서"]
    raw = b.get("get_court_records", "sale_spec_remarks")
    assert spec and spec[0]["text"] == raw[0]["text"]
    assert any("확약서" in p for p in spec[0]["plain"])
    assert st["agent_issues"]["lawyer"]
    p = InvestorProfile(cash_available=20_000_000, loan_ltv=0.6, holding_months=6, strategy="단기매도")
    md = render(decide(b, p, {}, TODAY).to_dict())
    assert "## 원문 (매각물건명세서·현황조사)" in md and raw[0]["text"] in md


def test_post_bid_scenarios_probabilities_and_score():
    """낙찰 이후 시나리오: 단계마다 확률 합 1, 근거·법·해결 과정이 있고, 확약 구조가 실패 확률을 바꾼다."""
    from conftest import FIX
    b = CaseBundle.load(FIX / "case_2026_501442")
    p = InvestorProfile(cash_available=20_000_000, cash_stretch=40_000_000, loan_ltv=0.6, holding_months=6,
                        target_return=0.0, strategy="단기매도")
    pb = decide(b, p, {}, TODAY).post_bid
    assert [s["key"] for s in pb["stages"]] == ["잔금", "권리", "명도", "매도", "세금"]
    for s in pb["stages"]:
        assert abs(sum(x["p"] for x in s["branches"]) - 1) < 1e-3
        assert s["laws"] and all(x["steps"] and x["basis"] for x in s["branches"])
    rights = next(s for s in pb["stages"] if s["key"] == "권리")
    fail = sum(x["p"] for x in rights["branches"] if x["key"] in ("fail", "tail"))
    assert abs(fail - 0.15) < 1e-3          # HUG 확약 vs 개인 등기 → party_mismatch 가정 15%
    assert 0 < pb["score"] < 100 and pb["grade"]
    from auction_pipeline.report import render
    assert "## 낙찰 이후 시나리오와 난이도 점수" in render(decide(b, p, {}, TODAY).to_dict())


def test_deposit_text_parsed_for_tail():
    from auction_pipeline.analysis.rights import _deposit
    assert _deposit({"deposit_text": "1차:50,000,000 2차:60,000,000 3차:70,000,000"}) == 70_000_000
    assert _deposit({"deposit": 5}) == 5 and _deposit({}) is None


def test_liquidity_gate_kills_stale_building_for_short_term(bundle):
    """같은 건물 마지막 거래가 4년 넘게 전이면 단기매도에서 KILL, 임대 전략이면 REVIEW 로 완화."""
    import copy
    b = copy.deepcopy(bundle)
    b.raw["liquidity_manual"] = {"same_building_last_trade": "2020-12", "source": "test"}
    b.raw.get("get_market_value", {}).pop("judgments", None)          # 더 최근 거래 근거가 없다고 가정
    b.raw.get("get_market_value", {}).pop("comparable_trades", None)
    d = decide(b, InvestorProfile(cash_available=10**10, strategy="단기매도"), {}, TODAY)
    assert d.verdict == "패스" and any("환금성" in r for r in d.reasons)
    assert d.liquidity["gate"] == "KILL" and d.liquidity["months_since_same_building_trade"] >= 48
    d2 = decide(b, InvestorProfile(cash_available=10**10, strategy="임대"), {}, TODAY)
    assert not any(f["code"] == "LIQUIDITY_STALE" and f["severity"] == "KILL" for f in d2.document_risk["findings"])


def test_cash_tiers_label_and_ceiling_per_tier():
    """필요현금 구간(5천/1억/1.5억/2억): 최저가 기준 필요현금으로 구간을 매기고, 구간 상한별 입찰상한을 낸다."""
    from pathlib import Path
    from dataclasses import replace
    b = CaseBundle.load(Path(__file__).parent / "fixtures" / "case_2026_501442")
    tiers = [50_000_000, 100_000_000, 150_000_000, 200_000_000]
    p = InvestorProfile(cash_available=20_000_000, cash_tiers=tiers, loan_ltv=0.6, holding_months=6,
                        target_return=0.0, strategy="단기매도")
    assert p.tier_label(30_000_000) == "5천만 이하" and p.tier_label(120_000_000) == "1억~1.5억"
    assert p.tier_label(250_000_000) == "2억 초과" and p.cash_limit() == 200_000_000
    d = decide(b, p, {}, TODAY)
    c = d.ceiling
    need = c["need_cash_at_min_bid"]
    assert need and c["cash_tier"] == p.tier_label(need) and c["tier_cash"] >= need
    assert c["tier_ceilings"][0]["cash"] == c["tier_cash"]
    cs = [t["ceiling"] for t in c["tier_ceilings"] if t["ceiling"]]
    assert cs == sorted(cs)                     # 현금이 늘면 상한은 줄지 않는다
    assert any(r.startswith("[현금 구간]") for r in d.reasons)
    assert not any(r.startswith("[현금 추가 필요]") for r in d.reasons)
    # 구간이 없으면 기존 2단계 동작 그대로
    d0 = decide(b, replace(p, cash_tiers=None, cash_stretch=40_000_000), {}, TODAY)
    assert d0.ceiling["cash_tier"] == "확장"
