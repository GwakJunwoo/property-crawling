"""판정 결과를 사람이 읽는 마크다운 리포트로 만든다. 숫자는 decision.json 값만 쓴다."""
from __future__ import annotations


def _won(x) -> str:
    return "-" if x is None else f"{int(x):,}원"


AGENT_LABEL = {"lawyer": "변호사", "broker": "공인중개사", "risk_manager": "리스크 관리자", "tax": "세무사 겸 회계사"}


def _source_section(st: dict) -> list[str]:
    """원문 우선: 명세서·현황조사 원문을 그대로 → 쉬운 말 해석 → 에이전트별 쟁점."""
    texts = (st or {}).get("texts") or []
    if not texts:
        return ["## 원문 (매각물건명세서·현황조사)", "- 원문 자료 없음(get_court_records 미수집). 요약만으로 판단하지 말 것.", ""]
    L = ["## 원문 (매각물건명세서·현황조사)", f"_{st.get('note')}_", ""]
    for t in texts:
        L.append(f"**[{t['source']}] {t['field']}** `{t['tool']}`")
        L.append("")
        L.append("> " + t["text"].replace("\n", "\n> "))
        if t.get("plain"):
            L.append("")
            L.append("쉬운 말로:")
            L += [f"- {x}" for x in t["plain"]]
        L.append("")
    iss = st.get("agent_issues") or {}
    if iss:
        L.append("### 원문에 대한 에이전트별 쟁점")
        for a, xs in iss.items():
            L.append(f"- **{AGENT_LABEL.get(a, a)}**")
            L += [f"  - {x}" for x in xs]
        L.append("")
    return L


def _post_bid_section(pb: dict) -> list[str]:
    """낙찰 이후 시나리오 트리 — 단계별 갈래·확률·난이도·법·해결 과정."""
    if not pb:
        return []
    L = ["## 낙찰 이후 시나리오와 난이도 점수",
         f"- **종합 난이도 {pb['score']}점({pb['grade']})** · 손실 가능성 {pb.get('loss_level', '-')}"
         + ("" if pb.get("calibrated") else "(가정값 — 실측 보정 전)") + " · "
         f"확률가중 추가비용 {_won(pb['expected_extra_cost'])} · 확률가중 양도세 {_won(pb.get('expected_tax'))} · "
         f"낙찰 후 남는 현금 여유 {_won(pb.get('cash_room_after_bid'))}(한도 {_won(pb.get('cash_cap'))})",
         f"- 기준: {pb['bid_basis_note']} ({_won(pb['bid_basis'])})",
         f"- 가장 가능성 높은 흐름(결합확률 {pb['most_likely_path']['p']:.1%}): " + " → ".join(pb["most_likely_path"]["steps"]),
         f"- 가장 어려운 흐름(결합확률 {pb['worst_path']['p']:.3%}): " + " → ".join(pb["worst_path"]["steps"]),
         f"- _{pb['note']}_", ""]
    for st in pb["stages"]:
        L.append(f"### {st['title']} — {st['score']}점({st['grade']}, 가중치 {st['weight']:.0%})")
        L.append(f"관련 법(원문 검증 전): {', '.join(st['laws'])}")
        L.append("")
        L.append("| 갈래 | 확률(가정) | 난이도 | 기간 | 추가비용 | 메모 |")
        L.append("|---|---:|---:|---:|---:|---|")
        for b in st["branches"]:
            L.append(f"| {b['name']} | {b['p']:.0%} | {b['difficulty']} | {str(b['months']) + '개월' if b.get('months') else '-'} | "
                     f"{_won(b.get('cost')) if b.get('cost') else '-'} | {b.get('note') or ''} |")
        L.append("")
        L.append(f"확률 근거: {st['branches'][0]['basis']}")
        L.append("")
        for b in st["branches"]:
            L.append(f"- **{b['name']}** 해결 과정: " + " → ".join(b["steps"]))
        L.append("")
    return L


def _rights_section(r: dict, c: dict) -> list[str]:
    """권리분석 — 리포트의 중심. 말소기준 → 권리별 인수/소멸 → 점유자·명도 → 시나리오별 손실없는 상한."""
    if not r:
        return []
    L = ["## 권리분석 (핵심)"]
    br, bo = r.get("baseline_radar") or {}, r.get("baseline_ours") or {}
    L.append(f"- 말소기준권리: 경매레이더 {br.get('date')} {br.get('basis') or ''} / 등기 재계산 {bo.get('date')} {bo.get('right') or ''} "
             f"→ {'일치' if r.get('baseline_agree') else '**불일치 또는 확인 불가**'}")
    if r.get("rights"):
        L.append("")
        L.append("| 접수일 | 권리 | 금액 | 경매레이더 | 재계산 | 일치 | 비고 |")
        L.append("|---|---|---:|---|---|:-:|---|")
        for x in r["rights"]:
            L.append(f"| {x.get('date')} | {x.get('right')} | {_won(x.get('amount'))} | {x.get('radar_mark') or '-'} | {x.get('our_mark')} | "
                     f"{'✓' if x.get('agree') else '✗'} | {x.get('note') or ''} |")
    if r.get("occupants"):
        L.append("")
        L.append("점유자별 명도 전망 (기간은 잔금일부터, rules/eviction.yaml 가정)")
        L.append("")
        L.append("| 점유자 | 유형 | 대항력(레이더/재계산) | 보증금 | 인도명령 | 협상 지렛대 | 난이도 | 기간(낙관·기본·비관) |")
        L.append("|---|---|---|---:|---|---|---|---|")
        for o in r["occupants"]:
            L.append(f"| {o['name']} | {o['label']} | {o.get('opposable_radar') or '-'}/{o.get('opposable_ours') or '-'} | {_won(o.get('deposit'))} | "
                     f"{o['inducement_order']} | {o['leverage']} | {o['difficulty']} | {'·'.join(str(m) for m in o['months'])}개월 |")
            if o.get("note"):
                L.append(f"|  | ↳ {o['note']} | | | | | | |")
    ev = r.get("eviction") or {}
    if ev:
        L.append(f"- 명도 종합: 가장 어려운 점유자 {ev.get('hardest')} · 난이도 {ev.get('difficulty')} · "
                 f"{ev.get('months_optimistic')}~{ev.get('months_pessimistic')}개월(기본 {ev.get('months_base')}) · 경매레이더 명도비 {_won(ev.get('radar_eviction_cost'))}")
    sc = c.get("rights_scenarios") or []
    if sc:
        L.append("")
        L.append("권리 시나리오별 입찰가 연결: 이 시나리오가 현실이 돼도 손실이 없으려면 얼마 이하로 써야 하나")
        L.append("")
        L.append("| 시나리오 | 인수액 | 보유(개월) | 손실없는 상한 | 최저가 대비 | 최저가 기준 필요현금 | 현금 |")
        L.append("|---|---:|---:|---:|---:|---:|:-:|")
        for x in sc:
            gap = x.get("no_loss_vs_min_bid")
            L.append(f"| {x['label']} | {_won(x['assumed_burden'])} | {x['holding_months']} | {_won(x.get('no_loss_ceiling'))} | "
                     f"{'-' if gap is None else f'{gap:+,}'} | {_won(x.get('own_cash_at_min_bid'))} | {'✓' if x.get('cash_ok_at_min_bid') else '✗'} |")
    for it in r.get("issues", []):
        L.append(f"- [{it['severity']}] {it['code']}: {it['message']}")
    L.append("")
    return L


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
    lq = d.get("liquidity") or {}
    if lq:
        L += ["## 환금성(유동성)", f"- **{lq.get('score')}점 · {lq.get('gate')}** — {lq.get('reason')}",
              f"- 같은 건물 마지막 거래: {lq.get('same_building_last_trade') or '확인 불가'} (날짜 있는 거래 {lq.get('same_building_trades_dated')}건, 날짜 없는 {lq.get('same_building_trades_undated')}건)",
              f"- 인근 12개월 날짜 있는 거래 {lq.get('nearby_trades_12m_dated')}건 · 날짜 없는 인근 사례 {lq.get('nearby_trades_undated')}건 · 경매 낙찰 12개월 {lq.get('auction_sold_12m')}건",
              *[f"- 근거: {e}" for e in lq.get("evidence") or []], f"- _{lq.get('note')}_", ""]
    L += _source_section(d.get("source_texts") or {})
    L += _rights_section(d.get("rights") or {}, c)
    L += _post_bid_section(d.get("post_bid") or {})
    L.append("## 입찰가")
    rng = m.get("estimate_range") or {}
    L.append(f"- 경매레이더 예상 범위: {rng.get('text', '없음')} ({rng.get('basis', '')}) — 예상이며 낙찰가를 보장하지 않습니다.")
    if c.get("feasible"):
        L.append(f"- **내 입찰상한(세후): {_won(c['ceiling'])}** (제약: {c['binding_constraint']}, 최소 세후 이익 {_won(c.get('min_after_tax_profit'))}, "
                 f"요구수익률 {c['required_return']:.1%} = 목표 + 리스크 프리미엄 {c['risk_premium']:.1%})")
        L.append(f"- 범위 대비: {c['vs_estimate'].get('text')}")
        if c.get("need_cash_at_min_bid") is not None:
            tc = " · ".join(f"현금 {_won(t['cash'])}: 상한 {_won(t['ceiling'])}({t.get('binding') or '-'})" for t in c.get("tier_ceilings") or [])
            L.append(f"- 필요현금 구간: **{c.get('cash_tier')}** (최저가 기준 필요현금 {_won(c['need_cash_at_min_bid'])})" + (f" — {tc}" if tc else ""))
        a = c["at_ceiling"]
        L.append(f"- 상한에서: 총투자 {_won(a['total_investment'])}, 대출 {_won(a['loan'])}, 필요현금 {_won(a['own_cash'])}, 처분가치 {_won(a['exit_value'])}, "
                 f"세후 이익 {_won(a['profit'])} ({a['return']:.1%}, 최선 출구 '{a.get('best_exit')}') · 단기매도 세전 {_won(a.get('pre_tax_profit_short'))}")
        if a.get("exit_options"):
            L.append("")
            L.append("출구 전략 비교(상한 가격 기준, 세후 최선을 고름 · 최대 보유 2.1년)")
            L.append("")
            L.append("| 출구 | 보유 | 세전 | 양도세(지방세 포함) | 세후 | 임대수입 | 세금 근거 |")
            L.append("|---|---:|---:|---:|---:|---:|---|")
            for o in a["exit_options"]:
                if not o.get("feasible"):
                    L.append(f"| {o['name']} | {o['holding_months']}개월 | - | - | - | - | 불가: {o.get('why_not')} |")
                    continue
                L.append(f"| {o['name']} | {o['holding_months']}개월 | {_won(o['pre_tax_profit'])} | {_won(o['tax'])} | **{_won(o['after_tax_profit'])}** | "
                         f"{_won(o.get('rent_income'))} | {o.get('tax_basis')} |")
            L.append("")
        L.append(f"- 손익분기 입찰가(내 비용 구조): {_won(c.get('break_even_bid'))}")
        src = (c.get("cost_model") or {}).get("sources") or {}
        L.append(f"- 취득세 기준: {src.get('acq_tax_rate')} · 양도차익 세금: {src.get('gain_tax_rate')}")
        L.append(f"- 대출: {src.get('loan')} · 출구 조건: {src.get('exit_plan')}")
    else:
        L.append("- 내 입찰상한: 계산 불가")
        for r in c.get("reasons", []):
            L.append(f"  - {r}")
    sens = c.get("sensitivity") or []
    if sens:
        cashes = sorted({r["cash"] for r in sens})
        ltvs = sorted({r["ltv"] for r in sens})
        L.append("")
        L.append("민감도: 가용현금 × 대출비율(LTV)별 입찰상한 (— = 최저가에서도 불가)")
        L.append("| 가용현금 \\ LTV | " + " | ".join(f"{x:.0%}" for x in ltvs) + " |")
        L.append("|---|" + "---:|" * len(ltvs))
        for cs in cashes:
            row = {r["ltv"]: r["ceiling"] for r in sens if r["cash"] == cs}
            L.append(f"| {cs:,} | " + " | ".join("—" if row.get(x) is None else f"{row[x]:,}" for x in ltvs) + " |")
        L.append("")
    tp = c.get("tax_path") or {}
    if tp:
        L.append(f"- 유형별 세금 경로({tp.get('class')}, 세법상 주택 {tp.get('housing_for_tax')}): 취득 {(tp.get('path') or {}).get('acq')} / 양도 {(tp.get('path') or {}).get('gain')}")
        L.append(f"  - 세율 검증: {tp.get('verified_basis')}" + (f" · 세부요건 미확인: {', '.join(tp.get('partial') or [])}" if tp.get("partial") else ""))
        L.append(f"  - {tp.get('note')}")
    dep = c.get("deposit") or {}
    if dep:
        L.append(f"- 입찰보증금: {_won(dep.get('amount'))} ({dep.get('basis')})")
    g = d.get("pre_balance_gate") or {}
    if g:
        L.append("")
        L.append(f"### 낙찰~잔금 확인 게이트 (잔금 전 최대 손실 = 입찰보증금 {_won(g.get('max_loss_before_balance'))})")
        L.append(f"- {g.get('rule')}")
        for t in g.get("tail_options") or []:
            L.append(f"- {t['scenario']}: 추가 인수 {_won(t['extra_burden'])} → 잔금 전에 알면 손실 {_won(t['loss_if_found_before_balance'])}({t['if_found_before_balance']}), "
                     f"잔금 뒤에 알면 {_won(t['loss_if_found_after_balance'])}")
        for ck in g.get("checks") or []:
            L.append(f"- [ ] {ck}")
    L.append(f"- {c.get('disclaimer', '')}")
    L.append("")
    pt = (v.get("ptype") or {})
    L.append(f"## 적정가치(매물 가치) — 유형: {pt.get('class')} ({pt.get('raw')})")
    L.append(f"- 중앙값 {_won(v.get('fair_value'))} · 밴드 {_won(v.get('low'))} ~ {_won(v.get('high'))} · 신뢰도 {v.get('confidence')} · 편차 {v.get('dispersion')}")
    L.append("")
    L.append("| 앵커 | 금액 | 가중치 | 경과(월) | 비고 |")
    L.append("|---|---:|---:|---:|---|")
    for an in v.get("anchors", []):
        L.append(f"| {an['name']} | {an['value']:,} | {an['weight']} | {an['age_months']} | {an['note']} |")
    for f in v.get("flags", []):
        L.append(f"- [{f['severity']}] {f['message']}")
    rent = v.get("rent") or {}
    if rent.get("jeonse_n") or rent.get("wolse_n"):
        L.append(f"- 임대 실거래(자체 수집): 전세 {rent.get('jeonse_n')}건 중앙 {_won(rent.get('jeonse_median'))}"
                 f"{' · 전세가율 ' + format(rent['jeonse_ratio'], '.0%') if rent.get('jeonse_ratio') else ''}, "
                 f"월세 {rent.get('wolse_n')}건 중앙 {_won(rent.get('wolse_deposit_median'))}/{_won(rent.get('wolse_rent_median'))}")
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
