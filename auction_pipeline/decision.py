"""토탈 오케스트레이션의 결정론적 판정부.

LLM 에이전트(변호사·공인중개사·리스크 관리자)의 의견 JSON 과 분석 모듈 결과를
합쳐 최종 판정(입찰 / 조건부 / 패스)과 입찰상한을 낸다. 규칙은 고정돼 있어서
같은 입력이면 같은 결론이 나온다(트랙레코드 채점 가능).

판정 규칙(위에서부터 먼저 걸리는 것)
1. 활성 KILL 위험 → 패스
2. 어떤 에이전트든 STOP → 패스
3. 입찰상한 계산 불가(현금·수익률 미충족) → 패스
4. 입지 점수 < 프로필 하한 → 패스
5. 해소되지 않은 REVIEW 위험 → 조건부(체크리스트 완료 전 입찰 금지)
6. 그 외 → 입찰(상한 이하)

REVIEW 해소 규칙(리뷰 P0-3)
- 에이전트 해소는 근거(basis)와 인용 1건 이상이 필요하다. 인용 0건 해소는 거부한다.
- 인용의 verified=true 는 에이전트 자기신고로 인정하지 않는다. 오케스트레이터가 실제로 부른
  검증 도구(TaxDoctor verify_citations·korean-law verify_citations·원문 조회)의 결과를
  raw/citation_checks.json 에 남기고, 그 파일에 ok 로 있는 인용만 '검증됨'으로 본다.
- 권리·인수액 계열 REVIEW(HUMAN_ONLY)는 에이전트가 해소할 수 없다. 사람이 원문을 보고
  raw/human_checks.json 에 문서명과 함께 적어야 해소된다.
- 에이전트끼리 같은 권리에 대해 결론('인수'/'소멸')이 갈리면 AGENT_CONFLICT(REVIEW, 사람 해소)를 올린다.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path

from .analysis import document_risk, funding, location, rights as rights_mod, valuation
from .analysis import source_texts as source_texts_mod
from .analysis import post_bid as post_bid_mod
from .bundle import CaseBundle
from .ptype import classify
from .profile import InvestorProfile

AGENTS = ("lawyer", "broker", "risk_manager", "tax")
RESOLVERS = ("lawyer", "risk_manager", "tax")
VERDICTS = ("GO", "CAUTION", "STOP")
TAX_OVERRIDES = ("acq_tax_rate", "gain_tax_rate")
# 사람 확인으로만 해소되는 REVIEW(에이전트 해소 거부). 낙찰자 현금을 직접 움직이는 권리·인수액 계열.
HUMAN_ONLY = ("RADAR_BURDEN_UNDERSTATED", "DIVIDEND_DEMAND_UNVERIFIED", "TAIL_EXCEEDS_CASH", "UNDERTAKING_TAIL_EXCEEDS_CASH",
              "OPPOSABILITY_DISAGREE", "DISTRIBUTION_UNMATCHED", "BASELINE_MISMATCH", "RIGHT_MARK_DISAGREE",
              "AGENT_CONFLICT", "UNDERTAKING_PARTY_MISMATCH", "BURDEN_RESOLVED_BY_UNDERTAKING")
_RIGHT_KEYS = ("임차권", "전세권", "근저당", "저당", "가압류", "압류", "가처분", "가등기", "지상권", "지역권", "환매", "경매개시", "확약")


@dataclass
class Decision:
    verdict: str
    reasons: list[str]
    ceiling: dict
    valuation: dict
    location: dict
    document_risk: dict
    opinions: dict
    rights: dict = field(default_factory=dict)
    source_texts: dict = field(default_factory=dict)
    post_bid: dict = field(default_factory=dict)
    liquidity: dict = field(default_factory=dict)     # 환금성 게이트(같은 건물·인근 최근 거래)
    pre_balance_gate: dict = field(default_factory=dict)  # 낙찰~잔금 사이 확인 게이트(잔금 전 최대 손실 = 입찰보증금)
    open_checks: list[str] = field(default_factory=list)
    resolved: list[dict] = field(default_factory=list)
    rejected_resolutions: list[dict] = field(default_factory=list)
    meta: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return self.__dict__.copy()


def load_opinions(root: Path) -> dict:
    out = {}
    d = root / "opinions"
    if d.is_dir():
        for a in AGENTS:
            p = d / f"{a}.json"
            if p.exists():
                o = json.loads(p.read_text(encoding="utf-8"))
                validate_opinion(a, o)
                out[a] = o
    return out


def validate_opinion(agent: str, o: dict) -> None:
    """에이전트 의견 스키마 검사. 어기면 조용히 넘기지 않고 실패시킨다."""
    errs = []
    if o.get("verdict") not in VERDICTS:
        errs.append(f"verdict 는 {VERDICTS} 중 하나")
    if not isinstance(o.get("summary"), str):
        errs.append("summary(str) 필요")
    for i, f in enumerate(o.get("findings", []) or []):
        if "claim" not in f:
            errs.append(f"findings[{i}].claim 필요")
        for j, c in enumerate(f.get("citations", []) or []):
            if "id" not in c or "verified" not in c:
                errs.append(f"findings[{i}].citations[{j}] 에 id·verified 필요")
    ep = o.get("extra_premium")
    if ep is not None and not (0 <= float(ep) <= 0.10):
        errs.append("extra_premium 은 0~0.10")
    if errs:
        raise ValueError(f"{agent} 의견 스키마 오류: " + "; ".join(errs))


def _norm_cite(x: str | None) -> str:
    return re.sub(r"\s+", "", x or "")


def verified_citation_ids(b: CaseBundle) -> set[str]:
    """오케스트레이터가 실제 검증 도구로 확인한 인용 id(raw/citation_checks.json 의 ok=true)."""
    return {_norm_cite(c.get("id")) for c in (b.get("citation_checks", "checks", []) or [])
            if c.get("ok") is True and c.get("tool")}


def _resolution_valid(res: dict, verified_ids: set[str] | None = None) -> tuple[bool, str]:
    if not res.get("basis"):
        return False, "해소 근거(basis) 없음"
    cites = res.get("citations") or []
    if not cites:
        return False, "인용 0건 — 근거 문장만으로는 해소할 수 없음"
    bad = [c for c in cites if not c.get("verified")]
    if bad:
        return False, f"검증 안 된 인용 {len(bad)}건"
    verified_ids = verified_ids or set()
    unbacked = [c.get("id") for c in cites if _norm_cite(c.get("id")) not in verified_ids]
    if unbacked:
        return False, f"검증 기록(raw/citation_checks.json)에 없는 인용: {', '.join(str(x) for x in unbacked)} — verified 자기신고는 인정하지 않음"
    return True, ""


def _right_key(text: str | None) -> tuple | None:
    t = text or ""
    m = re.search(r"(\d{4})[.\-/]?\s*(\d{1,2})[.\-/]?\s*(\d{1,2})", t)
    kind = next((k for k in _RIGHT_KEYS if k in t), None)
    if not m or not kind:
        return None
    return (f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}", kind)


def agent_conflicts(opinions: dict) -> list[dict]:
    """에이전트별 권리 결론(rights_conclusions 또는 findings[].right/conclusion)을 모아 '인수' vs '소멸' 충돌을 찾는다."""
    by_key: dict[tuple, dict[str, str]] = {}
    for agent, o in (opinions or {}).items():
        items = list((o or {}).get("rights_conclusions") or [])
        items += [f for f in (o or {}).get("findings", []) or [] if f.get("right") and f.get("conclusion")]
        for it in items:
            k = _right_key(it.get("right"))
            c = it.get("conclusion")
            if k and c in ("인수", "소멸"):
                by_key.setdefault(k, {})[agent] = c
    out = []
    for k, m in by_key.items():
        if len(set(m.values())) > 1:
            out.append({"right": f"{k[0]} {k[1]}", "conclusions": m})
    return out


def decide(b: CaseBundle, p: InvestorProfile, opinions: dict | None = None, today: date | None = None) -> Decision:
    opinions = opinions or {}
    v = valuation.analyze(b, today, (opinions.get("broker") or {}).get("extra_anchors"))
    loc = location.analyze(b, p.strategy)
    ra = rights_mod.analyze(b)  # 권리분석이 먼저: 이후 모든 모듈이 이 결과를 받는다
    dr = document_risk.analyze(b, p, today, rights=ra)

    # 에이전트 간 권리 결론 충돌 → 사람 확인 REVIEW
    conflicts = agent_conflicts(opinions)
    if conflicts:
        r = document_risk.load_rules()["AGENT_CONFLICT"]
        dr.findings.append(document_risk.Finding(
            "AGENT_CONFLICT", r["severity"], r["title"],
            " / ".join(f"{c['right']}: " + ", ".join(f"{a}={v}" for a, v in c["conclusions"].items()) for c in conflicts),
            [], r.get("story", "").strip(), r.get("legal_topics", []), r.get("checks", [])))

    # 사람 확인(raw/human_checks.json): 문서명·확인자가 있는 REVIEW 해소. KILL 은 입력(사실) 파일로만 바뀐다
    resolved, rejected = [], []
    for hc in b.get("human_checks", "resolved", []) or []:
        targets = [f for f in dr.findings if f.code == hc.get("code") and f.severity == "REVIEW" and not f.waived_by]
        if hc.get("basis") and hc.get("document") and hc.get("checked_by") and targets:
            for f in targets:
                f.waived_by = f"사람 확인({hc['checked_by']}, {hc['document']}): {hc['basis']}"
            resolved.append({"agent": "human", **hc})
        else:
            rejected.append({"agent": "human", **hc, "rejected_because": "basis·document·checked_by 필요 또는 해당 REVIEW 없음"})

    # 에이전트 REVIEW 해소: 인용 1건 이상 + 검증 기록 + HUMAN_ONLY 아님
    vids = verified_citation_ids(b)
    for agent in RESOLVERS:
        for res in (opinions.get(agent) or {}).get("resolved_findings", []) or []:
            if res.get("code") in HUMAN_ONLY:
                rejected.append({"agent": agent, **res, "rejected_because": "권리·인수액 계열은 사람 확인(raw/human_checks.json)으로만 해소"})
                continue
            ok, why = _resolution_valid(res, vids)
            targets = [f for f in dr.findings if f.code == res.get("code") and f.severity == "REVIEW" and not f.waived_by]
            if ok and targets:
                for f in targets:
                    f.waived_by = f"{agent}: {res['basis']}"
                resolved.append({"agent": agent, **res})
            else:
                rejected.append({"agent": agent, **res, "rejected_because": why or "해당 REVIEW 위험 없음(KILL 은 에이전트가 해소 불가)"})

    # 세무사 agent 의 세율 덮어쓰기: 근거와 '검증된' 인용이 있을 때만 반영
    tax_applied, tax_rejected = [], []
    for key, ov in ((opinions.get("tax") or {}).get("cost_overrides") or {}).items():
        ok, why = _resolution_valid(ov, vids)
        if key in TAX_OVERRIDES and ok and ov.get("citations") and isinstance(ov.get("value"), (int, float)):
            p = replace(p, extras={**p.extras, key: float(ov["value"]), f"{key}_basis": f"세무사 agent: {ov['basis']}"})
            tax_applied.append({"key": key, **ov})
        else:
            tax_rejected.append({"agent": "tax", "code": key, **ov,
                                 "rejected_because": why or "인용 없음/허용되지 않는 키/숫자 아님"})
    rejected += tax_rejected

    extra = float((opinions.get("risk_manager") or {}).get("extra_premium") or 0.0)
    bc = funding.solve(b, p, v, dr, extra_premium=extra, rights=ra)

    # 2단계 현금 기준: 기본(cash_available)에서 현금만 부족하고 확장(cash_stretch) 안이면 확장 기준으로 상한을 낸다
    cash_tier, cash_note = "기본", None
    min_bid = b.case.get("min_bid_price") or 0
    tiers = p.tier_bounds()
    need_cash, tier_cash, tier_label, tier_ceilings = None, None, None, []
    if tiers:
        # 필요현금 구간: 최저가 기준 필요현금이 들어가는 가장 낮은 구간 상한을 현금 제약으로 상한을 낸다
        top = funding.solve(b, replace(p, cash_available=tiers[-1]), v, dr, extra_premium=extra, rights=ra,
                            with_sensitivity=False)
        if top.cost_model and min_bid:
            need_cash = top.cost_model.own_cash(min_bid)
        tier_label = p.tier_label(need_cash)
        tier_cash = next((u for u in tiers if need_cash is not None and need_cash <= u), None)
        if tier_cash is not None:
            bc = funding.solve(b, replace(p, cash_available=tier_cash), v, dr, extra_premium=extra, rights=ra)
            for u in tiers:
                if u < tier_cash:
                    continue
                r = bc if u == tier_cash else funding.solve(b, replace(p, cash_available=u), v, dr, extra_premium=extra,
                                                            rights=ra, with_sensitivity=False)
                tier_ceilings.append({"cash": u, "label": p.tier_label(u), "ceiling": r.ceiling, "binding": r.binding})
        else:
            bc = top
        # 구간은 '필요현금'으로만 매긴다(수익 기준 미달로 상한이 없어도 구간은 유지, 마지막 구간을 넘을 때만 '…초과')
        cash_tier = tier_label
        if need_cash is not None:
            cash_note = (f"필요현금 구간 '{tier_label}': 최저가 기준 필요현금 {need_cash:,}원"
                         + (f", 상한은 구간 상한 {tier_cash:,}원 기준" if tier_cash else ""))
    elif not bc.feasible and p.cash_stretch and p.cash_stretch > p.cash_available:
        bc2 = funding.solve(b, replace(p, cash_available=p.cash_stretch), v, dr, extra_premium=extra, rights=ra)
        if bc2.feasible:
            need = bc2.cost_model.own_cash(min_bid) if bc2.cost_model else None
            cash_tier = "확장"
            cash_note = (f"예상보다 현금이 더 필요함: 최저가 기준 필요현금 {need:,}원 > 기본 {p.cash_available:,}원 "
                         f"(고려대상 한도 {p.cash_stretch:,}원 안). 상한은 {p.cash_stretch:,}원 기준")
            bc = bc2
        else:
            cash_tier = "초과"
    elif not bc.feasible:
        cash_tier = "초과"
    stretch_ref = None
    if not tiers and bc.feasible and cash_tier == "기본" and bc.binding == "가용현금" and p.cash_stretch and p.cash_stretch > p.cash_available:
        bs = funding.solve(b, replace(p, cash_available=p.cash_stretch), v, dr, extra_premium=extra, rights=ra,
                           with_sensitivity=False)
        if bs.feasible:
            stretch_ref = {"cash": p.cash_stretch, "ceiling": bs.ceiling, "binding": bs.binding}

    ceiling = bc.to_dict()
    ceiling["cash_tier"] = cash_tier
    ceiling["cash_note"] = cash_note
    ceiling["need_cash_at_min_bid"] = need_cash
    ceiling["tier_cash"] = tier_cash if tiers else (p.cash_stretch if cash_tier == "확장" else p.cash_available)
    ceiling["tier_ceilings"] = tier_ceilings   # 위 구간들의 현금 상한별 입찰상한(현금을 더 넣으면 상한이 얼마나 오르나)
    ceiling["stretch_ceiling"] = stretch_ref  # 기본 현금으로 상한이 묶일 때, 고려대상 현금 기준 참고 상한
    ceiling["tax_path"] = _tax_path(b, p, v, dr, extra, ra, bc)

    reasons: list[str] = []
    kills = dr.by_severity("KILL")
    reviews = dr.by_severity("REVIEW")
    stops = [a for a, o in opinions.items() if (o or {}).get("verdict") == "STOP"]
    if kills:
        verdict = "패스"
        reasons += [f"[KILL] {f.title}: {f.detail}" for f in kills]
    elif stops:
        verdict = "패스"
        reasons += [f"[STOP] {a}: {opinions[a].get('summary', '')}" for a in stops]
    elif not bc.feasible:
        verdict = "패스"
        reasons += [f"[자금/수익] {r}" for r in bc.reasons]
    elif loc.score is not None and loc.score < p.min_location_score:
        verdict = "패스"
        reasons.append(f"[입지] 점수 {loc.score:.1f} < 하한 {p.min_location_score}")
    elif reviews:
        verdict = "조건부"
        reasons += [f"[REVIEW] {f.title}: {f.detail}" for f in reviews]
    elif cash_tier == "확장":
        verdict = "조건부"
    else:
        verdict = "입찰"
        reasons.append(f"모든 gate 통과. 입찰상한 {bc.ceiling:,}원({bc.binding} 제약)")

    if cash_note:
        reasons.append(f"[현금 구간] {cash_note}" if tiers else f"[현금 추가 필요] {cash_note}")
    bx = (bc.at_ceiling or {}).get("best_exit")
    if bc.feasible and bx:
        reasons.append(f"[출구] 상한 {bc.ceiling:,}원에서 세후 최선은 '{bx}'(세후 이익 {bc.at_ceiling['profit']:,}원, "
                       f"최소 세후 이익 기준 {p.min_after_tax_profit:,}원)")
        if bx != "단기매도" and verdict == "입찰":
            verdict = "조건부"
            reasons.append("임대 보유 출구가 전제 — 전월세 시세·1세대1주택 요건을 세무사·현장으로 확인한 뒤 입찰")
    missing_agents = [a for a in AGENTS if a not in opinions]
    if missing_agents and verdict != "패스":
        verdict = "조건부"
        reasons.append(f"에이전트 의견 누락: {', '.join(missing_agents)}")

    checks: list[str] = []
    for f in dr.findings:
        if f.severity in ("KILL", "REVIEW", "WARN") and not f.waived_by:
            checks += f.checks
    for o in opinions.values():
        checks += (o or {}).get("required_checks", []) or []
    checks = list(dict.fromkeys(checks))

    dec = Decision(
        verdict=verdict,
        reasons=reasons,
        ceiling=ceiling,
        valuation=v.to_dict(),
        location=loc.to_dict(),
        document_risk=dr.to_dict(),
        opinions=opinions,
        rights=ra.to_dict(),
        source_texts=source_texts_mod.build(b, opinions),
        open_checks=checks,
        resolved=resolved + [{"agent": "tax", "code": t["key"], "basis": t.get("basis")} for t in tax_applied],
        rejected_resolutions=rejected,
        meta={
            "case_no": b.case_no,
            "court": b.case.get("court"),
            "item_no": b.case.get("item_no"),
            "address": b.case.get("address"),
            "sale_date": b.case.get("sale_date"),
            "min_bid_price": b.case.get("min_bid_price"),
            "data_as_of": b.as_of.isoformat() if b.as_of else None,
            "decided_on": (today or date.today()).isoformat(),
            "estimate_range": b.get("estimate_bid", "expected_range"),
            "sale_probability_pct": b.get("estimate_bid", "this_round_sale_probability.probability_pct"),
            "detail_url": b.get("get_case", "detail_url"),
            "radar_risk_flags": b.get("get_case", "risk_flags", []) or [],
            "profile": {k: v for k, v in p.__dict__.items() if k != "extras"},
            "ptype": classify(b.case.get("property_type")).to_dict(),
            "raw_sha256": getattr(b, "raw_sha256", None),
            "raw_partial_transcripts": sorted(t for t, r in b.raw.items() if isinstance(r, dict) and "필드만" in str(r.get("_note", ""))),
        },
    )
    if dr.liquidity is not None:
        dec.liquidity = dr.liquidity   # 판정에 쓴 바로 그 계산(따로 다시 계산하지 않는다)
    else:
        from .analysis import liquidity as liquidity_mod
        dec.liquidity = liquidity_mod.analyze(b, today)
    dec.pre_balance_gate = pre_balance_gate(dec.to_dict(), ra)
    rel = [o.get("relation") or "" for o in (b.get("get_court_records", "status_survey.occupancy") or [])]
    dec.post_bid = post_bid_mod.build(dec.to_dict(), rel, p.loan_rate, b.case.get("min_bid_price"))
    return dec


def _tax_path(b, p, v, dr, extra, ra, bc) -> dict:
    """유형별 세금 경로와 출구 전략 비교표. 세율은 rules/tax_rules.yaml(TaxDoctor 원문 확인)로 공식 상한에 이미 반영된다."""
    from .analysis import exit_plan
    pt = classify(b.case.get("property_type"))
    cm = bc.cost_model
    ctx = cm.exit_ctx if cm else None
    tr = exit_plan.tax_rules()
    out = {"class": pt.name, "path": pt.cfg.get("tax_path"),
           "housing_for_tax": ctx.housing if ctx else pt.cfg.get("housing"),
           "holding_months": cm.holding_months if cm else p.holding_months,
           "verified": True,
           "verified_basis": f"rules/tax_rules.yaml — {tr['checked_via']} {tr['checked_on']}: "
                             + ", ".join(c["id"] for c in tr["citations"] if c.get("ok") is True),
           "partial": [c["id"] for c in tr["citations"] if c.get("ok") == "partial"],
           "one_house_eligible": ctx.one_house_eligible if ctx else None,
           "rent_source": ctx.rent_source if ctx else None,
           "note": "세후 상한이 공식 상한입니다. 임대 출구의 전월세 값·보유 비용·임차인 낀 매도 할인은 가정이 섞여 있습니다."}
    if bc.feasible:
        out["options"] = bc.at_ceiling.get("exit_options")
        out["best_exit"] = bc.at_ceiling.get("best_exit")
    elif cm and b.case.get("min_bid_price"):
        out["options"] = [o.to_dict() for o in cm.exit_options(b.case["min_bid_price"])]
        out["options_at"] = "최저가"
    return out


def pre_balance_gate(d: dict, ra) -> dict:
    """낙찰 → 매각허가 → 잔금 사이의 확인 게이트(리뷰 P0-5).

    잔금을 내기 전까지 최대 손실은 입찰보증금(최저가의 10~20%)이다. 이 기간에 꼬리 위험을 확인하고,
    드러나면 (사유가 되면) 매각불허가 신청·즉시항고를 하거나 보증금을 포기하는 편이 싸다. 잔금 뒤에는 손실 상한이 없다."""
    c = d.get("ceiling") or {}
    dep = (c.get("deposit") or {}).get("amount") or 0
    bs = ra.burden_scenarios
    base = bs["base"]["amount"]
    rows = []
    for key, label in (("undertaking_fails", "확약 실패"), ("tail", "꼬리(배당 0·선순위 인수)")):
        sc = bs.get(key)
        if not sc:
            continue
        extra = sc["amount"] - base
        if extra <= 0:
            continue
        rows.append({"scenario": label, "extra_burden": extra, "deposit": dep,
                     "if_found_before_balance": "보증금 포기가 더 쌈" if extra > dep else "잔금 진행 후 부담 감수 검토",
                     "loss_if_found_before_balance": min(extra, dep), "loss_if_found_after_balance": extra})
    checks = [
        "매각기일 다음 날~매각결정기일(약 7일): 사건 열람(이해관계인)으로 문건접수내역의 배당요구 접수일·자격(임차인/전세권자) 확인",
        "확약서·포기서 원본: 작성자가 등기상 권리자(또는 대위변제한 보증기관) 본인인지, 범위가 미배당 전액인지",
        "전입세대열람(낙찰 후 열람 가능): 명세서에 없는 전입자 확인",
        "은행 대출 확정 한도(방공제·감정가 한도 반영)를 서면으로 받기 — 모자라면 잔금 전에 알 수 있게",
        "위 항목에서 문제가 나오면: 매각불허가 신청(매각결정기일 전)·즉시항고(허가결정 후 7일) 가능 여부를 변호사와 확인",
    ]
    return {"max_loss_before_balance": dep,
            "rule": "잔금 전 최대 손실 = 입찰보증금. 아래 확인 중 하나라도 실패하면 '보증금 포기 vs 잔금 진행' 손익을 다시 계산한다.",
            "tail_options": rows, "checks": checks}
