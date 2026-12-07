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

REVIEW 해소는 변호사·리스크 관리자 의견의 resolved_findings 로만 가능하고,
법령·판례 인용이 있다면 모두 verified=true(korean-law 로 원문 확인)여야 인정한다.
"""
from __future__ import annotations

import json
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
    liquidity: dict = field(default_factory=dict)     # 환금성 게이트(같은 건물·인근 최근 거래)      # 낙찰 이후 시나리오 트리·확률가중 난이도 점수  # 명세서·현황조사 원문 + 쉬운 말 해석 + 에이전트 쟁점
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


def _resolution_valid(res: dict) -> tuple[bool, str]:
    if not res.get("basis"):
        return False, "해소 근거(basis) 없음"
    cites = res.get("citations") or []
    bad = [c for c in cites if not c.get("verified")]
    if bad:
        return False, f"검증 안 된 인용 {len(bad)}건"
    return True, ""


def decide(b: CaseBundle, p: InvestorProfile, opinions: dict | None = None, today: date | None = None) -> Decision:
    opinions = opinions or {}
    v = valuation.analyze(b, today, (opinions.get("broker") or {}).get("extra_anchors"))
    loc = location.analyze(b, p.strategy)
    ra = rights_mod.analyze(b)  # 권리분석이 먼저: 이후 모든 모듈이 이 결과를 받는다
    dr = document_risk.analyze(b, p, today, rights=ra)

    # REVIEW 해소 처리
    resolved, rejected = [], []
    for agent in RESOLVERS:
        for res in (opinions.get(agent) or {}).get("resolved_findings", []) or []:
            ok, why = _resolution_valid(res)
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
        ok, why = _resolution_valid(ov)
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
    if not bc.feasible and p.cash_stretch and p.cash_stretch > p.cash_available:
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
    if bc.feasible and cash_tier == "기본" and bc.binding == "가용현금" and p.cash_stretch and p.cash_stretch > p.cash_available:
        bs = funding.solve(b, replace(p, cash_available=p.cash_stretch), v, dr, extra_premium=extra, rights=ra,
                           with_sensitivity=False)
        if bs.feasible:
            stretch_ref = {"cash": p.cash_stretch, "ceiling": bs.ceiling, "binding": bs.binding}

    ceiling = bc.to_dict()
    ceiling["cash_tier"] = cash_tier
    ceiling["cash_note"] = cash_note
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
        reasons.append(f"[현금 추가 필요] {cash_note}")
    if p.strategy == "단기매도" and verdict == "입찰" and "gain_tax_rate" not in p.extras:
        verdict = "조건부"
        reasons.append("단기매도 전략인데 양도세가 반영되지 않았습니다(세무사 agent 검증 필요)")
    missing_agents = [a for a in AGENTS if a not in opinions]
    if missing_agents and verdict == "입찰":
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
        },
    )
    from .analysis import liquidity as liquidity_mod
    dec.liquidity = liquidity_mod.analyze(b, today)
    rel = [o.get("relation") or "" for o in (b.get("get_court_records", "status_survey.occupancy") or [])]
    dec.post_bid = post_bid_mod.build(dec.to_dict(), rel, p.loan_rate, b.case.get("min_bid_price"))
    return dec


def _tax_path(b, p, v, dr, extra, ra, bc) -> dict:
    """유형별 세금 경로와 '참고용(미검증) 세후 상한'.

    양도세율은 세무사 agent 가 검증된 인용으로 줄 때만 공식 상한에 들어간다. 그 전까지는
    유형·보유기간(프로필+명도 기본)으로 법정 단기세율 경로를 찾아 참고 상한을 따로 보여준다."""
    pt = classify(b.case.get("property_type"))
    hold = bc.cost_model.holding_months if bc.cost_model else p.holding_months
    ref = pt.cfg.get("gain_tax_ref") or {}
    housing = pt.cfg.get("housing")
    if housing == "maybe":
        housing = any(f.code == "OFFICETEL_HOUSING_USE" for f in dr.findings)
    key = "lt1y" if hold < 12 else "lt2y" if hold < 24 else "ge2y"
    rate = ref.get(key) if housing or pt.name not in ("오피스텔",) else ref.get(f"non_housing_{key}", ref.get(key))
    out = {"class": pt.name, "housing_for_tax": housing, "path": pt.cfg.get("tax_path"), "holding_months": hold,
           "bracket": key, "reference_gain_tax_rate": rate, "verified": "gain_tax_rate" in p.extras,
           "note": "참고 세율은 법정 단기양도 세율 경로(지방소득세 포함 근사)이며 검증 전입니다. 공식 상한에는 반영하지 않습니다."}
    if rate is not None and "gain_tax_rate" not in p.extras and bc.cost_model:
        p2 = replace(p, extras={**p.extras, "gain_tax_rate": rate, "gain_tax_rate_basis": f"참고(미검증) {pt.name} {key}"})
        r = funding.solve(b, p2, v, dr, extra_premium=extra, with_sensitivity=False, rights=ra)
        out["provisional_ceiling"] = r.ceiling
        out["provisional_feasible"] = r.feasible
    return out
