"""데이터 커버리지 감사 — 사건별로 '무엇이 비어 있어 분석이 약한가'를 지목한다.

권리분석 → 명도 → 적정가치 → 입지 → 입찰상한 → 에이전트 검증 → 웹(좌표·이미지) 순서로,
각 항목을 OK / 약함 / 공백 으로 판정하고 docs/ROADMAP.md 의 보강 항목 ID 를 붙인다.
자료가 없는 것을 '문제 없음'으로 바꾸지 않기 위한 장치다.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from .bundle import CaseBundle

ORDER = {"공백": 0, "약함": 1, "OK": 2}


@dataclass
class Gap:
    area: str
    item: str
    status: str  # OK | 약함 | 공백
    detail: str
    roadmap: str = ""

    def to_dict(self) -> dict:
        return self.__dict__.copy()


def _opinions(root: Path) -> dict:
    out = {}
    d = root / "opinions"
    if d.is_dir():
        for p in d.glob("*.json"):
            try:
                out[p.stem] = json.loads(p.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                out[p.stem] = {}
    return out


def audit(root: Path) -> list[Gap]:
    b = CaseBundle.load(root)
    G: list[Gap] = []

    def add(area, item, ok, weak, detail, rid=""):
        G.append(Gap(area, item, "OK" if ok else ("약함" if weak else "공백"), detail, rid))

    # ---------------- 권리분석
    entries = [e for s in b.get("get_registry_summary", "registry", []) or [] for e in s.get("entries", []) or []]
    full = (root / "registry_full.json").exists()
    add("권리분석", "등기 권리", full, bool(entries),
        f"등기부 원문 파싱본 {'있음' if full else '없음'}, 경매레이더 요약 {len(entries)}건 — 갑구 소유권 이력은 요약에 없을 수 있음", "D1·R3")
    add("권리분석", "말소기준권리", bool(b.get("get_registry_summary", "baseline.date")), False,
        f"경매레이더 {b.get('get_registry_summary', 'baseline.date')} ({b.get('get_registry_summary', 'baseline.basis')})")
    tstate = b.get("get_tenant_burden", "state")
    add("권리분석", "임차인·인수금액", tstate == "ready", tstate is not None, f"get_tenant_burden state={tstate}")
    docs = (root / "docs.json").exists()
    remarks = b.get("get_court_records", "sale_spec_remarks")
    add("권리분석", "매각물건명세서", docs, bool(remarks) or (root / "crawler.json").exists(),
        f"원문 텍스트 {'있음' if docs else '없음'}, 비고 요약 {'있음' if remarks else '없음'}", "D2·R2")
    lw = _opinions(root).get("lawyer") or {}
    cites = [c for f in lw.get("findings", []) or [] for c in f.get("citations", []) or []]
    ver = sum(1 for c in cites if c.get("verified"))
    add("권리분석", "법령·판례 검증", bool(cites) and ver == len(cites), bool(cites),
        f"변호사 인용 {len(cites)}건 중 검증 {ver}건" if lw else "변호사 의견 없음", "D9")

    # ---------------- 명도
    survey = b.get("get_court_records", "status_survey.occupancy", []) or []
    occ = b.get("get_safety_check", "checks.occupancy.result")
    add("명도", "점유자 확인", bool(survey) and bool(occ), bool(survey) or bool(occ),
        f"현황조사 {len(survey)}건, 안전점검 점유: {occ or '없음'} — 전입세대열람·현장 확인 필요", "D4")
    add("명도", "명도 기간 근거", False, True, "rules/eviction.yaml 실무 가정값(실측 보정 전)", "D13·M5")

    # ---------------- 적정가치
    trades = b.get("get_market_value", "comparable_trades", []) or []
    add("적정가치", "실거래 비교 사례", len(trades) >= 5, len(trades) >= 1,
        f"경매레이더 비교 사례 {len(trades)}건(국토부 전체 아님)", "D5·V1")
    br = _opinions(root).get("broker") or {}
    xa = br.get("extra_anchors") or []
    add("적정가치", "보강 앵커(k-skill 등)", bool(xa), False, f"공인중개사 추가 앵커 {len(xa)}건", "V1")
    conf = b.get("get_market_value", "value_range.confidence")
    add("적정가치", "시세 신뢰도", conf in ("높음", "보통"), conf is not None, f"경매레이더 시세 신뢰도 {conf}")
    cx = b.get("get_complex_info", "state")
    add("적정가치", "호가(현재 매물)", cx == "ready", cx is not None,
        f"get_complex_info state={cx or '미수집'} — 개별 매물 호가는 미연결", "D6")

    # ---------------- 입지
    add("입지", "입지 판정", b.get("get_location", "found") is not False and b.has("get_location"), False,
        "경매레이더 입지 " + ("있음" if b.get("get_location", "found") is not False and b.has("get_location") else "없음 — 점수 비어 있음"), "L2")
    add("입지", "토지이용계획", b.has("get_land_use_plan"), False, "get_land_use_plan " + ("수집" if b.has("get_land_use_plan") else "미수집"), "D12·L2")
    add("입지", "학군", b.has("get_school_zone"), False, "get_school_zone " + ("수집" if b.has("get_school_zone") else "미수집"), "D12")
    add("입지", "실제 이동시간", False, False, "직선거리만 사용", "L2")

    # ---------------- 입찰상한
    add("입찰상한", "예상 범위(경매레이더)", bool(b.get("estimate_bid", "expected_range.low")), False,
        str(b.get("estimate_bid", "expected_range.text")))
    add("입찰상한", "비용 구조", b.has("get_investment_return"), False, "get_investment_return " + ("있음" if b.has("get_investment_return") else "없음"))
    tx = _opinions(root).get("tax") or {}
    ov = (tx.get("cost_overrides") or {}).get("gain_tax_rate") or {}
    gok = bool(ov) and all(c.get("verified") for c in ov.get("citations", []) or []) and bool(ov.get("citations"))
    add("입찰상한", "양도세 반영", gok, bool(ov), "검증된 양도세율 " + ("반영" if gok else "없음(세전 기준)"), "D10")
    add("입찰상한", "시장지표·매각확률", b.has("get_market_indicators") and b.has("get_sale_probability"),
        b.has("get_market_indicators") or bool(b.get("estimate_bid", "this_round_sale_probability")),
        "get_market_indicators " + ("수집" if b.has("get_market_indicators") else "미수집"), "D11·V3")

    # ---------------- 웹
    add("웹", "좌표", (root / "geo.json").exists(), False, "geo.json " + ("있음" if (root / "geo.json").exists() else "없음 — 브라우저 지오코딩으로 채움"), "D7·W1")
    imgs = list((root / "images").glob("*")) if (root / "images").is_dir() else []
    add("웹", "이미지", bool(imgs), False, f"images/ {len(imgs)}장 — 크롤러 사진 수집 필요", "D3·W3")
    return G


def render(gaps: list[Gap]) -> str:
    L = ["| 영역 | 항목 | 상태 | 내용 | 보강 ID |", "|---|---|---|---|---|"]
    for g in gaps:
        L.append(f"| {g.area} | {g.item} | {g.status} | {g.detail} | {g.roadmap} |")
    n = {s: sum(1 for g in gaps if g.status == s) for s in ORDER}
    L.append("")
    L.append(f"OK {n['OK']} · 약함 {n['약함']} · 공백 {n['공백']}")
    return "\n".join(L) + "\n"
