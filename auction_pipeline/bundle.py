"""CaseBundle: 파이프라인 전체가 공유하는 단일 데이터 계약.

경매레이더 MCP 응답, 법원경매 크롤러 결과, korean-law 조회 결과가 모두
``runs/<case_key>/raw/<tool>.json`` 형태로 한 폴더에 모이고, 모든 분석 모듈·
에이전트·대시보드는 이 번들만 읽는다. 원본 응답은 절대 수정하지 않는다
(감사 추적: 어떤 숫자가 어느 도구의 어느 필드에서 왔는지 항상 되짚을 수 있게).
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

# 단건 분석에 필요한 경매레이더 도구 목록(수집기와 스킬이 같은 목록을 쓴다)
CASE_TOOLS: tuple[str, ...] = (
    "get_case",
    "estimate_bid",
    "get_tenant_burden",
    "get_registry_summary",
    "get_safety_check",
    "get_court_records",
    "get_building_register",
    "get_market_value",
    "get_location",
    "get_nearby_risks",
    "get_sold_cases",
    "get_investment_return",
)
# 있으면 쓰는 도구(용도에 따라 해당 없음)
OPTIONAL_TOOLS: tuple[str, ...] = (
    "get_sale_probability",
    "get_market_indicators",
    "get_land_use_plan",
    "get_land_info",
    "get_complex_info",
    "get_school_zone",
    "get_redev_member_status",
)


@dataclass
class Evidence:
    """분석 결과 한 줄이 기대는 근거. 리포트에서 출처로 그대로 찍힌다."""

    tool: str
    path: str
    value: Any = None

    def cite(self) -> str:
        v = "" if self.value is None else f" = {self.value}"
        return f"경매레이더 {self.tool}.{self.path}{v}"

    def to_dict(self) -> dict:
        return {"tool": self.tool, "path": self.path, "value": self.value}


@dataclass
class CaseBundle:
    case_key: str
    raw: dict[str, dict] = field(default_factory=dict)
    crawler: dict | None = None
    root: Path | None = None

    # ---------- 로딩 ----------
    @classmethod
    def load(cls, root: str | Path) -> "CaseBundle":
        root = Path(root)
        raw_dir = root / "raw" if (root / "raw").is_dir() else root
        raw: dict[str, dict] = {}
        hashes: dict[str, str] = {}
        for p in sorted(raw_dir.glob("*.json")):
            data = p.read_bytes()
            hashes[p.stem] = hashlib.sha256(data).hexdigest()
            raw[p.stem] = json.loads(data.decode("utf-8"))
        crawler = None
        cp = root / "crawler.json"
        if cp.exists():
            crawler = json.loads(cp.read_text(encoding="utf-8"))
        key = root.name
        b = cls(case_key=key, raw=raw, crawler=crawler, root=root)
        b.raw_sha256 = hashes   # 판정이 어떤 입력 바이트로 나왔는지(같은 입력=같은 판정 감사용)
        return b

    # ---------- 접근자 ----------
    def has(self, tool: str) -> bool:
        r = self.raw.get(tool)
        return bool(r) and r.get("ok", True) and r.get("found", True)

    def get(self, tool: str, path: str, default: Any = None) -> Any:
        """'a.b.0.c' 형태 경로로 값을 꺼낸다. 없으면 default."""
        cur: Any = self.raw.get(tool)
        if cur is None:
            return default
        for part in path.split("."):
            if isinstance(cur, list):
                try:
                    cur = cur[int(part)]
                except (ValueError, IndexError):
                    return default
            elif isinstance(cur, dict):
                if part not in cur:
                    return default
                cur = cur[part]
            else:
                return default
        return cur

    def ev(self, tool: str, path: str) -> Evidence:
        return Evidence(tool, path, self.get(tool, path))

    @property
    def case(self) -> dict:
        c = self.get("get_case", "case") or {}
        if not c:
            for t in self.raw.values():
                if isinstance(t.get("case"), dict):
                    return t["case"]
        return c

    @property
    def case_no(self) -> str:
        return self.case.get("case_no", self.case_key)

    @property
    def sale_date(self) -> date | None:
        s = self.case.get("sale_date")
        return date.fromisoformat(s) if s else None

    @property
    def as_of(self) -> datetime | None:
        stamps = []
        for t in self.raw.values():
            s = t.get("as_of")
            if not s:
                continue
            try:
                stamps.append(datetime.fromisoformat(s.replace(" ", "T")) if len(s) > 10 else datetime.fromisoformat(s + "T00:00"))
            except ValueError:
                continue
        return min(stamps) if stamps else None

    def missing_tools(self) -> list[str]:
        """수집 자체가 안 된 도구(파일 없음·오류)."""
        return [t for t in CASE_TOOLS if t not in self.raw or not self.raw[t].get("ok", True)]

    def empty_tools(self) -> list[str]:
        """수집은 됐지만 출처에 자료가 없는 도구(found=false 또는 본문 비어 있음)."""
        out = []
        for t in CASE_TOOLS:
            r = self.raw.get(t)
            if r is not None and r.get("ok", True) and (r.get("found") is False or ("building" in r and r.get("building") is None)):
                out.append(t)
        return out

    # ---------- 교차 검증 ----------
    def reconcile(self) -> list[dict]:
        """같은 사실(감정가·최저가·매각기일·상태)을 여러 출처가 같게 말하는지 대조한다.

        경매레이더 도구끼리, 그리고 법원경매 크롤러 결과(crawler.json)와도 비교한다.
        불일치는 숨기지 않고 리스크로 올린다: 기일 변경·취하·정정이 가장 흔한 원인이다.
        """
        fields = ("appraisal_price", "min_bid_price", "sale_date", "status")
        seen: dict[str, dict[str, Any]] = {f: {} for f in fields}
        for tool, payload in self.raw.items():
            c = payload.get("case") if isinstance(payload.get("case"), dict) else payload
            for f in fields:
                if f in c and c[f] is not None:
                    seen[f][tool] = c[f]
        if self.crawler:
            for f in fields:
                if self.crawler.get(f) is not None:
                    seen[f]["court_crawler"] = self.crawler[f]
        issues = []
        for f, by_src in seen.items():
            if len(set(map(str, by_src.values()))) > 1:
                issues.append({"field": f, "values": by_src})
        return issues
