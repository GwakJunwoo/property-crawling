"""서류상 위험 분석.

경매레이더의 권리·임차인·등기·안전점검·법원기록·건축물대장·주변규제 응답 전체를
rules/failure_cases.yaml 의 실패 케이스 라이브러리와 대조한다.

엄밀성 장치
- 경매레이더 risk_flags 중 어떤 규칙으로도 설명되지 않는 문장이 있으면
  UNEXPLAINED_FLAG(REVIEW)로 올린다. 모르는 위험을 조용히 버리지 않는다.
- '기재 없음/자료 없음'은 절대 '문제 없음'으로 바꾸지 않는다(WARN 이상으로 남긴다).
- 각 Finding 은 근거(tool.path=value)를 들고 다닌다.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Callable

import yaml

from ..bundle import CaseBundle, Evidence
from ..profile import InvestorProfile
from ..ptype import classify

RULES = Path(__file__).resolve().parent.parent / "rules" / "failure_cases.yaml"
SEVERITY_ORDER = {"KILL": 3, "REVIEW": 2, "WARN": 1, "INFO": 0}


@dataclass
class Finding:
    code: str
    severity: str
    title: str
    detail: str
    evidence: list[Evidence] = field(default_factory=list)
    story: str = ""
    legal_topics: list[str] = field(default_factory=list)
    checks: list[str] = field(default_factory=list)
    waived_by: str | None = None

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "severity": self.severity,
            "title": self.title,
            "detail": self.detail,
            "evidence": [e.to_dict() for e in self.evidence],
            "story": self.story,
            "legal_topics": self.legal_topics,
            "checks": self.checks,
            "waived_by": self.waived_by,
        }


@dataclass
class DocumentRisk:
    findings: list[Finding]
    liquidity: dict | None = None   # 판정에 쓴 환금성 결과(같은 계산을 화면에도 그대로 쓴다)

    @property
    def worst(self) -> str:
        active = [f for f in self.findings if not f.waived_by]
        return max((f.severity for f in active), key=lambda s: SEVERITY_ORDER[s], default="INFO")

    def by_severity(self, sev: str) -> list[Finding]:
        return [f for f in self.findings if f.severity == sev and not f.waived_by]

    def to_dict(self) -> dict:
        return {"worst": self.worst, "findings": [f.to_dict() for f in self.findings]}


def load_rules(path: Path = RULES) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))["rules"]


def _all_flags(b: CaseBundle) -> list[tuple[str, Evidence]]:
    out = []
    for i, f in enumerate(b.get("get_case", "risk_flags", []) or []):
        out.append((f, Evidence("get_case", f"risk_flags.{i}", f)))
    return out


def analyze(b: CaseBundle, profile: InvestorProfile | None = None, today: date | None = None,
            rules: dict | None = None, mode: str = "full", rights=None) -> DocumentRisk:
    """mode='full' 단건 정밀 분석, mode='screen' 검색 결과(risk_flags 만) 1차 거르기."""
    profile = profile or InvestorProfile()
    rules = rules or load_rules()
    today = today or (b.as_of.date() if b.as_of else date.today())
    hits: list[Finding] = []

    def hit(code: str, detail: str, evidence: list[Evidence] | None = None, severity: str | None = None):
        r = rules[code]
        f = Finding(code, severity or r["severity"], r["title"], detail, evidence or [],
                    r.get("story", "").strip(), r.get("legal_topics", []), r.get("checks", []))
        allow = r.get("allow_if")
        if allow and getattr(profile, allow, False):
            f.waived_by = f"profile.{allow}=true"
        hits.append(f)

    case = b.case

    # ---- 진행 상태·기일
    status = case.get("status")
    if status and status != "진행 중":
        hit("STATUS_NOT_ACTIVE", f"상태: {status}", [b.ev("get_case", "case.status")])
    if b.sale_date and b.sale_date < today:
        hit("SALE_DATE_PASSED", f"매각기일 {b.sale_date} < 분석일 {today}", [b.ev("get_case", "case.sale_date")])

    # ---- 경매레이더 risk_flags 키워드 매칭(설명되지 않는 플래그 추적)
    flags = _all_flags(b)
    explained: set[int] = set()
    for code, r in rules.items():
        kws = r.get("flag_keywords") or []
        matched = [(i, txt, ev) for i, (txt, ev) in enumerate(flags) if any(k in txt for k in kws)]
        for i, _, _ in matched:
            explained.add(i)
        # 임차인 도구가 있으면 인수금액은 금액·한도 기준으로 아래에서 판단한다
        if matched and not (code == "ASSUMED_BURDEN" and b.has("get_tenant_burden")):
            hit(code, " / ".join(t for _, t, _ in matched), [ev for _, _, ev in matched])
    for i, (txt, ev) in enumerate(flags):
        if i not in explained:
            hit("UNEXPLAINED_FLAG", txt, [ev])

    if mode == "screen":
        hits.sort(key=lambda f: -SEVERITY_ORDER[f.severity])
        return DocumentRisk(hits)

    # ---- 임차인·인수금액
    tstate = b.get("get_tenant_burden", "state")
    if not b.has("get_tenant_burden") or tstate == "not_ready":
        hit("TENANT_NOT_ANALYZED", f"get_tenant_burden state={tstate}")
    elif tstate == "unresolvable" or b.get("get_tenant_burden", "assumed_amount.undeterminable"):
        if not any(h.code == "OPPOSABILITY_UNDETERMINABLE" for h in hits):
            hit("OPPOSABILITY_UNDETERMINABLE", "경매레이더 판정: 판별 불가",
                [b.ev("get_tenant_burden", "assumed_amount.undeterminable")])
    else:
        amt_min = b.get("get_tenant_burden", "assumed_amount.at_min_bid_price") or 0
        amt_app = b.get("get_tenant_burden", "assumed_amount.at_appraisal_price") or 0
        worst_amt = max(amt_min, amt_app)
        if worst_amt > profile.max_assumed_burden:
            hit("ASSUMED_BURDEN",
                f"떠안는 금액: 최저가 기준 {amt_min:,}원 / 감정가 기준 {amt_app:,}원 (한도 {profile.max_assumed_burden:,}원)",
                [b.ev("get_tenant_burden", "assumed_amount.at_min_bid_price"),
                 b.ev("get_tenant_burden", "assumed_amount.at_appraisal_price")])
        elif worst_amt > 0:
            hit("ASSUMED_BURDEN", f"떠안는 금액 {worst_amt:,}원(한도 이내) — 총투자에 포함",
                [b.ev("get_tenant_burden", "assumed_amount.at_min_bid_price")], severity="WARN")
        if b.get("get_tenant_burden", "assumed_amount.senior_jeonse_assumed"):
            if not any(h.code == "SENIOR_JEONSE" for h in hits):
                hit("SENIOR_JEONSE", "선순위 전세권 인수", [b.ev("get_tenant_burden", "assumed_amount.senior_jeonse_assumed")])
        if (b.get("get_tenant_burden", "assumed_amount.opposable_tenant")
                and b.get("get_tenant_burden", "assumed_amount.burden_resolved")):
            unpaid = sum((t.get("waived_by_undertaking") or 0)
                         for t in b.get("get_tenant_burden", "expected_distribution.tenants", []) or [])
            remark = next((r.get("text") for r in b.get("get_court_records", "sale_spec_remarks", []) or []
                           if "확약" in (r.get("text") or "")), None)
            hit("BURDEN_RESOLVED_BY_UNDERTAKING",
                f"대항력 임차인 {b.get('get_tenant_burden', 'opposable_count')}명, 확약서로 부담 해소 판정. "
                f"확약으로 포기되는 미배당 보증금(예상) {unpaid:,}원. 명세서 기재: {'있음' if remark else '확인 못함'}",
                [b.ev("get_tenant_burden", "burden.verdict"), b.ev("get_tenant_burden", "burden.basis")]
                + ([Evidence("get_court_records", "sale_spec_remarks", remark)] if remark else []))

    # 대항력 없는 실제 점유자 → 인도명령·명도 대상
    for i, t in enumerate(b.get("get_tenant_burden", "tenants", []) or []):
        if t.get("opposable") == "없음":
            hit("NON_OPPOSABLE_OCCUPANT",
                f"{t.get('name')} 전입 {t.get('move_in_date')} ({t.get('occupancy_type')}, 경매레이더 판정상 대항력 없음)",
                [Evidence("get_tenant_burden", f"tenants.{i}", t.get("move_in_date"))])

    # ---- 복잡한 소유권: 등기 권리명 + 서류 텍스트 스캔
    entries = [(si, ei, e) for si, sec in enumerate(b.get("get_registry_summary", "registry", []) or [])
               for ei, e in enumerate(sec.get("entries", []) or [])]
    corpus: list[tuple[str, Evidence]] = []
    for i, r in enumerate(b.get("get_court_records", "sale_spec_remarks", []) or []):
        corpus.append((r.get("text") or "", Evidence("get_court_records", f"sale_spec_remarks.{i}.text", r.get("text"))))
    for i, it in enumerate(b.get("get_case", "appraisal_points.items", []) or []):
        corpus.append((it.get("text") or "", Evidence("get_case", f"appraisal_points.items.{i}.text", it.get("text"))))
    for k, v in (b.get("get_safety_check", "checks", {}) or {}).items():
        corpus.append(((v or {}).get("result", "") + " " + ((v or {}).get("detail") or ""),
                       Evidence("get_safety_check", f"checks.{k}", (v or {}).get("result"))))
    for code, r in rules.items():
        for kw_list, src in ((r.get("registry_keywords"), "registry"), (r.get("text_keywords"), "text")):
            if not kw_list:
                continue
            if src == "registry":
                m = [(si, ei, e) for si, ei, e in entries if any(k in (e.get("right") or "") for k in kw_list)]
                if m:
                    hit(code, "; ".join(f"{e.get('date')} {e.get('right')} [{e.get('mark') or '표시 없음'}]" for _, _, e in m),
                        [Evidence("get_registry_summary", f"registry.{si}.entries.{ei}", e.get("right")) for si, ei, e in m])
            else:
                m = [(t, ev) for t, ev in corpus if any(k in t for k in kw_list) and "없음" not in t.split(kw_list[0])[-1][:4]]
                if m and not any(h.code == code for h in hits):
                    hit(code, " / ".join(t[:120] for t, _ in m), [ev for _, ev in m])

    # ---- 등기부
    for si, sec in enumerate(b.get("get_registry_summary", "registry", []) or []):
        for ei, e in enumerate(sec.get("entries", []) or []):
            mark = e.get("mark")
            ev = Evidence("get_registry_summary", f"registry.{si}.entries.{ei}", f"{e.get('date')} {e.get('right')} {mark}")
            if mark == "인수":
                lease = "임차권" in (e.get("right") or "") and b.has("get_tenant_burden")
                if lease:
                    # 임차권(등기) 인수는 보증금 문제다: 금액·한도·확약 해소는 임차인 인수액 규칙과 권리분석 시나리오가 판단한다.
                    resolved = bool(b.get("get_tenant_burden", "assumed_amount.burden_resolved"))
                    hit("REGISTRY_ASSUMED_RIGHT",
                        f"{e.get('date')} {e.get('right')} {e.get('amount_won') or ''} — 대항력 임차권. "
                        + ("경매레이더 임차인 판정은 확약·말소동의로 부담 해소" if resolved else "인수 금액은 임차인 인수액 기준으로 판단"),
                        [ev], severity="REVIEW")
                else:
                    hit("REGISTRY_ASSUMED_RIGHT", f"{e.get('date')} {e.get('right')} {e.get('amount_won') or ''}", [ev])
            elif not mark:
                hit("REGISTRY_UNMARKED", f"{e.get('date')} {e.get('right')} — 표시 없음", [ev])
    owners = b.get("get_registry_summary", "owners", []) or []
    fracs = []
    for o in owners:
        m_ = re.match(r"\s*(\d+)\s*분의\s*(\d+)", o.get("share") or "")
        fracs.append(int(m_.group(2)) / int(m_.group(1)) if m_ else None)
    flags_txt = " ".join(str(x) for x in (b.get("get_case", "risk_flags", []) or []))
    whole = (len(owners) > 1 and all(f is not None for f in fracs) and abs(sum(fracs) - 1) < 1e-6
             and "지분" not in flags_txt and "지분" not in (b.case.get("property_type") or ""))
    if whole:
        hit("CO_OWNED_WHOLE_SALE", f"공유자 {len(owners)}명 지분 합계 1(" + ", ".join(o.get("share") for o in owners)
            + ") — 경매레이더 지분매각 표시 없음 → 전체 일괄매각으로 추정",
            [Evidence("get_registry_summary", "owners", [o.get("share") for o in owners])])
    else:
        for i, o in enumerate(owners):
            share = o.get("share") or ""
            if share and share != "단독소유" and not any(h.code == "SHARE_SALE" for h in hits):
                hit("SHARE_SALE", f"소유 지분: {share}", [Evidence("get_registry_summary", f"owners.{i}.share", share)])

    # ---- 안전점검
    chk = b.get("get_safety_check", "checks", {}) or {}
    def res(k): return (chk.get(k) or {}).get("result", "") or ""
    mf = res("management_fee")
    if "자료 없음" in mf or "확인 필요" in mf:
        hit("MGMT_FEE_UNKNOWN", mf, [b.ev("get_safety_check", "checks.management_fee.result")])
    elif "체납" in mf and "없음" not in mf and not any(h.code == "MGMT_FEE_ARREARS" for h in hits):
        hit("MGMT_FEE_ARREARS", mf, [b.ev("get_safety_check", "checks.management_fee.result")])
    fc = res("farmland_certificate")
    if fc and "필요" in fc and "대상 아님" not in fc:
        hit("FARMLAND_CERT", fc, [b.ev("get_safety_check", "checks.farmland_certificate.result")])
    occ = res("occupancy")
    if "미확인" in occ or "미상" in occ:
        hit("OCCUPANCY_UNKNOWN", occ, [b.ev("get_safety_check", "checks.occupancy.result")])
    for key, code in (("lien_mention", "LIEN"), ("statutory_superficies_mention", "STATUTORY_SUPERFICIES"),
                      ("grave_mention", "GRAVE")):
        r = res(key)
        if r and "기재 없음" not in r and "언급 없음" not in r and not any(h.code == code for h in hits):
            hit(code, r, [b.ev("get_safety_check", f"checks.{key}.result")])
    rm = res("record_mismatch")
    if rm and "불일치" in rm and "자료 없음" not in rm and "없음" not in rm.split("불일치")[-1][:3]:
        if not any(h.code == "RECORD_MISMATCH" for h in hits):
            hit("RECORD_MISMATCH", rm, [b.ev("get_safety_check", "checks.record_mismatch.result")])
    trust = chk.get("trust") or {}
    if trust and "신탁" in (trust.get("result") or "") and "없음" not in trust.get("result", ""):
        if not any(h.code == "TRUST" for h in hits):
            hit("TRUST", trust.get("result"), [b.ev("get_safety_check", "checks.trust.result")])

    # ---- 건축물대장 위반
    vstate = b.get("get_building_register", "violation.state")
    if vstate:
        if "자료 없음" in vstate or "확인 필요" in vstate:
            hit("BUILDING_VIOLATION_UNKNOWN", vstate, [b.ev("get_building_register", "violation.state")])
        elif "위반" in vstate and "아님" not in vstate:
            hit("BUILDING_VIOLATION", vstate, [b.ev("get_building_register", "violation.state")])

    # ---- 규제지역
    regs = [r.get("type") for r in b.get("get_nearby_risks", "regulated_areas", []) or []]
    if "토지거래허가구역" in regs:
        hit("LAND_PERMIT_ZONE", "토지거래허가구역 지정(경매레이더 주변 규제)", [b.ev("get_nearby_risks", "regulated_areas")])
    if any(r in regs for r in ("투기과열지구", "조정대상지역")):
        hit("REGULATED_LENDING", ", ".join(r for r in regs if r != "토지거래허가구역"), [b.ev("get_nearby_risks", "regulated_areas")])

    # ---- 데이터 품질
    issues = b.reconcile()
    if issues:
        hit("SOURCE_MISMATCH", "; ".join(f"{i['field']}: {i['values']}" for i in issues))
    missing = b.missing_tools()
    if missing:
        hit("MISSING_DATA", "미수집: " + ", ".join(missing))
    empty = b.empty_tools()
    if empty:
        hit("SOURCE_HAS_NO_DATA", "경매레이더에 자료 없음: " + ", ".join(empty))
    if b.as_of and b.sale_date:
        lag = (b.sale_date - b.as_of.date()).days
        if (today - b.as_of.date()).days >= 2:
            hit("DATA_STALE", f"수집 {b.as_of.date()} · 분석 {today} · 매각기일까지 {lag}일")
    fc_n = case.get("fail_count") or 0
    ratio = case.get("min_price_ratio")
    if fc_n >= 5 or (ratio is not None and ratio < 0.3):
        hit("CHRONIC_FAILS", f"유찰 {fc_n}회, 최저가율 {ratio}", [b.ev("get_case", "case.fail_count")])

    # ---- 유형별 위험(rules/property_types.yaml risks)
    pt = classify(case.get("property_type"))
    enabled = set(pt.cfg.get("risks", []))
    tenants = b.get("get_tenant_burden", "tenants", []) or []
    occ_txt = (b.get("get_safety_check", "checks.occupancy.result") or "") + " ".join(
        str(x.get("relation", "")) for x in b.get("get_court_records", "status_survey.occupancy", []) or [])
    if "OFFICETEL_HOUSING_USE" in enabled and (tenants or "임차인" in occ_txt or "주거" in occ_txt):
        hit("OFFICETEL_HOUSING_USE", f"임차인 {len(tenants)}명 전입/점유 — 주거용 사용 가능성", [b.ev("get_tenant_burden", "tenants")])
    if "HOUSING_COUNT" in enabled:
        hit("HOUSING_COUNT", f"보유 주택 {profile.houses_owned} → 낙찰 시 {profile.houses_owned + 1}")
    if "COMMERCIAL_LEASE" in enabled and (tenants or "임차인" in occ_txt):
        hit("COMMERCIAL_LEASE", f"상가 임차인 {len(tenants)}명 / 점유: {occ_txt.strip() or '미상'}")
    if "VACANCY_RISK" in enabled and not (b.get("molit_trades", "rent_summary.wolse_n") or 0):
        hit("VACANCY_RISK", "주변 임대 실거래 자료 없음")
    if "LAND_USE_LIMIT" in enabled:
        zones = " ".join(str(x) for x in (b.get("get_land_use_plan", "parcels", []) or []))
        if not b.has("get_land_use_plan") or any(k in zones for k in ("개발제한", "보전", "농림", "자연환경")):
            hit("LAND_USE_LIMIT", "토지이용계획 " + ("미수집" if not b.has("get_land_use_plan") else "제한 지역·지구 포함"))
    if "FARMLAND_CERT_CHECK" in enabled and pt.raw in ("전", "답", "과수원") and not any(f.code == "FARMLAND_CERT" for f in hits):
        hit("FARMLAND_CERT_CHECK", f"지목 {pt.raw}")
    if "ROAD_ACCESS_CHECK" in enabled and not b.get("get_land_info", "road_side"):
        hit("ROAD_ACCESS_CHECK", "도로접면 정보 " + ("없음" if b.has("get_land_info") else "미수집(get_land_info)"))
    if "MULTI_TENANT_HOUSE" in enabled and len(tenants) >= 3:
        hit("MULTI_TENANT_HOUSE", f"임차인 {len(tenants)}명")

    # ---- 확약서 제출자 vs 등기 임차권 명의자(리스크 관리자 agent 제안 규칙)
    if b.get("get_tenant_burden", "assumed_amount.burden_resolved"):
        rem = " ".join(str(r.get("text", "")) for r in b.get("get_court_records", "sale_spec_remarks", []) or [])
        m = re.search(r"([^\s(,]+(?:\s*주식회사)?)의\s*(?:임차권\s*등기\s*)?(?:말소\s*동의\s*|대항력\s*포기\s*|배당\s*포기\s*)?확약", rem)
        norm = lambda x: re.sub(r"(주식회사|\(주\)|㈜|\s)", "", x or "")
        holders = [e.get("holder") for s_ in b.get("get_registry_summary", "registry", []) or [] for e in s_.get("entries", []) or []
                   if "임차권" in (e.get("right") or "") and e.get("holder")]
        if m and holders:
            giver = norm(m.group(1))
            if giver and all(norm(h) not in giver and giver not in norm(h) for h in holders):
                hit("UNDERTAKING_PARTY_MISMATCH", f"확약 제출: {m.group(1)} / 등기 임차권자: {', '.join(holders)}",
                    [b.ev("get_court_records", "sale_spec_remarks")])
    # ---- 환금성(유동성) 게이트: 단기매도는 강하게(KILL/REVIEW), 그 외 전략은 한 단계 완화
    lq = None
    if mode == "full":
        from . import liquidity as liq_mod
        lq = liq_mod.analyze(b, today)
        short = (profile.strategy == "단기매도")
        soften = {"KILL": "REVIEW", "REVIEW": "WARN", "WARN": "INFO"}
        detail = (f"{lq['reason']} · 점수 {lq['score']}/100 (같은 건물 날짜있는 거래 {lq['same_building_trades_dated']}건·"
                  f"날짜없는 {lq['same_building_trades_undated']}건, 인근 12개월 {lq['nearby_trades_12m_dated']}건, "
                  f"경매 낙찰 12개월 {lq['auction_sold_12m']}건)" + (f" · {lq['manual']}" if lq.get("manual") else ""))
        code = {"KILL": "LIQUIDITY_STALE", "REVIEW": "LIQUIDITY_UNKNOWN" if lq["months_since_same_building_trade"] is None else "LIQUIDITY_THIN",
                "WARN": "LIQUIDITY_THIN"}.get(lq["gate"])
        if code:
            sev = lq["gate"] if short else soften[lq["gate"]]
            hit(code, detail, [Evidence("analysis", "liquidity", lq["score"])], severity=sev)

    # ---- 방공제(주택 소액임차인 최우선변제액)로 대출 부족
    sdp = b.get("get_tenant_burden", "assumed_amount.small_deposit_priority")
    if pt.cfg.get("housing") is True and sdp and (b.case.get("min_bid_price") or 0) * profile.loan_ltv < sdp * 1.5:
        hit("LOAN_SMALL_DEPOSIT_DEDUCTION", f"소액임차 최우선변제 기준 {sdp:,}원 vs 최저가 기준 계획 대출 {int((b.case.get('min_bid_price') or 0) * profile.loan_ltv):,}원")

    # ---- 권리분석 엔진 결과(중심축): 불일치·명도난이도·확약 실패 꼬리 위험
    if rights is not None:
        by_code: dict[str, list[dict]] = {}
        for it in rights.issues:
            by_code.setdefault(it["code"], []).append(it)
        for code, its in by_code.items():
            hit(code, " / ".join(i["message"] for i in its), severity=max(
                (i.get("severity", rules[code]["severity"]) for i in its), key=lambda s: SEVERITY_ORDER[s]))
        ev = rights.eviction
        if ev and ev.get("difficulty") in ("상", "최상"):
            hit("EVICTION_HARD",
                f"가장 어려운 점유자: {ev['hardest']}(난이도 {ev['difficulty']}, 인도명령 {ev['inducement_order']}), "
                f"명도 {ev['months_optimistic']}~{ev['months_pessimistic']}개월(기본 {ev['months_base']})",
                severity="REVIEW" if ev["difficulty"] == "최상" else None)
        bsc = rights.burden_scenarios
        base_amt = bsc["base"]["amount"]
        # 독립 재계산 인수액이 경매레이더보다 크면 그 금액으로 인수 한도 판정(경매레이더 0 판정을 그대로 믿지 않는다)
        if bsc["base"].get("recomputed") and base_amt > profile.max_assumed_burden \
                and not any(h.code == "ASSUMED_BURDEN" and h.severity == "KILL" for h in hits):
            hit("ASSUMED_BURDEN",
                f"권리분석 재계산 인수액 {base_amt:,}원 (경매레이더 {bsc['base'].get('radar_amount', 0):,}원, "
                f"한도 {profile.max_assumed_burden:,}원)")
        uf = bsc.get("undertaking_fails")
        limit = max(profile.cash_available, profile.cash_stretch or 0)   # 꼬리 계열은 같은 한도(고려 현금 한도)로 본다
        if uf:
            extra = uf["amount"] - base_amt
            if extra > limit:
                hit("UNDERTAKING_TAIL_EXCEEDS_CASH",
                    f"확약 실패 시 추가 인수 {extra:,}원 > 고려 현금 한도 {limit:,}원")
        else:
            # 꼬리(대항력 보증금 전액 + 선순위 등기권리)가 고려 현금 한도를 넘으면, 기본 인수액이 0이어도 그대로 두지 않는다
            tail = (bsc.get("tail") or {}).get("amount") or 0
            if tail - base_amt > limit:
                hit("TAIL_EXCEEDS_CASH",
                    f"꼬리 시나리오 추가 인수 {tail - base_amt:,}원 > 고려 현금 한도 {limit:,}원 "
                    f"(기본 인수 {base_amt:,}원). {bsc['tail']['basis']}")

    # ---- 데이터 출처: 원본 응답 전체가 아니라 일부 필드 전사본이면 표시(리뷰 P1-3)
    partial = sorted(t for t, r in b.raw.items() if isinstance(r, dict) and "필드만" in str(r.get("_note", "")))
    if partial and "RAW_TRANSCRIBED_SUBSET" in rules:
        hit("RAW_TRANSCRIBED_SUBSET", f"일부 필드 전사본: {', '.join(partial)}")

    # ---- 조정대상지역(1세대1주택 비과세 거주요건) — 규칙표로 확인 못 한 지역
    if mode == "full" and pt.cfg.get("housing") and profile.houses_owned == 0:
        from .exit_plan import regulated_status
        _, basis, known = regulated_status(case.get("address"), b.raw.get("regulated_manual"))
        if not known:
            hit("REGULATED_AREA_CHECK", f"{case.get('address')}: {basis}")

    hits.sort(key=lambda f: -SEVERITY_ORDER[f.severity])
    return DocumentRisk(hits, lq)
