"""현재 매물 호가 자체 수집기 — 네이버 부동산 모바일 지도(cluster articleList) 기반.

출처를 고른 이유: 공개 매물 호가를 아파트·오피스텔·빌라·단독·상가·토지 전 유형에 걸쳐
좌표 범위로 한 번에 볼 수 있는 곳이 사실상 이곳뿐이다(공공 API 에는 호가가 없다).

주의(반드시 읽을 것)
- 네이버 이용약관은 자동화된 수집을 제한한다. 그래서 기본값은 꺼져 있고, 환경변수
  NAVER_LAND_OPT_IN=1 을 사용자가 직접 켠 경우에만 돈다. 개인 분석 용도로, 요청 간격을
  충분히 두고(기본 2초) 물건당 몇 번만 부른다. 결과를 재배포하지 않는다.
- 비공식 엔드포인트라 예고 없이 바뀐다. 실패하면 조용히 넘어가지 않고 ok=false 로 남긴다.
- 호가는 집주인이 부르는 값이다. 적정가치에는 유형별 '호가–실거래 격차'만큼 낮춰 약한 가중치로만 넣는다.

좌표는 kakao_local.geocode 결과(geo.json)를 쓴다.
"""
from __future__ import annotations

import json
import os
import re
import statistics
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Callable

URL = "https://m.land.naver.com/cluster/ajax/articleList"
RLET = {"아파트": "APT", "오피스텔": "OPST", "빌라": "VL:YR", "단독": "DDDGG", "상가": "SG:SMS", "토지": "TJ", "기타": "SG:GJCG"}
TRADE = {"매매": "A1", "전세": "B1", "월세": "B2"}

Fetcher = Callable[[str, dict], dict]


def _default_fetch(url: str, headers: dict) -> dict:
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))


def manwon(s) -> int | None:
    """'3억 5,000' / '35000' / 35000 → 원."""
    if s is None:
        return None
    if isinstance(s, (int, float)):
        return int(s) * 10_000
    t = str(s).replace(",", "").replace(" ", "")
    m = re.fullmatch(r"(?:(\d+)억)?(\d+)?", t)
    if not m or not any(m.groups()):
        return None
    return (int(m.group(1) or 0) * 10_000 + int(m.group(2) or 0)) * 10_000


@dataclass
class NaverLand:
    fetch: Fetcher = _default_fetch
    pause: float = 2.0

    @classmethod
    def from_env(cls) -> "NaverLand":
        if os.environ.get("NAVER_LAND_OPT_IN") != "1":
            raise RuntimeError("호가 수집은 기본 꺼짐: 약관을 확인하고 NAVER_LAND_OPT_IN=1 로 직접 켜야 합니다.")
        return cls()

    def articles(self, lat: float, lng: float, ptype: str, trade: str = "매매", box_m: int = 400, pages: int = 2) -> list[dict]:
        dlat, dlng = box_m / 111_000, box_m / (111_000 * 0.8)
        out = []
        for page in range(1, pages + 1):
            q = {"rletTpCd": RLET.get(ptype, "APT"), "tradTpCd": TRADE[trade], "z": 17, "lat": lat, "lon": lng,
                 "btm": lat - dlat, "lft": lng - dlng, "top": lat + dlat, "rgt": lng + dlng, "page": page}
            time.sleep(self.pause)
            r = self.fetch(f"{URL}?{urllib.parse.urlencode(q)}",
                           {"User-Agent": "Mozilla/5.0", "Referer": "https://m.land.naver.com/"})
            body = r.get("body") or []
            out += [normalize(a, ptype, trade) for a in body]
            if not r.get("more"):
                break
        return out


def normalize(a: dict, ptype: str, trade: str) -> dict:
    return {
        "type": ptype, "trade": trade, "id": a.get("atclNo"), "name": a.get("atclNm"),
        "area_m2": _f(a.get("spc2")), "supply_m2": _f(a.get("spc1")), "floor": a.get("flrInfo"),
        "price": manwon(a.get("prc")), "rent": manwon(a.get("rentPrc")) if a.get("rentPrc") else None,
        "confirmed": a.get("atclCfmYmd"), "direction": a.get("direction"),
        "lat": _f(a.get("lat")), "lng": _f(a.get("lng")), "tags": a.get("tagList") or [],
    }


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def summarize(rows: list[dict], *, name: str | None, area: float | None, tol: float) -> dict:
    def same_name(r):
        a, b = re.sub(r"\s", "", name or ""), re.sub(r"\s", "", r.get("name") or "")
        return bool(a and b and (a in b or b in a))
    pool = [r for r in rows if r.get("price") and (not area or not r.get("area_m2") or abs(r["area_m2"] / area - 1) <= tol)]
    same = [r for r in pool if same_name(r)]
    use = same or pool
    prices = sorted(r["price"] for r in use)
    unit = sorted(int(r["price"] / r["area_m2"]) for r in use if r.get("area_m2"))
    return {
        "n": len(use), "scope": "same_building" if same else "nearby", "median": int(statistics.median(prices)) if prices else None,
        "low": prices[0] if prices else None, "high": prices[-1] if prices else None,
        "unit_median": int(statistics.median(unit)) if unit else None,
    }


def collect(geo: dict, ptype: str, name: str | None, area: float | None, client: NaverLand, tol: float = 0.10) -> dict:
    try:
        sale = client.articles(geo["lat"], geo["lng"], ptype, "매매")
        jeonse = client.articles(geo["lat"], geo["lng"], ptype, "전세", pages=1) if ptype in ("아파트", "오피스텔", "빌라", "단독") else []
    except Exception as e:  # 비공식 엔드포인트 — 실패를 숨기지 않는다
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    return {
        "ok": True, "found": bool(sale), "source": "네이버 부동산 매물 호가(자체 수집, 사용자 opt-in)",
        "query": {"lat": geo["lat"], "lng": geo["lng"], "type": ptype, "name": name, "area_m2": area, "tol": tol},
        "sale_summary": summarize(sale, name=name, area=area, tol=tol),
        "jeonse_summary": summarize(jeonse, name=name, area=area, tol=tol),
        "sale": sale[:60], "jeonse": jeonse[:30],
    }
