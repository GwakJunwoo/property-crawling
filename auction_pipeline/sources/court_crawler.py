"""기존 courtAuction 크롤러 결과(auction_df.csv)를 CaseBundle 의 crawler.json 으로 변환.

경매레이더와 법원경매정보 원자료를 대조(reconcile)하는 두 번째 출처로 쓴다.
크롤러 컬럼: court, case_no, item_no, appraisal_price, min_bid_price, sale_date, status ...
"""
from __future__ import annotations

import csv
import re
from pathlib import Path


def _won(s: str | None) -> int | None:
    if s is None:
        return None
    d = re.sub(r"[^\d]", "", str(s))
    return int(d) if d else None


def _date(s: str | None) -> str | None:
    m = re.search(r"(\d{4})[.\-/](\d{1,2})[.\-/](\d{1,2})", s or "")
    return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}" if m else None


def _norm_case(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


def find_row(csv_path: str | Path, case_no: str, item_no: int | None = None) -> dict | None:
    with open(csv_path, encoding="utf-8-sig") as fh:
        for row in csv.DictReader(fh):
            cn = _norm_case(row.get("case_no") or row.get("case_no(line)", "").split("\n")[-1])
            if cn != _norm_case(case_no):
                continue
            if item_no is not None and row.get("item_no") and _won(row["item_no"]) not in (None, item_no):
                continue
            return to_bundle_fields(row)
    return None


def to_bundle_fields(row: dict) -> dict:
    status = (row.get("status") or "").strip() or None
    return {
        "source": "courtauction.go.kr (property-crawling/courtAuction)",
        "court": row.get("court"),
        "case_no": _norm_case(row.get("case_no", "")),
        "appraisal_price": _won(row.get("appraisal_price")),
        "min_bid_price": _won(row.get("min_bid_price")),
        "sale_date": _date(row.get("sale_date")),
        # 법원 사이트 상태 문구는 경매레이더와 표현이 달라 비교 대상에서 뺀다(None)
        "status": None,
        "raw_status": status,
    }
