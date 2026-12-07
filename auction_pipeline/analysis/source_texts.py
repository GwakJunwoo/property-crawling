"""원문 우선: 매각물건명세서 특이사항·비고, 현황조사, 감정평가 요항, 안전점검 결과를 글자 그대로 모은다.

리포트와 지도 웹은 요약보다 이 원문을 먼저 보여 주고, 그 아래에
(1) 쉬운 말 해석(rules/remark_glossary.yaml, 결정론적),
(2) 원문과 관련된 에이전트별 쟁점(opinions 의 findings·required_checks 에서 키워드로 골라냄)
을 붙인다. 원문은 절대 고치거나 줄이지 않는다.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from ..bundle import CaseBundle

RULES = Path(__file__).resolve().parent.parent / "rules" / "remark_glossary.yaml"
AGENT_LABEL = {"lawyer": "변호사", "broker": "공인중개사", "risk_manager": "리스크 관리자", "tax": "세무사 겸 회계사"}
# 원문과 관련된 쟁점을 고를 때 쓰는 키워드(원문 해석 규칙 id → 키워드)
SAFETY_LABEL = {"management_fee": "관리비 체납", "farmland_certificate": "농지취득자격증명", "occupancy": "점유자",
                "lien_mention": "유치권 기재", "statutory_superficies_mention": "법정지상권 기재", "grave_mention": "분묘 기재",
                "building_ledger_violation_mark": "위반건축물 표시", "record_mismatch": "공부 불일치", "trust": "신탁"}
ISSUE_KEYWORDS = ("확약", "명세서", "비고", "대항력", "말소 동의", "말소동의", "승계", "신청채권자", "현황조사",
                  "점유", "동 표기", "C동", "가동", "나동", "임차권등기", "소멸되지 않는", "토지거래허가")


@dataclass
class SourceText:
    source: str      # 매각물건명세서 / 현황조사 / 감정평가 요항 / 안전점검 / 경매레이더 임차인 판정
    field: str
    text: str
    tool: str        # 원자료 도구.경로
    plain: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return self.__dict__.copy()


def _glossary() -> list[dict]:
    return yaml.safe_load(RULES.read_text(encoding="utf-8")) or []


def explain(text: str, rules: list[dict] | None = None) -> list[str]:
    out = []
    for r in rules if rules is not None else _glossary():
        if re.search(r["pattern"], text or ""):
            out.append(r["plain"])
    return out


def collect(b: CaseBundle) -> list[SourceText]:
    rules = _glossary()
    out: list[SourceText] = []

    def add(source, fld, text, tool):
        if text is None or str(text).strip() == "":
            return
        t = str(text)
        out.append(SourceText(source, fld, t, tool, explain(t, rules)))

    for i, r in enumerate(b.get("get_court_records", "sale_spec_remarks") or []):
        add("매각물건명세서", r.get("field") or "비고", r.get("text"), f"get_court_records.sale_spec_remarks.{i}")
    ss = b.get("get_court_records", "status_survey") or {}
    add("현황조사", "조사일", ss.get("survey_date"), "get_court_records.status_survey.survey_date")
    add("현황조사", "부동산 현황", ss.get("property_status"), "get_court_records.status_survey.property_status")
    for i, o in enumerate(ss.get("occupancy") or []):
        parts = [f"점유관계: {o.get('relation')}"]
        if o.get("tenant_count") is not None:
            parts.append(f"임차인 수: {o.get('tenant_count')}")
        if o.get("area"):
            parts.append(f"면적·구조: {' '.join(str(o['area']).split())}")
        for k, v in o.items():
            if k not in ("relation", "tenant_count", "area") and v not in (None, ""):
                parts.append(f"{k}: {v}")
        add("현황조사", f"점유 {i + 1}", " / ".join(parts), f"get_court_records.status_survey.occupancy.{i}")
    for i, it in enumerate(b.get("get_case", "appraisal_points.items") or []):
        add("감정평가 요항", it.get("item") or "", it.get("text"), f"get_case.appraisal_points.items.{i}")
    for k, v in (b.get("get_safety_check", "checks") or {}).items():
        add("안전점검(경매레이더)", SAFETY_LABEL.get(k, k), (v or {}).get("result"), f"get_safety_check.checks.{k}")
    bd = b.get("get_tenant_burden", "burden") or {}
    if bd:
        add("임차인 판정(경매레이더)", f"판정: {bd.get('verdict')}",
            f"{bd.get('meaning') or ''} (근거: {bd.get('basis') or '-'})", "get_tenant_burden.burden")
    return out


def agent_issues(opinions: dict, limit: int = 3) -> dict[str, list[str]]:
    """원문(명세서·현황조사)과 관련된 에이전트별 쟁점만 골라낸다."""
    out: dict[str, list[str]] = {}
    for a, o in (opinions or {}).items():
        picked: list[str] = []
        for f in (o or {}).get("findings", []) or []:
            c = f.get("claim") or ""
            if any(k in c for k in ISSUE_KEYWORDS):
                picked.append(c)
            if len(picked) >= limit:
                break
        checks = [c for c in (o or {}).get("required_checks", []) or [] if any(k in c for k in ISSUE_KEYWORDS)][:2]
        if picked or checks:
            out[a] = picked + [f"확인할 것: {c}" for c in checks]
    return out


def build(b: CaseBundle, opinions: dict | None) -> dict:
    texts = collect(b)
    return {"texts": [t.to_dict() for t in texts],
            "agent_issues": agent_issues(opinions or {}),
            "note": "원문은 경매레이더 응답을 글자 그대로 옮긴 것. 쉬운 말 해석은 일반적 의미이며 사건 적용은 에이전트 쟁점과 원문 확인으로 판단"}
