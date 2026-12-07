"""입지 분석.

경매레이더 get_location(편의 요소)과 get_nearby_risks(기피·위험 요소)를
하나의 점수(0~100)와 근거 표로 만든다. 가중치는 투자 전략(임대/실거주/단기매도)에
따라 다르고 rules/location.yaml 에서 바꿀 수 있다. 점수의 모든 구성요소에
원본 거리·개수가 따라붙어 '왜 이 점수인가'를 되짚을 수 있다.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from ..bundle import CaseBundle

RULES = Path(__file__).resolve().parent.parent / "rules" / "location.yaml"


@dataclass
class LocationResult:
    score: float | None
    strategy: str
    components: list[dict] = field(default_factory=list)
    penalties: list[dict] = field(default_factory=list)
    regime: dict = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "score": None if self.score is None else round(self.score, 1),
            "strategy": self.strategy,
            "components": self.components,
            "penalties": self.penalties,
            "regime": self.regime,
            "notes": self.notes,
        }


def load_rules(path: Path = RULES) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _dist_score(d: float | None, good: float, bad: float) -> float:
    if d is None:
        return 0.0
    if d <= good:
        return 100.0
    if d >= bad:
        return 0.0
    return 100.0 * (bad - d) / (bad - good)


def _count_score(n: int | None, target: float) -> float:
    if not n:
        return 0.0
    return min(n / target, 1.0) * 100.0


def _count_from(finding: str | None) -> int | None:
    m = re.search(r"(\d+)\s*곳", finding or "")
    return int(m.group(1)) if m else None


def analyze(b: CaseBundle, strategy: str = "임대", rules: dict | None = None) -> LocationResult:
    rules = rules or load_rules()
    radar_ok = b.has("get_location") and b.get("get_location", "found") is not False and bool(b.get("get_location", "location"))
    self_ok = b.has("self_location") and b.get("self_location", "found") is not False and bool(b.get("self_location", "location"))
    if not radar_ok and not self_ok:
        return LocationResult(None, strategy, notes=["경매레이더 입지 판정 없음, 자체 입지(카카오) 미수집: 입지 점수 계산 불가 → crawl --kakao"])
    src = "get_location" if radar_ok else "self_location"
    src_notes = ["출처: 경매레이더 입지 판정"] if radar_ok else ["출처: 자체 입지(카카오 로컬) — 경매레이더 입지 판정이 없어 보조자료로 점수 산출"]
    weights: dict = rules["weights"].get(strategy) or rules["weights"]["임대"]
    topics = {t.get("topic"): t for t in b.get(src, "location", []) or []}
    if radar_ok and self_ok:  # 교차검증: 같은 항목 최근접 거리 차이
        st = {t.get("topic"): t for t in b.get("self_location", "location", []) or []}
        for k in ("전철역", "학교", "버스정류장"):
            a = ((topics.get(k) or {}).get("nearest") or [{}])[0].get("distance_m")
            c = ((st.get(k) or {}).get("nearest") or [{}])[0].get("distance_m")
            if a is not None and c is not None and abs(a - c) > 200:
                src_notes.append(f"교차검증 차이: {k} 최근접 경매레이더 {a}m vs 카카오 {c}m")

    comps: list[dict] = []

    def add(key: str, label: str, score: float, raw: dict):
        comps.append({"key": key, "label": label, "score": round(score, 1), "weight": weights.get(key, 0), "raw": raw})

    cfg = rules["curves"]
    # 전철
    t = topics.get("전철역", {})
    near = (t.get("nearest") or [{}])[0].get("distance_m")
    n = _count_from(t.get("finding"))
    s = 0.7 * _dist_score(near, **cfg["subway_dist"]) + 0.3 * _count_score(n, cfg["subway_count_target"])
    add("subway", "전철역", s, {"nearest_m": near, "count_1200m": n})
    # 학교(초등 최근접)
    t = topics.get("학교", {})
    elem = next((x for x in t.get("nearest") or [] if "초등" in (x.get("kind") or x.get("name", ""))), None)
    add("school", "초등학교", _dist_score(elem and elem.get("distance_m"), **cfg["school_dist"]),
        {"nearest_elementary_m": elem and elem.get("distance_m"), "walkable_schools": _count_from(t.get("finding"))})
    # 학원가
    t = topics.get("학원가", {})
    n = _count_from(t.get("finding"))
    add("academy", "학원가", _count_score(n, cfg["academy_count_target"]), {"count_700m": n})
    # 병원
    t = topics.get("병원", {})
    gen = next((x for x in t.get("nearest") or [] if "종합" in (x.get("kind") or "")), None)
    add("hospital", "종합병원", _dist_score(gen and gen.get("distance_m"), **cfg["hospital_dist"]),
        {"nearest_general_hospital_m": gen and gen.get("distance_m")})
    # 버스
    t = topics.get("버스정류장", {})
    n = _count_from(t.get("finding"))
    add("bus", "버스정류장", _count_score(n, cfg["bus_count_target"]), {"count_800m": n})
    # 생활편의
    t = topics.get("상가·편의시설", {})
    n = _count_from(t.get("finding"))
    add("amenity", "생활편의", _count_score(n, cfg["amenity_count_target"]), {"count_500m": n})
    # 공원
    parks = b.get(src, "parks", []) or []
    pd = min((p.get("distance_m") for p in parks if p.get("distance_m") is not None), default=None)
    add("park", "공원", _dist_score(pd, **cfg["park_dist"]), {"nearest_park_m": pd})

    wsum = sum(c["weight"] for c in comps) or 1.0
    base = sum(c["score"] * c["weight"] for c in comps) / wsum

    # ---- 감점: 기피시설·전력시설
    penalties: list[dict] = []
    pen_cfg = rules["avoid_facilities"]
    kind_w = pen_cfg["kind_weights"].get(strategy) or pen_cfg["kind_weights"]["임대"]
    total_pen = 0.0
    avoid_src = ("get_nearby_risks", "avoid_facilities") if b.has("get_nearby_risks") else ("self_location", "avoid_facilities")
    for fac in b.get(avoid_src[0], f"{avoid_src[1]}.nearest", []) or []:
        kind = fac.get("kind", "")
        w = next((v for k, v in kind_w.items() if k in kind), kind_w.get("기타", 1.0))
        radius = next((v for k, v in pen_cfg["radius_m"].items() if k in kind), pen_cfg["radius_m"]["기타"])
        d = fac.get("distance_m")
        if d is None or d >= radius:
            continue
        p = pen_cfg["per_facility_points"] * w * (1 - d / radius)
        total_pen += p
        penalties.append({"kind": kind, "distance_m": d, "points": round(p, 2)})
    total_pen = min(total_pen, pen_cfg["cap_points"])

    pw = b.get("get_nearby_risks", "power_infra", {}) or {}
    if (pw.get("tower_estimated_in_parcel") or 0) > 0:
        penalties.append({"kind": "필지 내 철탑 추정", "points": rules["power"]["tower_in_parcel"]})
        total_pen += rules["power"]["tower_in_parcel"]
    line = pw.get("nearest_line") or {}
    if isinstance(line, dict) and line.get("distance_m") is not None and line["distance_m"] <= rules["power"]["line_near_m"]:
        penalties.append({"kind": "송전선 근접", "distance_m": line["distance_m"], "points": rules["power"]["line_near"]})
        total_pen += rules["power"]["line_near"]

    score = max(0.0, min(100.0, base - total_pen))

    regime = {
        "regulated_areas": [r.get("type") for r in b.get("get_nearby_risks", "regulated_areas", []) or []],
        "redevelopment_zones": b.get("get_nearby_risks", "redevelopment_zones", []) or [],
        "district_unit_plan": [d.get("name") for d in b.get("get_nearby_risks", "district_unit_plan", []) or []],
    }
    notes = list(src_notes)
    cnt = b.get(avoid_src[0], f"{avoid_src[1]}.count")
    if cnt:
        notes.append(f"반경 2km 기피시설 {cnt}곳 {b.get(avoid_src[0], f"{avoid_src[1]}.by_kind")}")
    if any("모텔" in p["kind"] or "여관" in p["kind"] for p in penalties):
        notes.append("숙박업소 밀집 지역: 가족 실거주 수요는 약하고 1인 임대 수요 위주일 수 있음")
    res = LocationResult(score, strategy, comps, penalties, regime, notes)
    res.regime["source"] = src
    return res
