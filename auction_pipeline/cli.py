"""명령행 진입점.

  python -m auction_pipeline collect 2026타경100172 --court 서울중앙지방법원 [--item 1]
  python -m auction_pipeline analyze runs/<key>            # 에이전트에 넘길 analysis.json
  python -m auction_pipeline decide  runs/<key>            # decision.json + report.md (+ 원장 기록)
  python -m auction_pipeline bidcheck runs/<key> --bid 152300000 --deposit 15230000   # 입찰표 검증
  python -m auction_pipeline screen  search.json           # 검색 결과 1차 거르기
  python -m auction_pipeline ledger  summary|outcome ...
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date
from pathlib import Path

from . import ledger as ledger_mod
from .analysis import document_risk, location, rights, valuation
from .bundle import CASE_TOOLS, OPTIONAL_TOOLS, CaseBundle
from .decision import decide, load_opinions
from .profile import InvestorProfile
from .report import render
from .screen import screen

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PROFILE = ROOT / "profile.yaml"
DEFAULT_LEDGER = ROOT / "runs" / "ledger.jsonl"


def case_key(case_no: str, court: str | None, item_no: int | None) -> str:
    slug = re.sub(r"[^0-9A-Za-z가-힣]+", "_", f"{court or ''}_{case_no}_{item_no or 1}").strip("_")
    return slug


def _dump(obj, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1, default=str), encoding="utf-8")


def cmd_collect(a) -> int:
    from .sources.mcp_client import AUCTION_RADAR_URL, MCPClient
    root = Path(a.out or ROOT / "runs" / case_key(a.case_no, a.court, a.item))
    cli = MCPClient(AUCTION_RADAR_URL)
    cli.initialize()
    args = {"case_no": a.case_no, "court": a.court, "item_no": a.item}
    for tool in CASE_TOOLS + (OPTIONAL_TOOLS if a.all else ()):
        try:
            res = cli.call(tool, args)
        except Exception as e:  # 수집 실패도 기록한다(안 본 것 ≠ 위험 없음)
            res = {"ok": False, "error": str(e)}
        _dump(res, root / "raw" / f"{tool}.json")
        print(f"{tool}: {'ok' if res.get('ok', True) else 'FAIL'}")
    print(root)
    return 0


def _today(a) -> date | None:
    return date.fromisoformat(a.today) if getattr(a, "today", None) else None


def cmd_analyze(a) -> int:
    root = Path(a.run)
    b = CaseBundle.load(root)
    p = InvestorProfile.load(a.profile)
    t = _today(a)
    ra = rights.analyze(b)
    out = {
        "case": b.case,
        "rights": ra.to_dict(),
        "valuation": valuation.analyze(b, t).to_dict(),
        "location": location.analyze(b, p.strategy).to_dict(),
        "document_risk": document_risk.analyze(b, p, t, rights=ra).to_dict(),
        "reconcile": b.reconcile(),
        "missing_tools": b.missing_tools(),
    }
    _dump(out, root / "analysis.json")
    print(root / "analysis.json")
    return 0


def cmd_decide(a) -> int:
    root = Path(a.run)
    b = CaseBundle.load(root)
    p = InvestorProfile.load(a.profile)
    d = decide(b, p, load_opinions(root), _today(a)).to_dict()
    _dump(d, root / "decision.json")
    (root / "report.md").write_text(render(d), encoding="utf-8")
    if a.record:
        ledger_mod.append(Path(a.ledger), ledger_mod.record_from_decision(d))
    print(f"{d['verdict']} | 상한 {d['ceiling'].get('ceiling')} | {root / 'report.md'}")
    return 0


def cmd_bidcheck(a) -> int:
    from .bidsheet import check
    root = Path(a.run)
    dp = root / "decision.json"
    if not dp.exists():
        print("decision.json 없음 — 먼저 decide 를 돌린다", file=sys.stderr)
        return 2
    r = check(json.loads(dp.read_text(encoding="utf-8")), a.bid, a.deposit, deposit_rate=a.deposit_rate,
              bid_date=a.bid_date)
    _dump(r, root / "bidcheck.json")
    print(f"{'OK' if r['ok'] else '중단'} | 입찰가 {r['bid_korean']} | 보증금 필요 {r['deposit_required']}")
    for e in r["errors"]:
        print("  [오류]", e)
    for w in r["warnings"]:
        print("  [확인]", w)
    print("  경매레이더 대조:", json.dumps(r["verify"], ensure_ascii=False))
    return 0 if r["ok"] else 1


def cmd_crawl(a) -> int:
    """자체 크롤러: 국토부 실거래(--molit), 카카오 입지·좌표(--kakao), 매물 호가(--asking, opt-in).
    결과는 runs/<key>/raw/{molit_trades,self_location,asking_listings}.json 과 geo.json."""
    from .ptype import classify
    from .sources import kakao_local, molit, naver_land
    root = Path(a.run)
    b = CaseBundle.load(root)
    raw = root / "raw" if (root / "raw").is_dir() else root
    t = _today(a) or date.today()
    pt = classify(b.case.get("property_type"))
    done = []
    if a.molit:
        if not pt.cfg.get("molit"):
            print(f"국토부 실거래: 유형 {pt.name} 은 서비스 없음")
        else:
            r = molit.collect(b.case, pt.cfg["molit"], molit.MolitClient.from_env(), t, a.months,
                              tol=max(pt.valuation.get("area_tol", 0.1), 0.10))
            _dump(r, raw / "molit_trades.json"); done.append(f"molit_trades {len(r.get('trades', []))}건")
    geo = json.loads((root / "geo.json").read_text(encoding="utf-8")) if (root / "geo.json").exists() else None
    if a.kakao:
        r = kakao_local.collect(b.case.get("address") or "", kakao_local.KakaoLocal.from_env())
        _dump(r, raw / "self_location.json")
        if r.get("geo"):
            geo = r["geo"]
            _dump(geo, root / "geo.json")
        done.append(f"self_location found={r.get('found')}")
    if a.asking:
        if not geo:
            print("호가: 좌표(geo.json)가 없어 건너뜀 → --kakao 먼저")
        else:
            r = naver_land.collect(geo, pt.name, molit._guess_name(b.case.get("address") or ""), b.case.get("area_m2"),
                                   naver_land.NaverLand.from_env(), tol=max(pt.valuation.get("area_tol", 0.1), 0.10))
            _dump(r, raw / "asking_listings.json"); done.append(f"asking ok={r.get('ok')} n={(r.get('sale_summary') or {}).get('n')}")
    print(" · ".join(done) or "아무것도 하지 않음(--molit/--kakao/--asking)")
    return 0


def cmd_web(a) -> int:
    from .web import build as web
    recs = web.build(Path(a.runs), Path(a.out), a.naver_key or web.naver_key_from_env())
    print(f"{len(recs)}건 → {Path(a.out) / 'index.html'} (지도: {'네이버' if (a.naver_key or web.naver_key_from_env()) else 'Leaflet/OSM'})")
    if a.serve:
        web.serve(Path(a.out), a.port)
    return 0


def cmd_audit(a) -> int:
    from . import audit as audit_mod
    root = Path(a.run)
    gaps = audit_mod.audit(root)
    _dump([g.to_dict() for g in gaps], root / "audit.json")
    print(audit_mod.render(gaps))
    return 0


def cmd_screen(a) -> int:
    data = json.loads(Path(a.search).read_text(encoding="utf-8"))
    rows = screen(data, InvestorProfile.load(a.profile))
    for r in rows:
        print(f"{r['screen']:5} {r['court']} {r['case_no']} 최저가 {r['min_bid_price']:,} | {r['reason']}")
    return 0


def cmd_ledger(a) -> int:
    path = Path(a.ledger)
    if a.action == "summary":
        s = ledger_mod.score(ledger_mod.read(path))
        print(json.dumps(s, ensure_ascii=False, indent=1))
    elif a.action == "outcome":
        rec = ledger_mod.outcome(a.case_no, a.sold, a.price, a.court, a.item, a.source or "")
        ledger_mod.append(path, rec)
        print("recorded", rec["hash"])
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="auction_pipeline")
    ap.add_argument("--profile", default=str(DEFAULT_PROFILE))
    sub = ap.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("collect")
    c.add_argument("case_no")
    c.add_argument("--court")
    c.add_argument("--item", type=int)
    c.add_argument("--out")
    c.add_argument("--all", action="store_true", help="선택 도구까지 수집")
    c.set_defaults(fn=cmd_collect)

    for name, fn in (("analyze", cmd_analyze), ("decide", cmd_decide)):
        s = sub.add_parser(name)
        s.add_argument("run")
        s.add_argument("--today")
        if name == "decide":
            s.add_argument("--record", action="store_true", help="트랙레코드 원장에 기록")
            s.add_argument("--ledger", default=str(DEFAULT_LEDGER))
        s.set_defaults(fn=fn)

    s = sub.add_parser("bidcheck", help="입찰표 금액·보증금을 decision.json 과 대조(자릿수 실수·상한 초과·보증금 부족)")
    s.add_argument("run")
    s.add_argument("--bid", type=int, required=True)
    s.add_argument("--deposit", type=int)
    s.add_argument("--deposit-rate", type=float)
    s.add_argument("--bid-date")
    s.set_defaults(fn=cmd_bidcheck)

    s = sub.add_parser("crawl", help="자체 크롤러(국토부 실거래·카카오 입지·호가)")
    s.add_argument("run")
    s.add_argument("--molit", action="store_true")
    s.add_argument("--kakao", action="store_true")
    s.add_argument("--asking", action="store_true", help="네이버 호가(약관 확인 후 NAVER_LAND_OPT_IN=1)")
    s.add_argument("--months", type=int, default=24)
    s.add_argument("--today")
    s.set_defaults(fn=cmd_crawl)

    s = sub.add_parser("web", help="추천 매물 지도 웹 생성(site/)")
    s.add_argument("--runs", default=str(ROOT / "runs"))
    s.add_argument("--out", default=str(ROOT / "site"))
    s.add_argument("--naver-key", help="네이버 클라우드 Maps Client ID(없으면 NAVER_MAP_KEY_ID 환경변수, 그것도 없으면 Leaflet)")
    s.add_argument("--serve", action="store_true")
    s.add_argument("--port", type=int, default=8765)
    s.set_defaults(fn=cmd_web)

    s = sub.add_parser("audit", help="사건별 데이터 커버리지·공백 지목")
    s.add_argument("run")
    s.set_defaults(fn=cmd_audit)

    s = sub.add_parser("screen")
    s.add_argument("search")
    s.set_defaults(fn=cmd_screen)

    lg = sub.add_parser("ledger")
    lg.add_argument("action", choices=["summary", "outcome"])
    lg.add_argument("--ledger", default=str(DEFAULT_LEDGER))
    lg.add_argument("--case-no")
    lg.add_argument("--court")
    lg.add_argument("--item", type=int)
    lg.add_argument("--sold", action="store_true")
    lg.add_argument("--price", type=int)
    lg.add_argument("--source")
    lg.set_defaults(fn=cmd_ledger)

    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
