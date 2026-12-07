"""탐색 퍼널 1단계: search_auctions 결과를 위험 규칙으로 거르고 정밀분석 후보를 고른다.

검색 결과에는 risk_flags·가격·유찰 정보만 있으므로 flag 기반 KILL 만 적용하고,
통과한 물건은 단건 정밀분석(collect → analyze → agents → decide)으로 넘긴다.
정렬은 경매레이더가 준 순서를 유지한다(우리가 별도 점수를 지어내지 않음).
"""
from __future__ import annotations

from .analysis import document_risk
from .bundle import CaseBundle
from .profile import InvestorProfile


def screen(search: dict, profile: InvestorProfile | None = None) -> list[dict]:
    profile = profile or InvestorProfile()
    rows = []
    for item in search.get("items", []):
        b = CaseBundle(case_key=item["case_no"], raw={"get_case": {"case": item, "risk_flags": item.get("risk_flags", [])}})
        dr = document_risk.analyze(b, profile, mode="screen")
        kills = dr.by_severity("KILL")
        if item.get("min_bid_price") and profile.cash_available < item["min_bid_price"] * 0.10:
            pass_reason = "입찰보증금(최저가 10%) > 가용현금"
        elif kills:
            pass_reason = "; ".join(f.title for f in kills)
        else:
            pass_reason = None
        rows.append({
            "case_no": item["case_no"], "court": item.get("court"), "item_no": item.get("item_no"),
            "property_type": item.get("property_type"), "appraisal_price": item.get("appraisal_price"),
            "min_bid_price": item.get("min_bid_price"), "fail_count": item.get("fail_count"),
            "rights_badge": item.get("rights_badge"),
            "screen": "탈락" if pass_reason else "정밀분석",
            "reason": pass_reason or ", ".join(f"[{f.severity}] {f.title}" for f in dr.findings) or "flag 없음",
        })
    return rows
