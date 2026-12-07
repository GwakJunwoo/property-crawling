"""물건 유형 구분: 아파트·오피스텔·빌라·단독·상가·토지(+기타).

경매레이더 property_type 문자열을 rules/property_types.yaml 의 유형으로 묶는다.
적정가치(비교 범위·단가 환산·유동성 할인), 유형별 위험, 세금 경로, 명도 법률이 이 결과로 갈린다.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

RULES = Path(__file__).resolve().parent / "rules" / "property_types.yaml"


@dataclass(frozen=True)
class PType:
    name: str
    raw: str
    cfg: dict

    @property
    def valuation(self) -> dict:
        return self.cfg.get("valuation", {})

    def to_dict(self) -> dict:
        return {"class": self.name, "raw": self.raw, "molit": self.cfg.get("molit"), "housing": self.cfg.get("housing"),
                "eviction_law": self.cfg.get("eviction_law"), "tax_path": self.cfg.get("tax_path"),
                "valuation": self.valuation}


@lru_cache(maxsize=1)
def _rules() -> dict:
    return yaml.safe_load(RULES.read_text(encoding="utf-8"))["classes"]


def classify(property_type: str | None) -> PType:
    raw = (property_type or "").strip()
    for name, cfg in _rules().items():
        for tok in cfg.get("match", []):
            if (len(tok) <= 1 and raw == tok) or (len(tok) > 1 and tok in raw):
                return PType(name, raw, cfg)
    return PType("기타", raw, _rules()["기타"])
