"""낙찰 이후 시나리오 트리와 확률가중 난이도 점수.

낙찰 → 잔금 → 권리 정리 → 명도 → 매도 → 세금 다섯 단계마다 갈래(branch)를 두고,
각 갈래에 확률·난이도(0~100)·추가 기간·추가 비용·관련 법·해결 과정을 붙인다.

- 확률은 rules/post_bid_scenarios.yaml 의 '가정' 기본값에서 출발해, 사건 자료(명세서 원문,
  점유, 규제, 유동성, 에이전트가 확인한 승계 정황)로 보정한다. 갈래마다 basis 에
  '자료'인지 '가정'인지와 보정 이유를 적는다. 같은 입력이면 같은 점수(결정론적).
- 단계 점수 = Σ p × 난이도, 종합 점수 = 단계 가중합(권리 정리 가중치가 가장 크다).
- 단계끼리는 서로 독립으로 보되, 확약 실패 시 명도가 어려워지는 연결만 반영한다.
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

RULES = Path(__file__).resolve().parent.parent / "rules" / "post_bid_scenarios.yaml"


def _rules() -> dict:
    return yaml.safe_load(RULES.read_text(encoding="utf-8"))


def _norm(p: dict) -> dict:
    s = sum(max(v, 0.0) for v in p.values()) or 1.0
    return {k: round(max(v, 0.0) / s, 4) for k, v in p.items()}


def _grade(score: float) -> str:
    return "쉬움" if score < 25 else "보통" if score < 35 else "어려움" if score < 45 else "매우 어려움"


def _codes(d: dict) -> set[str]:
    return {f["code"] for f in (d.get("document_risk") or {}).get("findings", []) if not f.get("waived_by")}


def _undertaking_structure(d: dict, codes: set[str]) -> tuple[str, str]:
    bs = (d.get("rights") or {}).get("burden_scenarios") or {}
    if not (bs.get("undertaking_fails") or {}).get("amount") and "BURDEN_RESOLVED_BY_UNDERTAKING" not in codes:
        return "no_undertaking_needed", "자료: 확약에 기대는 대항력 임차권 없음"
    lawyer = ((d.get("opinions") or {}).get("lawyer") or {})
    ltxt = " ".join([lawyer.get("summary") or ""] + [f.get("claim") or "" for f in lawyer.get("findings", []) or []])
    spec = " ".join(t["text"] for t in (d.get("source_texts") or {}).get("texts", []) if t["source"] == "매각물건명세서")
    neg = re.search(r"승계인?(?:으로)?\s*(?:권리)?신고(?:된|한)?\s*(?:흔적|기록)?(?:이|도)?\s*없", ltxt)
    pos = re.search(r"승계인으로\s*(?:권리)?신고(?:된|한)\s*것으로\s*(?:보|추정)", ltxt)
    successor = bool(pos) and not neg
    if "UNDERTAKING_PARTY_MISMATCH" in codes and successor:
        return "successor_reported", "자료+가정: 확약 제출자≠등기 임차권자이나 변호사 검토에서 보증기관의 승계인 신고 정황 확인(원문 미확인)"
    if "UNDERTAKING_PARTY_MISMATCH" in codes and not re.search(r"양수인|양도전", spec):
        return "party_mismatch", "자료+가정: 확약 제출자≠등기 임차권자, 승계 신고 미확인"
    if re.search(r"양수인|양도전", spec):
        return "assignee_stated", "자료+가정: 명세서가 확약 제출자를 '임차권자의 양수인'(보증금 채권을 넘겨받은 자)으로 명시"
    if "신청채권자" in spec:
        return "applicant_unnamed", "자료+가정: 명세서가 확약 제출자를 '신청채권자'로만 적음 — 등기 임차권자 본인인지 미확인"
    return "holder_is_submitter", "자료+가정: 확약 제출자가 등기 임차권자와 같음"


def build(d: dict, raw_status_relation: list[str] | None = None, loan_rate: float = 0.05, min_bid: int | None = None) -> dict:
    R = _rules()
    S = R["stages"]
    codes = _codes(d)
    c = d.get("ceiling") or {}
    at = c.get("at_ceiling") or {}
    rights = d.get("rights") or {}
    ev = rights.get("eviction") or {}
    bs = rights.get("burden_scenarios") or {}
    val = d.get("valuation") or {}
    loc = (d.get("location") or {}).get("score")
    bid = at.get("bid") or min_bid
    prof0 = (d.get("meta") or {}).get("profile") or {}
    loan = at.get("loan") or int((min_bid or 0) * (prof0.get("loan_ltv") or 0.6))
    fair = val.get("fair_value") or 0
    profit = at.get("profit")
    prof = (d.get("meta") or {}).get("profile") or {}
    cash_cap = c.get("tier_cash") or prof.get("cash_stretch") or prof.get("cash_available") or 0
    own0 = at.get("own_cash")
    if own0 is None:
        own0 = next((x.get("own_cash_at_min_bid") for x in c.get("rights_scenarios") or [] if x.get("scenario") == "base"), None) or 0
    room = cash_cap - own0   # 상한에서 낙찰 후 남는 현금 여유(고려대상 한도 기준)
    stages: list[dict] = []

    def stage(key, probs, basis, extra):
        st = S[key]
        br = []
        for k, p in probs.items():
            b = st["branches"][k]
            e = extra.get(k, {})
            br.append({"key": k, "name": e.get("name") or b["name"], "p": p, "difficulty": e.get("difficulty", b["difficulty"]), "steps": b["steps"],
                       "basis": e.get("basis") or basis.get(k) or basis.get("_"), "months": e.get("months"),
                       "cost": e.get("cost"), "note": e.get("note")})
        score = round(sum(x["p"] * x["difficulty"] for x in br), 1)
        exp_cost = round(sum(x["p"] * (x["cost"] or 0) for x in br))
        stages.append({"key": key, "title": st["title"], "laws": st["laws"], "branches": br, "score": score,
                       "grade": _grade(score), "expected_extra_cost": exp_cost, "weight": R["stage_weights"][key]})

    # 1) 잔금
    p = dict(S["잔금"]["base_p"])
    why = ["가정: 기본 대출 축소 확률 12%"]
    regulated = bool(codes & {"REGULATED_LENDING", "LAND_PERMIT_ZONE"})
    if regulated:
        p["loan_cut"] = 0.35; why.append("자료: 규제지역(투기과열·조정·토지거래허가) → LTV 하향 가능성 35%로 보정")
    if "LOAN_SMALL_DEPOSIT_DEDUCTION" in codes:
        p["loan_cut"] += 0.10; why.append("자료: 소액임차보증금 공제(방공제) 대상 → +10%p")
    if "BURDEN_RESOLVED_BY_UNDERTAKING" in codes:
        p["loan_cut"] += 0.05; why.append("자료: 선순위 임차권등기가 등기부에 남아 대출 심사 감액 가능 → +5%p")
    p["ok"] = 1.0 - p["loan_cut"] - p["void"]
    p = _norm(p)
    short = round(loan * (1 / 3 if regulated else 0.2))
    stage("잔금", p, {"_": " / ".join(why)},
          {"loan_cut": {"cost": short, "difficulty": 80 if short > room else 55, "note": f"대출 {loan:,}원 중 약 {short:,}원 감액 가정(규제 60%→40% 또는 20% 감액)"
                        + f" → 필요현금 {own0 + short:,}원"
                        + (" — 남는 현금 여유보다 커서 잔금 미납(보증금 몰수) 위험, 난이도 80" if short > room else "")},
           "void": {"cost": 0, "note": "보증금 반환, 기회비용만"}})

    # 2) 권리
    struct, sbasis = _undertaking_structure(d, codes)
    pf = S["권리"]["fail_p_by_structure"][struct]
    tail_p = round(pf * S["권리"]["tail_share_of_fail"], 4)
    open_issues = sorted(codes & {"CO_OWNED_WHOLE_SALE", "SPEC_REMARK_UNKNOWN", "RIGHT_MARK_DISAGREE", "BASELINE_MISMATCH", "BASELINE_UNKNOWN"})
    radar_warn = any("명세서에 주의할 기재" in str(x) for x in (d.get("meta") or {}).get("radar_risk_flags", []) or [])
    if struct != "no_undertaking_needed":
        delay = S["권리"]["delay_p"]
    elif open_issues or radar_warn:
        delay = 0.10
        sbasis += "; 미해소 쟁점(" + ", ".join(open_issues + (["경매레이더 '명세서 주의 기재' 원문 미확인"] if radar_warn else [])) + ") → 정리 지연 10%(가정)"
    else:
        delay = 0.0
    pr = _norm({"valid": 1 - pf - delay, "delay": delay, "fail": pf - tail_p, "tail": tail_p})
    uf = (bs.get("undertaking_fails") or {}).get("amount") or 0
    tl = (bs.get("tail") or {}).get("amount") or 0
    sc = {x["scenario"]: x for x in c.get("rights_scenarios") or []}
    nl_fail = (sc.get("undertaking_fails") or {}).get("no_loss_ceiling")
    stage("권리", pr, {"_": f"{sbasis}. 실패 확률 {pf:.0%}(가정표 '{struct}'), 말소 지연 {delay:.0%}(가정), 꼬리=실패의 10%(가정)"},
          {"delay": {"months": 3, "cost": round(loan * loan_rate / 12 * 3)},
           "fail": {"cost": uf, "difficulty": 95 if uf > room else 85, "note": f"미배당 보증금 {uf:,}원 인수(경매레이더 예상배당 기준)"
                    + (f"; 이 경우 손실 없는 상한 {nl_fail:,}원" if nl_fail else "; 이 경우 손실 없는 상한 없음")
                    + (f"; 남는 현금 여유 {room:,}원보다 커서 추가 자금 조달 필요(난이도 95)" if uf > room else "")},
           "tail": {"cost": tl, "note": f"보증금 거의 전액 {tl:,}원 인수(배당 0 가정)"}})
    p_fail_total = pr.get("fail", 0) + pr.get("tail", 0)

    # 3) 명도
    occ = rights.get("occupants") or []
    rel = raw_status_relation or []
    lease_reg = any(o.get("cls") == "대항력_확약해소" for o in occ)
    if rel and all("점유자 없음" in r or r.strip() == "없음" for r in rel):
        base, b = S["명도"]["base_p_vacant_survey"], "자료: 현황조사 '점유자 없음'"
    elif any("소유자" in r or "채무자" in r for r in rel):
        base, b = S["명도"]["base_p_owner"], "자료: 현황조사 채무자(소유자) 점유 — 인도명령 대상"
    elif any("임차인" in r for r in rel):
        base, b = S["명도"]["base_p_tenant_present"], "자료: 현황조사상 임차인 점유"
    elif lease_reg:
        base, b = S["명도"]["base_p_unknown_with_lease_reg"], "자료+가정: 점유 미상 + 임차권등기(보증금 대위 후 퇴거 사례가 많다는 가정)"
    else:
        base, b = S["명도"]["base_p_unknown"], "가정: 점유 미상"
    hard = {"vacant": 0.0, "negotiate": 0.2, "forced": 0.2, "litigation": 0.6}
    pm = _norm({k: (1 - p_fail_total) * base[k] + p_fail_total * hard[k] for k in base})
    months = {"vacant": 1, "negotiate": ev.get("months_optimistic") or 2, "forced": ev.get("months_base") or 4,
              "litigation": ev.get("months_pessimistic") or 8}
    rc = ev.get("radar_eviction_cost") or 0
    stage("명도", pm, {"_": f"{b}; 확약 실패 확률 {p_fail_total:.0%}만큼 소송 쪽으로 이동. 기간은 rules/eviction.yaml(가정)"},
          {k: {"months": months[k], "cost": round(rc * S["명도"]["branches"][k]["cost_mult"]) if rc else None,
               "note": f"경매레이더 명도비 {rc:,}원 × {S['명도']['branches'][k]['cost_mult']}(가정)" if rc else None} for k in pm})

    # 4) 매도
    ps = dict(S["매도"]["base_p"]); why = ["가정: 기본 55/30/15"]
    adj = 0.0
    if loc is not None and loc >= 85:
        adj += 0.10; why.append(f"자료: 입지 {loc}점 → +10%p")
    elif loc is not None and loc < 70:
        adj -= 0.10; why.append(f"자료: 입지 {loc}점 → -10%p")
    elif loc is None:
        adj -= 0.05; why.append("자료 없음: 입지 점수 없음 → -5%p")
    fails = (val.get("liquidity") or {}).get("similar_fail_count_median")
    if fails is not None and fails >= 4:
        adj -= 0.10; why.append(f"자료: 유사 물건 유찰 중앙 {fails}회 → -10%p")
    if "LAND_PERMIT_ZONE" in codes:
        adj -= 0.10; why.append("자료: 토지거래허가구역(매수인 허가·실거주) → -10%p")
    vflags = {f.get("code") for f in val.get("flags", []) if isinstance(f, dict)}
    if vflags & {"MICRO_UNIT_LIQUIDITY", "VILLA_PRICE_OPACITY"}:
        adj -= 0.05; why.append("자료: 초소형·빌라 가격 불투명 → -5%p")
    lq = d.get("liquidity") or {}
    if lq.get("gate") == "KILL":
        adj -= 0.35; why.append(f"자료: 환금성 KILL — {lq.get('reason')} → -35%p")
    elif lq.get("gate") == "REVIEW":
        adj -= 0.15; why.append(f"자료: 환금성 REVIEW — {lq.get('reason')} → -15%p")
    elif lq.get("score") is not None and lq["score"] >= 70:
        adj += 0.05; why.append(f"자료: 환금성 점수 {lq['score']} → +5%p")
    ps["on_time"] = min(0.85, max(0.05, ps["on_time"] + adj))
    rest = 1 - ps["on_time"]
    ps["discount"], ps["stuck"] = rest * 2 / 3, rest / 3
    ps = _norm(ps)
    sm = S["매도"]["sale_months"]
    stage("매도", ps, {"_": " / ".join(why)},
          {"on_time": {"months": sm["on_time"], "cost": 0},
           "discount": {"months": sm["discount"], "cost": round(fair * 0.10), "note": f"적정가치 {fair:,}원의 10% 할인"},
           "stuck": {"months": sm["stuck"], "cost": round(loan * loan_rate / 12 * 6), "note": "6개월 추가 이자(전월세로 일부 상쇄 가능)"}})

    # 5) 세금: 보유기간 분포 = 잔금 후 명도 개월 + 매도 개월 (명도·매도 독립 가정)
    ph = {"lt1y": 0.0, "lt2y": 0.0, "ge2y": 0.0}
    for mk, mp in pm.items():
        for sk, sp in ps.items():
            h = months[mk] + sm[sk]
            ph["lt1y" if h < 12 else "lt2y" if h < 24 else "ge2y"] += mp * sp
    ph = _norm(ph)
    tp = c.get("tax_path") or {}
    housing = tp.get("housing_for_tax", True) is not False
    rate = {"lt1y": 0.77, "lt2y": 0.66, "ge2y": None} if housing else {"lt1y": 0.55, "lt2y": 0.44, "ge2y": None}
    stage("세금", ph, {"_": "자료+가정: 보유기간 = 명도 개월 + 매도 개월 분포로 계산(세율은 rules/tax_rules.yaml, TaxDoctor 원문 확인"
                        + ("" if housing else ", 비주택 경로: 1년 미만 50%·2년 미만 40% + 지방소득세") + ")"},
          {k: {"cost": round(max(profit or 0, 0) * rate[k]) if rate[k] is not None and profit is not None else None,
               "name": None if housing else {"lt1y": "1년 안에 매도 → 양도세 약 55%(비주택)", "lt2y": "1~2년 사이 매도 → 약 44%(비주택)", "ge2y": "2년 이상 → 기본세율"}[k],
               "note": (f"상한 기준 세전 이익 {profit:,}원 × {rate[k]:.0%}(필요경비 불인정분이 있으면 세금이 더 큼)" if rate[k] is not None and profit is not None else "일반세율·비과세 요건 별도 확인")}
           for k in ph})

    total = round(sum(s["score"] * s["weight"] for s in stages), 1)
    likely = [max(s["branches"], key=lambda x: x["p"]) for s in stages]
    worst = [max(s["branches"], key=lambda x: x["difficulty"]) for s in stages]
    jp = lambda xs: round(__import__("math").prod(x["p"] for x in xs), 4)
    loss_p = round(p_fail_total if (nl_fail is None or (bid and bid > nl_fail)) else pr.get("tail", 0), 4)
    return {
        "bid_basis": bid, "bid_basis_note": "내 입찰상한에서 낙찰됐다고 가정" if at.get("bid") else "최저가에서 낙찰됐다고 가정",
        "cash_room_after_bid": room, "cash_cap": cash_cap,
        "stages": stages, "score": total, "grade": _grade(total),
        "expected_extra_cost": sum(s["expected_extra_cost"] for s in stages if s["key"] != "세금"),
        "expected_tax": next((s["expected_extra_cost"] for s in stages if s["key"] == "세금"), None),
        "loss_probability": loss_p,
        # 리뷰 P1-2: 원장(ledger) 실측이 없으면 숫자 대신 등급으로 보여 준다(가정값의 거짓 정밀도 방지)
        "calibrated": False,
        "loss_level": "낮음" if loss_p < 0.05 else "중간" if loss_p < 0.20 else "높음",
        "loss_probability_note": "확약 실패 시 손실 없는 상한보다 입찰가가 높으면 실패 확률 전체, 아니면 꼬리 확률만 손실로 봄",
        "most_likely_path": {"steps": [f"{s['key']}: {x['name']}" for s, x in zip(stages, likely)], "p": jp(likely)},
        "worst_path": {"steps": [f"{s['key']}: {x['name']}" for s, x in zip(stages, worst)], "p": jp(worst)},
        "note": "확률은 가정표에서 출발해 사건 자료로 보정한 값이며 실측이 아니다(원장 실측 0건 → 등급으로 표시). 단계 독립 가정(확약 실패→명도 악화만 연결). 법 조문은 원문 검증 전.",
    }
