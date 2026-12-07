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


def _resolve(code):
    return {"code": code, "basis": "원문 확인", "citations": [{"id": "x", **V}]}


def test_fixture_decision_is_conditional(bundle, profile):
    d = decide(bundle, profile, {}, TODAY)
    assert d.verdict == "조건부"
    assert any("확약서" in r for r in d.reasons)
    assert d.ceiling["feasible"]


def test_full_go_only_after_reviews_resolved_and_all_agents(bundle, profile):
    ops = {
        "lawyer": GO("lawyer", resolved_findings=[_resolve("BURDEN_RESOLVED_BY_UNDERTAKING"), _resolve("LAND_PERMIT_ZONE")]),
        "broker": GO("broker"),
        "risk_manager": GO("risk_manager"),
    }
    d = decide(bundle, profile, ops, TODAY)
    assert d.verdict == "조건부" and any("tax" in r for r in d.reasons)  # 세무사 의견 누락
    ops["tax"] = GO("tax")
    d = decide(bundle, profile, ops, TODAY)
    assert d.verdict == "입찰"
    assert len(d.resolved) == 2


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


def test_tax_override_needs_verified_citation(bundle):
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


def test_short_term_strategy_requires_gain_tax(bundle):
    p = InvestorProfile(cash_available=10**10, strategy="단기매도")
    ops = {a: GO(a) for a in ("broker", "risk_manager", "tax")}
    ops["lawyer"] = GO("lawyer", resolved_findings=[_resolve("BURDEN_RESOLVED_BY_UNDERTAKING"), _resolve("LAND_PERMIT_ZONE")])
    d = decide(bundle, p, ops, TODAY)
    assert d.verdict == "조건부" and any("양도세" in r for r in d.reasons)


def test_opinion_schema_enforced(run_dir):
    write_opinion(run_dir, "lawyer", {"verdict": "MAYBE", "summary": "?"})
    with pytest.raises(ValueError, match="lawyer"):
        load_opinions(run_dir)


def test_cli_end_to_end(run_dir, tmp_path):
    write_opinion(run_dir, "broker", GO("broker"))
    led = tmp_path / "ledger.jsonl"
    assert main(["decide", str(run_dir), "--today", "2026-12-07", "--record", "--ledger", str(led)]) == 0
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
