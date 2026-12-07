"""판정 결과를 사람이 읽는 마크다운 리포트로 만든다. 숫자는 decision.json 값만 쓴다."""
from __future__ import annotations


def _won(x) -> str:
    return "-" if x is None else f"{int(x):,}원"


def render(d: dict) -> str:
    m = d["meta"]
    c = d["ceiling"]
    v = d["valuation"]
    loc = d["location"]
    dr = d["document_risk"]
    L: list[str] = []
    L.append(f"# {m['court']} {m['case_no']} — 판정: **{d['verdict']}**")
    L.append("")
    L.append(f"{m.get('address', '')} · 매각기일 {m.get('sale_date')} · 데이터 기준 {m.get('data_as_of')} · 출처 경매레이더")
    L.append(f"상세: {m.get('detail_url')}")
    L.append("")
    L.append("## 결론과 이유")
    for r in d["reasons"]:
        L.append(f"- {r}")
    L.append("")
    L.append("## 입찰가")
    rng = m.get("estimate_range") or {}
    L.append(f"- 경매레이더 예상 범위: {rng.get('text', '없음')} ({rng.get('basis', '')}) — 예상이며 낙찰가를 보장하지 않습니다.")
    if c.get("feasible"):
        L.append(f"- **내 입찰상한: {_won(c['ceiling'])}** (제약: {c['binding_constraint']}, 요구수익률 {c['required_return']:.1%} = 목표 + 리스크 프리미엄 {c['risk_premium']:.1%})")
        L.append(f"- 범위 대비: {c['vs_estimate'].get('text')}")
        a = c["at_ceiling"]
        L.append(f"- 상한에서: 총투자 {_won(a['total_investment'])}, 대출 {_won(a['loan'])}, 필요현금 {_won(a['own_cash'])}, 처분가치 {_won(a['exit_value'])}, 예상차익 {_won(a['profit'])} ({a['return']:.1%})")
        L.append(f"- 손익분기 입찰가(내 비용 구조): {_won(c.get('break_even_bid'))}")
        src = (c.get("cost_model") or {}).get("sources") or {}
        L.append(f"- 취득세 기준: {src.get('acq_tax_rate')} · 양도차익 세금: {src.get('gain_tax_rate')}")
    else:
        L.append("- 내 입찰상한: 계산 불가")
        for r in c.get("reasons", []):
            L.append(f"  - {r}")
    dep = c.get("deposit") or {}
    if dep:
        L.append(f"- 입찰보증금: {_won(dep.get('amount'))} ({dep.get('basis')})")
    L.append(f"- {c.get('disclaimer', '')}")
    L.append("")
    L.append("## 적정가치(매물 가치)")
    L.append(f"- 중앙값 {_won(v.get('fair_value'))} · 밴드 {_won(v.get('low'))} ~ {_won(v.get('high'))} · 신뢰도 {v.get('confidence')} · 편차 {v.get('dispersion')}")
    L.append("")
    L.append("| 앵커 | 금액 | 가중치 | 경과(월) | 비고 |")
    L.append("|---|---:|---:|---:|---|")
    for an in v.get("anchors", []):
        L.append(f"| {an['name']} | {an['value']:,} | {an['weight']} | {an['age_months']} | {an['note']} |")
    for f in v.get("flags", []):
        L.append(f"- [{f['severity']}] {f['message']}")
    liq = v.get("liquidity") or {}
    if liq.get("similar_sold_n"):
        L.append(f"- 유동성 신호: 유사 낙찰 {liq['similar_sold_n']}건, 감정가 대비 중앙 {liq['similar_sold_ratio_median_pct']}%, 보통 {liq['similar_fail_count_median']}회 유찰 후 매각 (가치 앵커로 쓰지 않음)")
    L.append("")
    L.append(f"## 입지 — {loc.get('score')}점 ({loc.get('strategy')} 기준)")
    L.append("| 항목 | 점수 | 가중치 | 원자료 |")
    L.append("|---|---:|---:|---|")
    for comp in loc.get("components", []):
        L.append(f"| {comp['label']} | {comp['score']} | {comp['weight']} | {comp['raw']} |")
    pen = sum(p.get("points", 0) for p in loc.get("penalties", []))
    if pen:
        L.append(f"- 감점 합계 {pen:.1f}점: " + ", ".join(f"{p['kind']} {p.get('distance_m', '')}m" for p in loc["penalties"][:8]))
    for n in loc.get("notes", []):
        L.append(f"- {n}")
    if loc.get("regime", {}).get("regulated_areas"):
        L.append(f"- 규제: {', '.join(loc['regime']['regulated_areas'])}")
    L.append("")
    L.append(f"## 서류상 위험 (최악: {dr.get('worst')})")
    for f in dr.get("findings", []):
        tag = f" ~~해소~~ ({f['waived_by']})" if f.get("waived_by") else ""
        L.append(f"- **[{f['severity']}] {f['title']}**{tag}: {f['detail']}")
        if f.get("story"):
            L.append(f"  - 실패 시나리오: {f['story']}")
    L.append("")
    if d.get("opinions"):
        L.append("## 에이전트 의견")
        for a, o in d["opinions"].items():
            L.append(f"### {a} — {o.get('verdict')}")
            L.append(o.get("summary", ""))
            if a == "tax":
                L.append("_세무사 agent 의견은 TaxDoctor 등 참고자료 기반 실무 참고용이며 공식 세법 해석이나 세무 자문이 아닙니다._")
            for fi in o.get("findings", [])[:10]:
                cites = "; ".join(f"{c.get('id')}{'✓' if c.get('verified') else '✗미검증'}" for c in fi.get("citations", []))
                L.append(f"- {fi.get('claim')}" + (f" ({cites})" if cites else ""))
        L.append("")
    if d.get("rejected_resolutions"):
        L.append("## 인정되지 않은 위험 해소 주장")
        for r in d["rejected_resolutions"]:
            L.append(f"- {r['agent']} → {r.get('code')}: {r['rejected_because']}")
        L.append("")
    L.append("## 입찰 전 해야 할 일")
    for ch in d.get("open_checks", []):
        L.append(f"- [ ] {ch}")
    L.append("")
    L.append("> 이 리포트는 경매레이더 데이터와 본인 조건으로 만든 분석이며 투자 권유나 법률 자문이 아닙니다. 권리 표시는 경매레이더 판정이고 안전을 보장하지 않습니다.")
    return "\n".join(L) + "\n"
