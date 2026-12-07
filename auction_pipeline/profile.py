"""투자자 프로필: 입찰상한·자금계획·리스크 한도가 기대는 '내 조건'.

모든 값은 profile.yaml 에서 온다. 기본값은 보수적으로 잡았고, 실제 값은
본인이 채워야 한다(특히 cash_available·houses_owned·loan 관련 값).
"""
from __future__ import annotations

from dataclasses import dataclass, field, fields
from pathlib import Path

import yaml


@dataclass
class InvestorProfile:
    # 자금
    cash_available: int = 50_000_000          # 입찰·잔금·비용에 쓸 수 있는 현금(원). 1차 필터(기본) 기준
    cash_stretch: int | None = None           # 고려대상 최대 필요현금(원). 기본~이 값 사이는 패스 대신 '현금 추가 필요' 플래그
    # 필요현금 구간(사용자 요청 2026-12-07): 구간 상한 목록(원, 오름차순). 설정하면 2단계(기본/확장) 대신
    # 최저가 기준 필요현금으로 구간을 매기고, 그 구간 상한을 현금 제약으로 상한을 낸다. 예: [5천만, 1억, 1.5억, 2억]
    cash_tiers: list[int] | None = None
    loan_ltv: float = 0.40                    # 경락잔금대출 가정 LTV(낙찰가 기준). 규제지역 여부로 달라짐
    loan_cap: int | None = None               # 대출 절대 한도(원). None=제한 없음
    loan_rate: float = 0.05                   # 연 이자율 가정
    holding_months: int = 6                   # 낙찰~매도/임대까지 보유 개월(이자·관리비 부담)
    houses_owned: int = 0                     # 낙찰 전 보유 주택 수(취득세 중과 판단은 경매레이더/세무사 확인)

    # 대출 현실화(리뷰 P1-4)
    appraisal_ltv_cap: float = 0.70           # 감정가 대비 대출 한도(가정). 실제 한도 = min(낙찰가×LTV, 감정가×이 값) − 방공제
    loan_room_deduction: bool = True          # 주택 방공제(소액임차 최우선변제액) 적용. MCI·MCG 가입이 확정이면 false
    loan_rooms: int = 1                       # 방공제 방 수(아파트·빌라 한 호는 보통 1)
    loan_preapproved: int | None = None       # 은행 사전한도(원). 있으면 계산값보다 우선(작은 쪽)

    # 출구(사용자 결정 2026-12-07): 단기매도 기본, 전세·월세가 세후로 우월하면 최대 2.1년 보유
    allow_rent_hold: bool = True
    max_hold_months: int = 25                 # 2.1년 ≈ 25개월
    lease_up_months: int = 2                  # 명도 후 임차인 구하는 기간(가정)
    tenant_sale_discount: float = 0.03        # 임차인 낀 채 매도 시 할인(가정)
    holding_cost_rate_annual: float = 0.002   # 재산세·보험 등 보유비(매도가 대비 연, 가정)

    # 수익·안전마진
    min_after_tax_profit: int = 3_000_000     # 최소 세후 이익(원). 사용자 결정 2026-12-07 '최소 세후 수익 기준', 기본값은 조정 가능
    target_return: float = 0.0                # 총투자 대비 추가 요구 세후 수익률(리스크 프리미엄과 합산)
    value_haircut: float = 0.05               # 적정가치에 추가로 거는 보수적 할인
    repair_cost: int = 0                      # 수리비 가정(원)
    misc_cost_rate: float = 0.01              # 법무사·등기·중개보수 등 기타 비용(낙찰가 대비)
    exit_cost_rate: float = 0.005             # 매도 시 중개보수 등(적정가치 대비)

    # 리스크 한도
    max_assumed_burden: int = 0               # 떠안을 수 있는 인수금액 한도(원)
    allow_share_sale: bool = False            # 지분 경매 허용
    allow_special_rights: bool = False        # 유치권·법정지상권 등 특수권리 허용
    min_location_score: float = 40.0          # 입지 점수 하한(0~100)
    strategy: str = "임대"                    # 임대 | 실거주 | 단기매도

    extras: dict = field(default_factory=dict)

    def tier_bounds(self) -> list[int]:
        return sorted(int(x) for x in (self.cash_tiers or []) if x)

    def cash_limit(self) -> int:
        """고려하는 최대 필요현금: 구간이 있으면 마지막 구간 상한, 없으면 max(기본, 확장)."""
        t = self.tier_bounds()
        return t[-1] if t else max(self.cash_available, self.cash_stretch or 0)

    def tier_label(self, need: int | None) -> str:
        """필요현금 → 구간 이름('5천만 이하', '5천만~1억', ..., '2억 초과')."""
        t = self.tier_bounds()
        if need is None or not t:
            return "미정"
        lo = 0
        for u in t:
            if need <= u:
                return f"{_won(u)} 이하" if lo == 0 else f"{_won(lo)}~{_won(u)}"
            lo = u
        return f"{_won(t[-1])} 초과"

    @classmethod
    def load(cls, path: str | Path | None) -> "InvestorProfile":
        if path is None or not Path(path).exists():
            return cls()
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        known = {f.name for f in fields(cls)}
        kw = {k: v for k, v in data.items() if k in known}
        kw["extras"] = {k: v for k, v in data.items() if k not in known}
        return cls(**kw)


def _won(x: int) -> str:
    """50_000_000 → '5천만', 100_000_000 → '1억', 150_000_000 → '1.5억'."""
    if x >= 100_000_000:
        v = x / 100_000_000
        return f"{v:g}억"
    if x >= 10_000_000:
        return f"{x // 10_000_000}천만"
    return f"{x // 10_000:,}만"
