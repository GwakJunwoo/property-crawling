"""지도 웹 빌더: runs/*/decision.json → site/(index.html, data.js, config.js, img/, vendor/).

- 추천 매물을 지도에 점으로 찍고, 마우스를 올리면 카드(사진·판정·입찰상한·예상범위·권리 요약·입지)가 뜬다.
- 점을 누르면 오른쪽 패널에 전체 분석: 사진 갤러리, 가격 사다리(최저가·예상범위·내 상한·권리 시나리오별
  손실없는 상한·적정가치·감정가), 권리분석 표, 점유자·명도, 서류 위험, 에이전트 4명 의견, 입지, 체크리스트.
- 지도: NAVER_MAP_KEY_ID(네이버 클라우드 Maps Client ID)가 있으면 네이버 지도, 없으면 동봉 Leaflet + OSM.
- 좌표: runs/<key>/geo.json(크롤러 --kakao) → 없으면 브라우저에서 지오코딩(네이버 또는 OSM Nominatim) 후 캐시.
- 이미지: runs/<key>/images/* (크롤러 사진·감정평가서 캡처 등)를 복사한다.

숫자는 decision.json 값만 옮긴다. 예상낙찰가를 새로 만들지 않는다.
"""
from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

HERE = Path(__file__).resolve().parent
IMG_EXT = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg"}
VERDICT_ORDER = {"입찰": 0, "조건부": 1, "패스": 2}


def _slug(s: str) -> str:
    return re.sub(r"[^0-9A-Za-z가-힣_-]", "_", s)


def _load(p: Path):
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def case_record(run: Path, out: Path) -> dict | None:
    d = _load(run / "decision.json")
    if not d:
        return None
    m, c, v, loc, r = d["meta"], d["ceiling"], d["valuation"], d["location"], d.get("rights") or {}
    slug = _slug(run.name)
    images = []
    img_dir = run / "images"
    if img_dir.is_dir():
        dst = out / "img" / slug
        dst.mkdir(parents=True, exist_ok=True)
        for p in sorted(img_dir.iterdir()):
            if p.suffix.lower() in IMG_EXT:
                shutil.copy2(p, dst / p.name)
                cap = p.stem.replace("_", " ")
                images.append({"src": f"img/{slug}/{p.name}", "caption": cap})
    crawler = _load(run / "crawler.json") or {}
    for u in crawler.get("image_urls", []) or []:
        images.append({"src": u, "caption": "법원 경매정보 사진"})
    geo = _load(run / "geo.json")
    raw_case = _load(run / "raw" / "get_case.json") or {}
    op_out = {}
    for a, o in (d.get("opinions") or {}).items():
        op_out[a] = {
            "verdict": o.get("verdict"), "summary": o.get("summary"),
            "findings": [{"topic": f.get("topic"), "claim": f.get("claim"),
                          "cites": [{"id": x.get("id"), "verified": bool(x.get("verified"))} for x in f.get("citations", []) or []]}
                         for f in (o.get("findings") or [])[:12]],
            "required_checks": o.get("required_checks", []) or [],
            "extra_premium": o.get("extra_premium"),
        }
    return {
        "key": run.name, "case_no": m.get("case_no"), "court": m.get("court"), "item_no": m.get("item_no"),
        "address": m.get("address"), "sale_date": m.get("sale_date"), "data_as_of": m.get("data_as_of"),
        "ptype": (m.get("ptype") or v.get("ptype") or {}).get("class"),
        "ptype_raw": (v.get("ptype") or {}).get("raw"),
        "area_m2": (raw_case.get("case") or {}).get("area_m2"),
        "appraisal": (raw_case.get("case") or {}).get("appraisal_price"),
        "min_bid": (raw_case.get("case") or {}).get("min_bid_price"),
        "fail_count": (raw_case.get("case") or {}).get("fail_count"),
        "rights_badge": (raw_case.get("case") or {}).get("rights_badge"),
        "verdict": d["verdict"], "reasons": d.get("reasons", []),
        "cash_tier": c.get("cash_tier"), "need_cash": c.get("need_cash_at_min_bid"), "tier_cash": c.get("tier_cash"),
        "tier_ceilings": c.get("tier_ceilings") or [],
        "ceiling": c.get("ceiling"), "feasible": c.get("feasible"), "binding": c.get("binding_constraint"),
        "ceiling_reasons": c.get("reasons", []), "required_return": c.get("required_return"),
        "break_even": c.get("break_even_bid"), "vs_estimate": (c.get("vs_estimate") or {}).get("text"),
        "range": m.get("estimate_range") or {}, "sale_prob": m.get("sale_probability_pct"),
        "scenarios": c.get("rights_scenarios", []), "tax_path": c.get("tax_path") or {},
        "exit_options": (c.get("at_ceiling") or {}).get("exit_options") or (c.get("tax_path") or {}).get("options") or [],
        "best_exit": (c.get("at_ceiling") or {}).get("best_exit"), "after_tax_profit": (c.get("at_ceiling") or {}).get("profit"),
        "min_after_tax_profit": c.get("min_after_tax_profit"), "pre_balance_gate": d.get("pre_balance_gate") or {},
        "loan_basis": ((c.get("cost_model") or {}).get("sources") or {}).get("loan"),
        "sensitivity": c.get("sensitivity", []),
        "fair_value": v.get("fair_value"), "value_low": v.get("low"), "value_high": v.get("high"),
        "value_conf": v.get("confidence"), "anchors": v.get("anchors", [])[:12], "value_flags": v.get("flags", []),
        "location": {"score": loc.get("score"), "components": loc.get("components", []), "notes": loc.get("notes", []),
                     "penalties": loc.get("penalties", [])[:10], "source": (loc.get("regime") or {}).get("source")},
        "rights": {"baseline_radar": r.get("baseline_radar"), "baseline_ours": r.get("baseline_ours"),
                   "baseline_agree": r.get("baseline_agree"), "rights": r.get("rights", []),
                   "occupants": r.get("occupants", []), "eviction": r.get("eviction", {}), "issues": r.get("issues", [])},
        "findings": [{"severity": f["severity"], "title": f["title"], "detail": f["detail"], "waived_by": f.get("waived_by"),
                      "story": f.get("story")} for f in d["document_risk"].get("findings", [])],
        "opinions": op_out, "checks": d.get("open_checks", []),
        "source_texts": d.get("source_texts") or {},
        "post_bid": d.get("post_bid") or {},
        "liquidity": d.get("liquidity") or {},
        "remark": next((t["text"] for t in (d.get("source_texts") or {}).get("texts", []) if t["source"] == "매각물건명세서"), None),
        "images": images, "geo": geo,
        "links": {"detail": m.get("detail_url"), "appraisal_pdf": crawler.get("appraisal_pdf"),
                  "sale_spec": crawler.get("saleItem_url")},
    }


def build(runs: Path, out: Path, naver_key: str | None = None) -> list[dict]:
    out.mkdir(parents=True, exist_ok=True)
    recs = [r for run in sorted(p for p in runs.iterdir() if p.is_dir()) if (r := case_record(run, out))]
    # 필요현금 구간 → 판정 → 상한에서 세후 이익 순(구간별 랭킹)
    recs.sort(key=lambda r: (r.get("tier_cash") or 10**12, VERDICT_ORDER.get(r["verdict"], 9),
                             -(r.get("after_tax_profit") or 0), -(r["ceiling"] or 0)))
    (out / "data.js").write_text("window.CASES = " + json.dumps(recs, ensure_ascii=False) + ";\n", encoding="utf-8")
    cfg = {"provider": "naver" if naver_key else "leaflet", "naverKeyId": naver_key or ""}
    (out / "config.js").write_text("window.MAP_CONFIG = " + json.dumps(cfg) + ";\n", encoding="utf-8")
    shutil.copy2(HERE / "index.html", out / "index.html")
    if (out / "vendor").exists():
        shutil.rmtree(out / "vendor")
    shutil.copytree(HERE / "vendor", out / "vendor")
    return recs


def serve(out: Path, port: int = 8765) -> None:
    import functools
    import http.server
    h = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(out))
    print(f"http://localhost:{port}  (Ctrl+C 로 종료)")
    http.server.ThreadingHTTPServer(("127.0.0.1", port), h).serve_forever()


def naver_key_from_env() -> str | None:
    return os.environ.get("NAVER_MAP_KEY_ID") or os.environ.get("NAVER_MAP_CLIENT_ID")
