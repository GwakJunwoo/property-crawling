"""권리분석 엔진 — 파이프라인의 중심축.

모든 다른 모듈과 에이전트는 이 결과를 기준으로 움직인다.
  - 서류위험(document_risk): 권리분석이 만든 판정 불일치·명도 난이도를 위험으로 올린다.
  - 자금/입찰상한(funding): 인수부담 시나리오(기본·확약실패·꼬리)와 명도기간을 비용·보유기간으로 받는다.
  - 변호사 agent: 여기서 나온 '불일치'와 '인수 후보'를 법령·판례로 확정/반박한다.
  - 공인중개사 agent: 명도 대상 점유자별 실행 계획을 짠다.
  - 리스크 agent: 인수부담 시나리오의 확률·손실을 매긴다.
  - 세무사 겸 회계사 agent: 인수 보증금의 취득가액 처리·자금흐름을 본다.

엄밀성 장치: 경매레이더 판정을 그대로 믿지 않고, 등기 권리·임차인 날짜로 말소기준과
인수/소멸·대항력을 '독립 재계산'해 경매레이더 표시와 대조한다. 어긋나면 사유를 붙여 올린다.
"""
from __future__ import annotations

import re

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import yaml

from ..bundle import CaseBundle, Evidence

EVICTION_RULES = Path(__file__).resolve().parent.parent / "rules" / "eviction.yaml"

# 말소기준권리가 될 수 있는 권리(전세권은 배당요구·경매신청 시에만 → 조건부로 따로 표시)
BASELINE_TYPES = ("근저당", "저당", "가압류", "압류", "담보가등기", "경매개시결정")
# 말소기준보다 앞서면 낙찰자가 인수할 수 있는 권리
SENIOR_ASSUMABLE = ("가처분", "가등기", "지상권", "지역권", "전세권", "임차권", "환매", "예고등기")


def _d(s: str | None) -> date | None:
    """'2022-08-26' · '2022.08.26' · '2022/8/26' · '20220826' 모두 받는다(형식 차이로 불일치 오탐을 내지 않게)."""
    if not s:
        return None
    t = str(s).strip()
    m = re.match(r"(\d{4})[.\-/ ]\s*(\d{1,2})[.\-/ ]\s*(\d{1,2})", t) or re.match(r"(\d{4})(\d{2})(\d{2})", t)
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


_MASK = re.compile(r"[O○◯ＯＸ*＊xX●□]")


def same_person(a: str | None, b: str | None) -> bool:
    """마스킹된 이름(성O경·성○경·성*경)끼리 같은 사람인지. 가린 글자는 아무 글자와 맞는 것으로 본다."""
    if not a or not b:
        return False
    a, b = re.sub(r"\s|주식회사|\(주\)|㈜", "", a), re.sub(r"\s|주식회사|\(주\)|㈜", "", b)
    if a == b:
        return True
    if len(a) != len(b):
        return False
    return all(x == y or _MASK.fullmatch(x) or _MASK.fullmatch(y) for x, y in zip(a, b))


def _worse_opposable(radar: str | None, ours: str | None) -> str | None:
    """두 출처 중 낙찰자에게 더 나쁜 쪽: 한쪽이라도 '있음'이면 있음."""
    if "있음" in (radar, ours):
        return "있음"
    if radar is None and ours is None:
        return None
    return "없음"


@dataclass
class RightRow:
    date: str | None
    right: str
    amount: int | None
    radar_mark: str | None
    our_mark: str
    agree: bool
    note: str = ""
    evidence: Evidence | None = None

    def to_dict(self) -> dict:
        d = self.__dict__.copy()
        d["evidence"] = self.evidence.to_dict() if self.evidence else None
        return d


@dataclass
class Occupant:
    name: str
    cls: str
    label: str
    opposable_radar: str | None
    opposable_ours: str | None
    move_in: str | None
    deposit: int | None
    inducement_order: str
    leverage: str
    difficulty: str
    months: list[int]
    note: str = ""

    def to_dict(self) -> dict:
        return self.__dict__.copy()


@dataclass
class RightsAnalysis:
    baseline_radar: dict
    baseline_ours: dict
    baseline_agree: bool
    rights: list[RightRow]
    occupants: list[Occupant]
    burden_scenarios: dict
    eviction: dict
    issues: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "baseline_radar": self.baseline_radar,
            "baseline_ours": self.baseline_ours,
            "baseline_agree": self.baseline_agree,
            "rights": [r.to_dict() for r in self.rights],
            "occupants": [o.to_dict() for o in self.occupants],
            "burden_scenarios": self.burden_scenarios,
            "eviction": self.eviction,
            "issues": self.issues,
        }


def load_eviction_rules(path: Path = EVICTION_RULES) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _deposit(t: dict) -> int | None:
    """보증금: deposit 이 없으면 deposit_text('1차:50,000,000 2차:60,000,000 …')의 마지막(최종) 금액."""
    if t.get("deposit"):
        return t["deposit"]
    nums = [int(x.replace(",", "")) for x in re.findall(r"\d[\d,]{4,}", t.get("deposit_text") or "")]
    return nums[-1] if nums else None


def _ymd(s) -> str | None:
    """'20260420' 또는 '2026-04-20' → '2026-04-20'."""
    if not s:
        return None
    s = str(s).strip()
    if re.fullmatch(r"\d{8}", s):
        return f"{s[:4]}-{s[4:6]}-{s[6:]}"
    return s


def analyze(b: CaseBundle, rules: dict | None = None) -> RightsAnalysis:
    rules = rules or load_eviction_rules()
    issues: list[dict] = []

    # ------------------------------------------------ 1. 말소기준권리 독립 재계산
    entries = []
    for si, sec in enumerate(b.get("get_registry_summary", "registry", []) or []):
        for ei, e in enumerate(sec.get("entries", []) or []):
            entries.append((si, ei, sec.get("section"), e))
    cands = [(e, si, ei) for si, ei, _, e in entries
             if any(k in (e.get("right") or "") for k in BASELINE_TYPES) and _d(e.get("date"))]
    cands.sort(key=lambda x: _d(x[0]["date"]))
    ours = {"date": cands[0][0]["date"], "right": cands[0][0]["right"]} if cands else {"date": None, "right": None}
    radar = b.get("get_registry_summary", "baseline", {}) or {}
    radar_d, ours_d = _d(radar.get("date")), _d(ours["date"])
    # 더 나쁜 쪽 원칙: 두 기준일이 다르면 늦은 날짜(더 많은 권리·임차인이 선순위가 되는 쪽)로 인수/대항력을 계산한다
    base_d = max(radar_d, ours_d) if (radar_d and ours_d) else (radar_d or ours_d)
    agree = (radar_d == ours_d) if (radar_d and ours_d) else False
    if radar_d and ours_d and not agree:
        issues.append({"code": "BASELINE_MISMATCH", "severity": "REVIEW",
                       "message": f"말소기준일 불일치: 경매레이더 {radar.get('date')}({radar.get('basis')}) vs 등기 재계산 {ours['date']}({ours['right']}). "
                                  f"더 늦은 {base_d}를 기준으로 인수·대항력을 계산함(낙찰자에게 불리한 쪽). "
                                  "등기부 요약에 없는 선순위 권리(전세권 배당요구·담보가등기 등)나 명세서 기준이 다를 수 있음"})
    if not radar.get("date") and not ours["date"]:
        issues.append({"code": "BASELINE_UNKNOWN", "severity": "REVIEW", "message": "말소기준권리를 확인할 수 없음"})

    # ------------------------------------------------ 2. 권리별 인수/소멸 독립 판정
    resolved = bool(b.get("get_tenant_burden", "assumed_amount.burden_resolved"))
    # 사람이 등기부·명세서 원문으로 확정한 권리 결론(raw/rights_manual.json). 에이전트 의견으로는 바꿀 수 없다
    manual_rights = [m for m in (b.get("rights_manual", "rights", []) or [])
                     if m.get("conclusion") in ("인수", "소멸") and m.get("basis") and m.get("document")]
    rows: list[RightRow] = []
    for si, ei, sec, e in entries:
        right = e.get("right") or ""
        d = _d(e.get("date"))
        eff = _d(e.get("lease_move_in")) if "임차권" in right and e.get("lease_move_in") else d
        note = ""
        if base_d is None or eff is None:
            our = "판정불가"
        elif any(k in right for k in BASELINE_TYPES) and d == base_d:
            our = "말소기준"
        elif eff < base_d and any(k in right for k in SENIOR_ASSUMABLE):
            our = "인수후보"
            if "임차권" in right:
                note = f"전입 {e.get('lease_move_in')} < 말소기준 {base_d} → 대항력 있는 임차권"
        else:
            our = "소멸"
            if "가처분" in right:
                note = "후순위라도 건물철거·토지인도 가처분이면 소멸하지 않음(피보전권리 확인)"
        rm = e.get("mark")
        man = next((m for m in manual_rights if _d(m.get("date")) == d and (m.get("right") or "") in right), None)
        if man:
            our = "인수" if man["conclusion"] == "인수" else "소멸"
            note = (note + f" / 사람 확인: {man['basis']} ({man['document']})").strip(" /")
        same = (rm == our) or (our == "소멸" and rm in ("소멸", "말소기준")) or (our == "말소기준" and rm == "말소기준") \
            or (our in ("인수후보", "인수") and rm == "인수")
        if our == "인수후보" and rm == "소멸":
            if resolved:
                note += " / 경매레이더는 확약·포기로 소멸 판정 — 확약 효력에 의존"
            same = False
        rows.append(RightRow(e.get("date"), right, e.get("amount_won"), rm, our, same, note.strip(" /"),
                             Evidence("get_registry_summary", f"registry.{si}.entries.{ei}", right)))
        if not same:
            sev = "REVIEW"
            issues.append({"code": "RIGHT_MARK_DISAGREE", "severity": sev,
                           "message": f"{e.get('date')} {right}: 경매레이더 '{rm or '표시 없음'}' vs 재계산 '{our}'. {note}".strip()})
            # 더 나쁜 쪽 원칙: 우리 재계산만 '인수'로 보는 등기권리(임차권 제외 — 임차인 단계에서 따로 본다)는
            # 경매레이더가 '인수'로 표시한 것과 같은 무게(KILL)로 올린다. 해소는 사람 확인(rights_manual)으로만.
            if our == "인수후보" and "임차권" not in right:
                amt = f" {e['amount_won']:,}원" if e.get("amount_won") else ""
                issues.append({"code": "RECOMPUTED_ASSUMED_RIGHT", "severity": "KILL",
                               "message": f"{e.get('date')} {right}{amt}: "
                                          f"말소기준({base_d})보다 앞서 낙찰자 인수 가능. 경매레이더는 '{rm or '표시 없음'}'. "
                                          "등기부·명세서 원문으로 소멸이 확인되면 raw/rights_manual.json 에 적고 다시 판정"})
        if our == "인수" and man:
            issues.append({"code": "RECOMPUTED_ASSUMED_RIGHT", "severity": "KILL",
                           "message": f"{e.get('date')} {right}: 사람 확인 결과 인수 — {man['basis']}"})

    # ------------------------------------------------ 3. 임차인 대항력 독립 판정 + 점유자 분류
    ev_cls = rules["classes"]
    occupants: list[Occupant] = []
    dist_list = list(b.get("get_tenant_burden", "expected_distribution.tenants", []) or [])
    survey = b.get("get_court_records", "status_survey.occupancy", []) or []
    tenants_all = b.get("get_tenant_burden", "tenants", []) or []
    used: set[int] = set()

    def match_dist(t: dict) -> dict | None:
        """배당 예상표에서 같은 임차인 찾기: 이름(마스킹 허용)+보증금 → 이름 → 보증금(유일할 때). 한 행은 한 번만 쓴다."""
        dep = _deposit(t)
        cands = [(i, x) for i, x in enumerate(dist_list) if i not in used]
        for rule in (lambda x: same_person(x.get("name"), t.get("name")) and (x.get("deposit") in (None, dep)),
                     lambda x: same_person(x.get("name"), t.get("name"))):
            hit = [(i, x) for i, x in cands if rule(x)]
            if hit:
                used.add(hit[0][0])
                return hit[0][1]
        if dep:
            hit = [(i, x) for i, x in cands if x.get("deposit") == dep]
            if len(hit) == 1:
                used.add(hit[0][0])
                return hit[0][1]
        return None

    tenant_rows: list[dict] = []   # 하류(인수액·꼬리) 계산용: 더 나쁜 쪽 대항력 + 매칭된 배당 행
    for t in tenants_all:
        mi = _d(t.get("move_in_date"))
        ours_op = None if (mi is None or base_d is None) else ("있음" if mi < base_d else "없음")
        if ours_op and t.get("opposable") and ours_op != t.get("opposable"):
            issues.append({"code": "OPPOSABILITY_DISAGREE", "severity": "REVIEW",
                           "message": f"{t.get('name')} 대항력: 경매레이더 '{t.get('opposable')}' vs 전입일 재계산 '{ours_op}'(전입 {t.get('move_in_date')}, 말소기준 {base_d}). "
                                      "더 나쁜 쪽('있음')으로 인수액·꼬리를 계산함"})
        op = _worse_opposable(t.get("opposable"), ours_op)
        dd = match_dist(t) if op == "있음" or t.get("opposable") else None
        tenant_rows.append({**t, "_op": op, "_dist": dd})
        if op == "있음":
            if dd and (dd.get("not_covered_by_dividend") or 0) <= 0:
                cls = "대항력_전액배당"
            elif resolved and dd:
                cls = "대항력_확약해소"
            else:
                cls = "대항력_일부배당_인수"
        elif op == "없음":
            cls = "무대항_배당있음" if ((dd or {}).get("expected_dividend") or 0) > 0 else "무대항_배당없음"
        else:
            cls = "미상"
        c = ev_cls[cls]
        note = ""
        if cls == "대항력_확약해소" and t.get("registered_right"):
            note = "임차권등기 후 퇴거했을 수 있음 — 실제 점유자 확인 필요"
        occupants.append(Occupant(t.get("name", "?"), cls, c["label"], t.get("opposable"), ours_op,
                                  t.get("move_in_date"), _deposit(t), c["inducement_order"], c["leverage"],
                                  c["difficulty"], list(c["months"]), note))
    occ_text = (b.get("get_safety_check", "checks.occupancy.result") or "") + " " + " ".join(
        str(s.get("relation", "")) for s in survey)
    if any(k in occ_text for k in ("소유자", "채무자")):
        c = ev_cls["소유자_채무자"]
        occupants.append(Occupant("소유자(채무자)", "소유자_채무자", c["label"], None, None, None, None,
                                  c["inducement_order"], c["leverage"], c["difficulty"], list(c["months"])))
    if not occupants or any(k in occ_text for k in ("미상", "미확인")):
        c = ev_cls["미상"]
        occupants.append(Occupant("점유자 미상", "미상", c["label"], None, None, None, None,
                                  c["inducement_order"], c["leverage"], c["difficulty"], list(c["months"])))
    flags = " ".join(b.get("get_case", "risk_flags", []) or []) + " " + (b.get("get_safety_check", "checks.lien_mention.result") or "")
    if "유치권" in flags and "기재 없음" not in flags:
        c = ev_cls["유치권_주장자"]
        occupants.append(Occupant("유치권 주장자", "유치권_주장자", c["label"], None, None, None, None,
                                  c["inducement_order"], c["leverage"], c["difficulty"], list(c["months"])))

    # 명도 요약: 가장 어려운 점유자가 기간을 결정한다(동시에 진행되므로 max)
    rank = rules["difficulty_rank"]
    worst = max(occupants, key=lambda o: (rank[o.difficulty], o.months[2]))
    eviction = {
        "months_optimistic": max(o.months[0] for o in occupants),
        "months_base": max(o.months[1] for o in occupants),
        "months_pessimistic": max(o.months[2] for o in occupants),
        "hardest": worst.label,
        "difficulty": worst.difficulty,
        "inducement_order": worst.inducement_order,
        "radar_eviction_cost": next((c.get("won") for c in b.get("get_investment_return", "costs", []) or []
                                     if c.get("item") == "명도비"), None),
        "note": "기간은 rules/eviction.yaml 가정값(잔금일부터). 강제집행 비용은 집행관 견적으로 확인",
    }

    # ------------------------------------------------ 4. 인수부담 시나리오 → 입찰상한으로 연결
    radar_base = max(b.get("get_tenant_burden", "assumed_amount.at_min_bid_price") or 0,
                     b.get("get_tenant_burden", "assumed_amount.at_appraisal_price") or 0)
    waived = sum((t.get("waived_by_undertaking") or 0) for t in dist_list)
    # 더 나쁜 쪽 대항력('있음')인 임차인 전부 — 경매레이더가 '없음'이라 표시해도 재계산이 '있음'이면 포함
    opp_tenants = [t for t in tenant_rows if t["_op"] == "있음"]
    opp_deposits = sum((_deposit(t) or 0) for t in opp_tenants)

    # 4-1. 배당요구 날짜 검증(민사집행법 제88조: 종기 뒤 배당요구는 배당에서 제외 → 대항력 임차인 보증금 전액 인수)
    deadline = _d(_ymd(b.get("get_court_records", "case_dates.dividend_demand_deadline")))
    # 접수일 출처 우선순위: 사람이 문건접수내역에서 확인(raw/dividend_demand_manual.json) > 응답의 dividend_demand_date > 경매레이더 dividend_claim_date
    manual = b.get("dividend_demand_manual", "tenants", []) or []

    def demand_date(t: dict) -> tuple[date | None, str]:
        m = next((x for x in manual if same_person(x.get("name"), t.get("name"))), None)
        if m and m.get("dividend_demand_date"):
            return _d(_ymd(m["dividend_demand_date"])), "사람 확인(문건접수내역)"
        if t.get("dividend_demand_date"):
            return _d(_ymd(t["dividend_demand_date"])), "응답 dividend_demand_date"
        if t.get("dividend_claim_date"):
            return _d(_ymd(t["dividend_claim_date"])), "경매레이더 dividend_claim_date"
        return None, ""

    late: dict[str, int] = {}
    unverified: list[str] = []
    unmatched: list[str] = []
    for t in opp_tenants:
        dd = t["_dist"]
        dem, dem_src = demand_date(t)
        t["_demand"] = (dem.isoformat() if dem else None, dem_src)
        if deadline and dem and dem > deadline:
            late[t.get("name")] = _deposit(t) or 0
            issues.append({"code": "DIVIDEND_DEMAND_LATE", "severity": "KILL",
                           "message": f"{t.get('name')} 배당요구 {dem}({dem_src}) > 배당요구종기 {deadline} → 배당 제외, 보증금 {late[t.get('name')]:,}원 전액 인수"})
        elif not resolved and dd and (dd.get("expected_dividend") or 0) > 0 and dem is None:
            unverified.append(t.get("name"))
        if not resolved and dd is None:
            unmatched.append(t.get("name"))
    if unverified:
        issues.append({"code": "DIVIDEND_DEMAND_UNVERIFIED", "severity": "REVIEW",
                       "message": f"대항력 임차인 {', '.join(unverified)}의 배당을 전제로 인수액을 줄였지만 배당요구 접수일을 확인하지 못함"
                                  + (f"(종기 {deadline})" if deadline else "(종기 자료 없음)")
                                  + ". 종기 뒤 배당요구·임차인 아닌 자격(전세권 등)의 배당요구면 보증금이 인수된다"})
    if unmatched:
        issues.append({"code": "DISTRIBUTION_UNMATCHED", "severity": "REVIEW",
                       "message": f"대항력 임차인 {', '.join(unmatched)}를 배당 예상표에서 찾지 못함(이름·보증금 불일치) → 배당 0으로 보고 보증금 전액을 인수액에 넣음"})

    # 4-2. 독립 재계산 인수액: 확약 해소가 아니면, 대항력 임차인 미배당액 합계
    #      (종기 지연·배당표 매칭 실패는 보증금 전액)
    ours_base = 0
    if not resolved:
        for t in opp_tenants:
            nm = t.get("name")
            if nm in late or t["_dist"] is None:
                ours_base += _deposit(t) or 0
            else:
                ours_base += (t["_dist"].get("not_covered_by_dividend") or 0)
    base, base_basis = radar_base, "경매레이더 인수금액(최저가·감정가 기준 중 큰 값)"
    if ours_base > radar_base:
        issues.append({"code": "RADAR_BURDEN_UNDERSTATED", "severity": "REVIEW",
                       "message": f"독립 재계산 인수액 {ours_base:,}원 > 경매레이더 인수액 {radar_base:,}원 "
                                  "(대항력 임차인 미배당액·종기 뒤 배당요구·배당표 매칭 실패 반영). 큰 값을 기본 시나리오로 사용"})
        base, base_basis = ours_base, f"권리분석 재계산 인수액(경매레이더 {radar_base:,}원보다 큼)"

    # 4-3. 선순위 등기권리(임차권 제외). 같은 사람의 전세권·임차보증금(이중지위, 2010마900)은 한 번만 센다.
    #      같은 사람 판정은 금액이 아니라 권리자 이름(마스킹 허용)으로 한다.
    reg_entries = {(e.get("date"), e.get("right")): e for _, _, _, e in entries}

    def _dual(r: RightRow) -> bool:
        holder = (reg_entries.get((r.date, r.right)) or {}).get("holder")
        return "전세권" in r.right and any(same_person(holder, t.get("name")) for t in opp_tenants)
    senior_rights = sum((r.amount or 0) for r in rows if r.our_mark in ("인수후보", "인수") and "임차권" not in r.right
                        and not _dual(r))
    scen = {
        "base": {"amount": base, "basis": base_basis, "radar_amount": radar_base, "recomputed": base > radar_base},
        "undertaking_fails": {"amount": base + waived,
                              "basis": f"확약·포기 효력이 부정되어 미배당 보증금(예상 {waived:,}원)을 인수"} if waived else None,
        "tail": {"amount": max(base + waived, opp_deposits) + senior_rights,
                 "basis": "대항력 임차인(경매레이더·재계산 중 하나라도 '있음') 보증금 전액 + 인수 후보 등기권리 금액(배당 0 가정의 상한)"},
    }
    if waived and not resolved:
        issues.append({"code": "UNDERTAKING_INCONSISTENT", "severity": "REVIEW",
                       "message": "확약 포기액이 있는데 부담 해소 판정이 아님 — 데이터 확인"})
    return RightsAnalysis(radar, ours, agree, rows, occupants, scen, eviction, issues)
