"""국토교통부 실거래가 자체 수집기 (공공데이터포털 data.go.kr 공식 OpenAPI).

출처를 고른 이유: 국토부 실거래가는 신고 의무 기반의 '실제 거래가'이고, 공공데이터포털에서
이용허락(공공누리)으로 공개된다. 크롤링 약관 문제가 없고 유형별(아파트·오피스텔·연립다세대·
단독다가구·상업업무용·토지) 서비스가 따로 있어 유형 구분 분석에 그대로 맞는다.

필요한 것: data.go.kr 회원가입 → 아래 서비스 각각 '활용신청'(자동승인) → 일반 인증키(Decoding)
를 환경변수 DATA_GO_KR_KEY 로. 클라우드 컨테이너에서는 apis.data.go.kr 가 막혀 있어
사용자 PC 또는 허용된 환경에서 `python -m auction_pipeline crawl runs/<key> --molit` 로 돌린다.

엔드포인트·응답 태그는 PublicDataReader(MIT) 의 molit.py 와 공공데이터포털 명세를 따랐다.
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Callable

BASE = "https://apis.data.go.kr/1613000"
SERVICES = {
    # 우리 유형 → {거래: 서비스명}
    "아파트": {"매매": "RTMSDataSvcAptTradeDev", "전월세": "RTMSDataSvcAptRent"},
    "오피스텔": {"매매": "RTMSDataSvcOffiTrade", "전월세": "RTMSDataSvcOffiRent"},
    "빌라": {"매매": "RTMSDataSvcRHTrade", "전월세": "RTMSDataSvcRHRent"},
    "단독": {"매매": "RTMSDataSvcSHTrade", "전월세": "RTMSDataSvcSHRent"},
    "상가": {"매매": "RTMSDataSvcNrgTrade"},
    "토지": {"매매": "RTMSDataSvcLandTrade"},
}
NAME_TAGS = ("aptNm", "offiNm", "mhouseNm", "buildingUse", "jimok")
AREA_TAGS = ("excluUseAr", "buildingAr", "dealArea", "totalFloorAr")
CODES = Path(__file__).resolve().parent.parent / "rules" / "sigungu_codes.json"
SIDO_ALIASES = {
    "서울": "서울특별시", "부산": "부산광역시", "대구": "대구광역시", "인천": "인천광역시", "광주": "광주광역시",
    "대전": "대전광역시", "울산": "울산광역시", "경기": "경기도", "강원": "강원도", "강원특별자치도": "강원도",
    "충북": "충청북도", "충남": "충청남도", "전북": "전라북도", "전북특별자치도": "전라북도", "전남": "전라남도",
    "경북": "경상북도", "경남": "경상남도", "제주": "제주특별자치도",
}

Fetcher = Callable[[str], str]


def _default_fetch(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "auction-pipeline/0.2 (+personal research)"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read().decode("utf-8")


# ------------------------------------------------------------------ 주소 → 시군구 코드
def lawd_cd(address: str) -> str | None:
    """'인천광역시 서구 청라동 …' → '28260'. 세종은 36110."""
    codes = json.loads(CODES.read_text(encoding="utf-8"))["codes"]
    toks = address.split()
    if not toks:
        return None
    sido = SIDO_ALIASES.get(toks[0], toks[0])
    if sido.startswith("세종"):
        return "36110"
    table = codes.get(sido)
    if not table:
        return None
    # '수원시 장안구'처럼 두 단어 시군구를 먼저
    if len(toks) >= 3 and f"{toks[1]} {toks[2]}" in table:
        return table[f"{toks[1]} {toks[2]}"]
    return table.get(toks[1]) if len(toks) >= 2 else None


def dong_of(address: str) -> str | None:
    m = re.search(r"\s(\S+?[동읍면리가])\s", " " + address + " ")
    return m.group(1) if m else None


# ------------------------------------------------------------------ 응답 파싱
def _int(s) -> int | None:
    if s is None:
        return None
    s = str(s).replace(",", "").strip()
    return int(float(s)) if re.fullmatch(r"-?\d+(\.\d+)?", s) else None


def _float(s) -> float | None:
    try:
        return float(str(s).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def parse(xml_text: str, ptype: str, trade: str) -> list[dict]:
    """XML 응답 → 정규화 행. 금액은 원 단위(응답은 만원). 해제(취소)된 거래는 canceled=True."""
    root = ET.fromstring(xml_text)
    code = root.findtext(".//resultCode")
    if code not in (None, "000", "00"):
        raise RuntimeError(f"국토부 API 오류 {code}: {root.findtext('.//resultMsg')}")
    err = root.findtext(".//returnAuthMsg") or root.findtext(".//errMsg")
    if err:
        raise RuntimeError(f"국토부 API 인증 오류: {err}")
    rows = []
    for it in root.iter("item"):
        g = lambda t: (it.findtext(t) or "").strip() or None
        y, m, d = _int(g("dealYear")), _int(g("dealMonth")), _int(g("dealDay"))
        name = next((g(t) for t in NAME_TAGS if g(t)), None)
        area = next((_float(g(t)) for t in AREA_TAGS if g(t)), None)
        amount = _int(g("dealAmount"))
        rows.append({
            "type": ptype,
            "trade": trade,
            "name": name,
            "dong": g("umdNm"),
            "jibun": g("jibun"),
            "area_m2": area,
            "land_area_m2": _float(g("plottageAr") or g("landAr")),
            "floor": _int(g("floor")),
            "year_built": _int(g("buildYear")),
            "price": amount * 10_000 if amount is not None else None,
            "deposit": (_int(g("deposit")) or 0) * 10_000 if g("deposit") else None,
            "monthly_rent": (_int(g("monthlyRent")) or 0) * 10_000 if g("monthlyRent") is not None else None,
            "deal_date": f"{y:04d}-{m:02d}-{d:02d}" if y and m and d else None,
            "traded_month": f"{y:04d}-{m:02d}" if y and m else None,
            "canceled": bool(g("cdealType")),
            "share_deal": g("shareDealingType"),
            "land_use": g("landUse"),
            "building_use": g("buildingUse"),
        })
    return rows


@dataclass
class MolitClient:
    service_key: str
    fetch: Fetcher = _default_fetch
    pause: float = 0.2

    @classmethod
    def from_env(cls) -> "MolitClient":
        key = os.environ.get("DATA_GO_KR_KEY")
        if not key:
            raise RuntimeError("환경변수 DATA_GO_KR_KEY(공공데이터포털 일반 인증키, Decoding) 가 필요합니다.")
        return cls(key)

    def month(self, ptype: str, trade: str, lawd: str, ym: str) -> list[dict]:
        svc = SERVICES[ptype][trade]
        out, page = [], 1
        while True:
            q = urllib.parse.urlencode({"serviceKey": self.service_key, "LAWD_CD": lawd, "DEAL_YMD": ym,
                                        "pageNo": page, "numOfRows": 1000})
            rows = parse(self.fetch(f"{BASE}/{svc}/get{svc}?{q}"), ptype, trade)
            out += rows
            if len(rows) < 1000:
                return out
            page += 1
            time.sleep(self.pause)

    def range(self, ptype: str, trade: str, lawd: str, end: date, months: int) -> list[dict]:
        rows = []
        y, m = end.year, end.month
        for _ in range(months):
            rows += self.month(ptype, trade, lawd, f"{y:04d}{m:02d}")
            time.sleep(self.pause)
            m -= 1
            if m == 0:
                y, m = y - 1, 12
        return rows


# ------------------------------------------------------------------ 비교 사례 고르기
def _norm(s: str | None) -> str:
    return re.sub(r"[\s()·\-]", "", s or "")


def select_comparables(rows: list[dict], *, name: str | None, dong: str | None, area: float | None,
                       tol: float = 0.10, include_canceled: bool = False) -> list[dict]:
    """같은 단지(이름 포함 관계) 우선, 없으면 같은 동. 면적 ±tol. 해제 거래 제외.
    각 행에 match='same_complex'|'same_dong' 와 unit_price(원/㎡)를 붙인다."""
    out = []
    nn = _norm(name)
    for r in rows:
        if r.get("canceled") and not include_canceled:
            continue
        rn = _norm(r.get("name"))
        same_complex = bool(nn and rn and (nn in rn or rn in nn))
        same_dong = bool(dong and r.get("dong") and r["dong"].strip() == dong)
        if not (same_complex or same_dong):
            continue
        if area and r.get("area_m2") and abs(r["area_m2"] / area - 1) > tol and r["type"] not in ("토지", "상가"):
            continue
        x = dict(r)
        x["match"] = "same_complex" if same_complex else "same_dong"
        val = r.get("price") if r["trade"] == "매매" else r.get("deposit")
        x["unit_price"] = int(val / r["area_m2"]) if val and r.get("area_m2") else None
        out.append(x)
    out.sort(key=lambda r: r.get("deal_date") or "", reverse=True)
    return out


def summarize_rents(rows: list[dict]) -> dict:
    """전월세 비교 사례 요약: 전세 보증금 중앙값, 월세(보증금·월세) 중앙값, 전세가율 계산용."""
    import statistics as st
    jeonse = [r["deposit"] for r in rows if r.get("deposit") and not r.get("monthly_rent")]
    wolse = [(r["deposit"], r["monthly_rent"]) for r in rows if r.get("monthly_rent")]
    return {
        "jeonse_n": len(jeonse),
        "jeonse_median": int(st.median(jeonse)) if jeonse else None,
        "wolse_n": len(wolse),
        "wolse_deposit_median": int(st.median([d for d, _ in wolse])) if wolse else None,
        "wolse_rent_median": int(st.median([m for _, m in wolse])) if wolse else None,
    }


def collect(case: dict, ptype: str, client: MolitClient, today: date, months: int = 24, tol: float = 0.10) -> dict:
    """사건 1건에 대해 매매·전월세 비교 사례를 모아 raw/molit_trades.json 형식으로 돌려준다."""
    addr = case.get("address") or ""
    lawd = lawd_cd(addr)
    if not lawd:
        return {"ok": False, "error": f"시군구 코드를 찾지 못함: {addr}"}
    dong = dong_of(addr)
    name = case.get("building_name") or _guess_name(addr)
    area = case.get("area_m2")
    svc = SERVICES.get(ptype)
    if not svc:
        return {"ok": False, "error": f"유형 {ptype} 은 국토부 실거래 서비스가 없음"}
    trades = select_comparables(client.range(ptype, "매매", lawd, today, months), name=name, dong=dong, area=area, tol=tol)
    rents = []
    if "전월세" in svc:
        rents = select_comparables(client.range(ptype, "전월세", lawd, today, min(months, 12)), name=name, dong=dong, area=area, tol=tol)
    return {
        "ok": True, "found": bool(trades), "source": "국토교통부 실거래가 공개시스템(data.go.kr OpenAPI)",
        "as_of": today.isoformat(), "query": {"lawd_cd": lawd, "dong": dong, "name": name, "area_m2": area,
                                               "type": ptype, "months": months, "area_tol": tol},
        "trades": trades, "rents": rents, "rent_summary": summarize_rents(rents),
    }


def _guess_name(address: str) -> str | None:
    """주소 끝의 '청라에일린의뜰 3층318호' 에서 건물명 추출."""
    m = re.search(r"\d+(?:-\d+)?\s+(.+?)\s+(?:제?\S*동\s+)?(?:제?\d+층|지하|\d+호)", address)
    return m.group(1) if m else None
