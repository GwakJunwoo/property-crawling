"""자체 입지 수집기 — 카카오 로컬 API(공식, REST 키) 기반.

경매레이더 get_location 이 우선이고, 이것은 보조다.
- 경매레이더 입지 판정이 없는 물건(found=false)은 이것으로 점수를 채운다.
- 둘 다 있으면 거리·개수를 교차검증해 차이를 메모로 남긴다.
- 주소 → 좌표(geo.json)도 여기서 만든다. 지도 웹이 쓴다.

결과는 경매레이더 get_location 과 같은 모양(location[topic, finding, nearest], parks)으로 저장해
analysis.location 이 같은 코드로 점수를 낸다. 기피시설은 get_nearby_risks.avoid_facilities 모양.

필요한 것: developers.kakao.com 앱 생성 → REST API 키 → 환경변수 KAKAO_REST_KEY.
클라우드 컨테이너에서는 dapi.kakao.com 이 막혀 있어 사용자 PC 에서
`python -m auction_pipeline crawl runs/<key> --kakao` 로 돌린다.
"""
from __future__ import annotations

import json
import math
import os
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Callable

BASE = "https://dapi.kakao.com/v2/local"

# topic: (방법, 코드/키워드, 반경 m, finding 문장 틀)
TOPICS = [
    ("전철역", "category", "SW8", 1200, "1.2km 내 전철역 {n}곳"),
    ("학교", "category", "SC4", 1000, "도보권 학교 {n}곳"),
    ("학원가", "category", "AC5", 700, "700m 내 학원 {n}곳"),
    ("병원", "keyword", "종합병원", 3000, "3km 내 종합병원 {n}곳"),
    ("버스정류장", "keyword", "버스정류장", 800, "800m 내 정류장 {n}곳"),
    ("상가·편의시설", "category", "CS2", 500, "500m 내 점포 {n}곳"),
    ("공공기관", "category", "PO3", 1000, "1km 내 공공기관 {n}곳"),
]
PARK = ("keyword", "공원", 1000)
AVOID = [("장례식장", 1000), ("화장장", 1500), ("납골당", 1000), ("쓰레기처리", 1500), ("폐기물", 1500),
         ("축사", 1000), ("모텔", 150), ("여관", 150), ("변전소", 300), ("교도소", 1500)]

Fetcher = Callable[[str, dict], dict]


def _default_fetch(url: str, headers: dict) -> dict:
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))


def haversine_m(lat1, lon1, lat2, lon2) -> float:
    R = 6_371_000
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R * math.asin(math.sqrt(a))


@dataclass
class KakaoLocal:
    rest_key: str
    fetch: Fetcher = _default_fetch
    pause: float = 0.1

    @classmethod
    def from_env(cls) -> "KakaoLocal":
        k = os.environ.get("KAKAO_REST_KEY")
        if not k:
            raise RuntimeError("환경변수 KAKAO_REST_KEY(카카오 REST API 키)가 필요합니다.")
        return cls(k)

    def _get(self, path: str, **q) -> dict:
        time.sleep(self.pause)
        return self.fetch(f"{BASE}/{path}?{urllib.parse.urlencode(q)}", {"Authorization": f"KakaoAK {self.rest_key}"})

    def geocode(self, address: str) -> dict | None:
        """지번/도로명 주소 → {lat, lng, matched}. 호수·층 표기는 떼고 찾는다."""
        import re
        tries = [address, re.sub(r"\s+\S*(층|호)\S*.*$", "", address), " ".join(address.split()[:4])]
        for q in dict.fromkeys(t for t in tries if t):
            r = self._get("search/address.json", query=q)
            docs = r.get("documents") or []
            if docs:
                d = docs[0]
                return {"lat": float(d["y"]), "lng": float(d["x"]), "matched": d.get("address_name"), "query": q,
                        "source": "kakao local search/address"}
        return None

    def around(self, lat: float, lng: float, method: str, what: str, radius: int, max_pages: int = 3) -> tuple[int, list[dict]]:
        path = "search/category.json" if method == "category" else "search/keyword.json"
        key = "category_group_code" if method == "category" else "query"
        docs, total = [], 0
        for page in range(1, max_pages + 1):
            r = self._get(path, **{key: what, "x": lng, "y": lat, "radius": radius, "sort": "distance", "page": page, "size": 15})
            total = (r.get("meta") or {}).get("total_count", total)
            docs += r.get("documents") or []
            if (r.get("meta") or {}).get("is_end", True):
                break
        out = [{"name": d.get("place_name"), "kind": (d.get("category_name") or "").split(" > ")[-1],
                "category": d.get("category_name"), "distance_m": int(d["distance"]) if d.get("distance") else None,
                "lat": float(d["y"]), "lng": float(d["x"])} for d in docs]
        return total, out


def collect(address: str, client: KakaoLocal) -> dict:
    g = client.geocode(address)
    if not g:
        return {"ok": True, "found": False, "source": "kakao", "summary": f"주소 좌표를 찾지 못함: {address}"}
    lat, lng = g["lat"], g["lng"]
    loc = []
    for topic, method, what, radius, tmpl in TOPICS:
        n, near = client.around(lat, lng, method, what, radius)
        if topic == "병원":
            near = [x for x in near if "종합병원" in (x.get("category") or "") or "종합" in (x.get("name") or "")]
            for x in near:
                x["kind"] = "종합병원"
            n = len(near)
        if topic == "학교":
            for x in near:
                nm = x.get("name") or ""
                x["kind"] = "초등학교" if "초등" in nm else "중학교" if "중학" in nm else "고등학교" if "고등" in nm else x["kind"]
        loc.append({"topic": topic, "finding": tmpl.format(n=n), "count": n, "nearest": near[:5]})
    _, parks = client.around(lat, lng, *PARK)
    avoid = []
    for kw, radius in AVOID:
        _, near = client.around(lat, lng, "keyword", kw, max(radius, 500), max_pages=1)
        avoid += [{**x, "kind": kw} for x in near if x.get("distance_m") is not None and x["distance_m"] <= 2000]
    by_kind: dict[str, int] = {}
    for a in avoid:
        by_kind[a["kind"]] = by_kind.get(a["kind"], 0) + 1
    return {
        "ok": True, "found": True, "source": "카카오 로컬 API(자체 수집, 경매레이더 보조)",
        "geo": g, "location": loc,
        "parks": [{"name": p["name"], "kind": p["kind"], "distance_m": p["distance_m"]} for p in parks[:5]],
        "avoid_facilities": {"count": len(avoid), "by_kind": by_kind,
                             "nearest": sorted(avoid, key=lambda x: x["distance_m"])[:20]},
    }
