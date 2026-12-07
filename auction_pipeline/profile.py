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
    loan_ltv: float = 0.40                    # 경락잔금대출 가정 LTV(낙찰가 기준). 규제지역 여부로 달라짐
    loan_cap: int | None = None               # 대출 절대 한도(원). None=제한 없음
    loan_rate: float = 0.05                   # 연 이자율 가정
    holding_months: int = 6                   # 낙찰~매도/임대까지 보유 개월(이자·관리비 부담)
    houses_owned: int = 0                     # 낙찰 전 보유 주택 수(취득세 중과 판단은 경매레이더/세무사 확인)

    # 수익·안전마진
    target_return: float = 0.15               # 총투자 대비 요구 세전 수익률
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

    @classmethod
    def load(cls, path: str | Path | None) -> "InvestorProfile":
        if path is None or not Path(path).exists():
            return cls()
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        known = {f.name for f in fields(cls)}
        kw = {k: v for k, v in data.items() if k in known}
        kw["extras"] = {k: v for k, v in data.items() if k not in known}
        return cls(**kw)
