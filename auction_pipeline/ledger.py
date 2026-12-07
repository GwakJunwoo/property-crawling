"""트랙레코드 원장(포워드 테스트).

과거 시점의 경매레이더 데이터를 재현할 수 없으므로 백테스트 대신, 모든 판정을
매각기일 '전에' 원장에 기록하고 결과가 나온 뒤 채점한다(페이퍼트레이딩).
원장은 append-only JSONL 이고, 기록 시점의 해시를 남겨 사후 수정을 막는다.

채점 지표
- range_hit: 실제 낙찰가가 경매레이더 예상 범위 안이었나(경매레이더 범위의 보정도)
- sale_brier: 이번 회차 매각확률 예측의 Brier score(낮을수록 좋음)
- would_win: 내 상한으로 썼다면 이겼나(낙찰가 ≤ 상한). 패스 판정은 '안 샀다'로 기록
- avoided_loss: 패스했는데 그 물건이 낙찰가 < 최저가 수준으로 재유찰/재매각됐나 등은 수동 주석
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path


def _hash(rec: dict) -> str:
    return hashlib.sha256(json.dumps(rec, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]


def record_from_decision(d: dict) -> dict:
    m = d["meta"]
    rng = m.get("estimate_range") or {}
    rec = {
        "type": "prediction",
        "recorded_at": datetime.now().isoformat(timespec="seconds"),
        "case_no": m["case_no"],
        "court": m.get("court"),
        "item_no": m.get("item_no"),
        "sale_date": m.get("sale_date"),
        "verdict": d["verdict"],
        "ceiling": d["ceiling"].get("ceiling"),
        "range_low": rng.get("low"),
        "range_high": rng.get("high"),
        "sale_probability_pct": m.get("sale_probability_pct"),
        "fair_value": d["valuation"].get("fair_value"),
        "location_score": d["location"].get("score"),
        "worst_risk": d["document_risk"].get("worst"),
    }
    rec["hash"] = _hash(rec)
    return rec


def append(path: Path, rec: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def read(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def outcome(case_no: str, sold: bool, price: int | None, court: str | None = None, item_no: int | None = None,
            source: str = "") -> dict:
    rec = {"type": "outcome", "recorded_at": datetime.now().isoformat(timespec="seconds"),
           "case_no": case_no, "court": court, "item_no": item_no, "sold": sold, "price": price, "source": source}
    rec["hash"] = _hash(rec)
    return rec


def _key(r: dict) -> tuple:
    return (r["case_no"], r.get("court"), r.get("item_no") or 1)


def score(records: list[dict]) -> dict:
    preds: dict = {}
    outs: dict = {}
    for r in records:
        k = _key(r)
        if r["type"] == "prediction":
            # 매각기일 전 마지막 예측만 채점(기록 시점이 기일 이후면 무효)
            if r.get("sale_date") and r["recorded_at"][:10] > r["sale_date"]:
                continue
            preds[k] = r
        elif r["type"] == "outcome":
            outs[k] = r
    rows = []
    for k, p in preds.items():
        o = outs.get(k)
        if not o:
            continue
        row = {"case_no": p["case_no"], "verdict": p["verdict"], "sold": o["sold"], "price": o.get("price")}
        prob = p.get("sale_probability_pct")
        if prob is not None:
            row["sale_brier"] = round((prob / 100 - (1.0 if o["sold"] else 0.0)) ** 2, 4)
        if o["sold"] and o.get("price"):
            if p.get("range_low") and p.get("range_high"):
                row["range_hit"] = p["range_low"] <= o["price"] <= p["range_high"]
                row["range_err_pct"] = round((o["price"] - (p["range_low"] + p["range_high"]) / 2)
                                             / ((p["range_low"] + p["range_high"]) / 2), 4)
            if p.get("ceiling"):
                row["would_win"] = p["ceiling"] >= o["price"]
        rows.append(row)

    def mean(xs):
        xs = [x for x in xs if x is not None]
        return round(sum(xs) / len(xs), 4) if xs else None

    return {
        "n_scored": len(rows),
        "n_pending": len([k for k in preds if k not in outs]),
        "range_hit_rate": mean([1.0 if r["range_hit"] else 0.0 for r in rows if "range_hit" in r]),
        "mean_sale_brier": mean([r.get("sale_brier") for r in rows]),
        "bid_verdicts_would_win_rate": mean([1.0 if r["would_win"] else 0.0 for r in rows
                                             if "would_win" in r and r["verdict"] in ("입찰", "조건부")]),
        "rows": rows,
    }
