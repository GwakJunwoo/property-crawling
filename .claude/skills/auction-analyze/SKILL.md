---
name: auction-analyze
description: 부동산 경매 물건 탐색부터 최종 판정·입찰상한 제안까지 돌리는 토탈 오케스트레이션. "경매 물건 찾아줘", "이 사건 분석해줘", "얼마까지 써도 돼", "입찰할까", "2026타경…" 이 나오면 쓴다. 경매레이더 수집 → 결정론적 분석 → 변호사·공인중개사·리스크 관리자·세무사 겸 회계사 agent 병렬 검토 → 코드 판정 → 리포트 → 트랙레코드 원장 기록 순서로 진행한다.
---

# 경매 토탈 오케스트레이션

이 스킬은 **오케스트레이터** 역할이다. 판단의 숫자와 gate 는 `auction_pipeline` 코드가 내고, 너는 수집·에이전트 호출·결과 전달을 맡는다. 코드가 낸 판정을 말로 뒤집지 않는다.

## 0. 준비 확인
- `profile.yaml` 이 없으면 `profile.example.yaml` 을 복사하고 사용자에게 가용현금·보유주택수·전략·목표수익률을 묻는다(묻기 전엔 기본값으로 돌리되 리포트에 '기본값' 표시).
- 경매레이더·korean-law·TaxDoctor 도구가 보이는지 확인한다. 없는 것은 사용자에게 알리고, 해당 agent 의 인용은 미검증으로 남는다.

## 1. 탐색(사건번호가 없을 때)
1. 경매레이더 `search_auctions` 를 사용자 조건으로 부른다(투자: sort='value' 또는 undervalued=true, 추천: sort='quality', 실거주: 용도·면적·exclude_share=true).
2. 응답 JSON 을 `runs/_search/<날짜>_<조건>.json` 에 저장하고 `python -m auction_pipeline screen <파일>` 로 1차 거르기.
3. '정밀분석' 후보 중 상위 3건 이하를 2단계로 넘긴다. 탈락 사유(예: 인수금액·대항력 판별 불가)는 표로 보여 준다. '최저가율이 낮다'는 이유만으로 후보에 올리지 않는다.

## 2. 수집
- 가능하면 `python -m auction_pipeline collect <사건번호> --court <법원> [--item N]` (MCP 직접 호출, 전사 오류 없음).
- 네트워크 제한으로 실패하면 세션의 경매레이더 도구로 `bundle.CASE_TOOLS` 12개를 같은 인자로 불러 응답 JSON 을 **수정 없이** `runs/<key>/raw/<tool>.json` 에 저장한다. key 는 `cli.case_key()` 규칙(법원_사건번호_물건번호).
- 법원경매 크롤러 결과가 있으면 `auction_pipeline.sources.court_crawler.find_row()` 로 `runs/<key>/crawler.json` 을 만든다(교차검증).

## 3. 결정론적 분석
`python -m auction_pipeline analyze runs/<key>` → `analysis.json`. **맨 앞은 `rights`(권리분석 엔진)**: 등기 날짜로 말소기준·인수/소멸·대항력을 독립 재계산해 경매레이더 표시와 대조하고, 점유자별 명도 난이도·기간과 인수부담 시나리오(기본·확약실패·꼬리)를 만든다. 서류위험·입찰상한(인수액·보유기간=프로필+명도기간, 시나리오별 손실없는 상한)·에이전트 검토가 모두 이 결과를 받는다. 이어서 적정가치·입지·서류위험·출처불일치·누락도구.

## 4. 에이전트 병렬 검토
한 메시지에서 네 subagent 를 동시에 부른다. 각자 `runs/<key>/opinions/<name>.json` 을 쓴다.
- `lawyer` → opinions/lawyer.json
- `broker` → opinions/broker.json
- `risk-manager` → opinions/risk_manager.json
- `tax-accountant` → opinions/tax.json
프롬프트에는 run 폴더 경로와 profile 경로만 준다(결론을 미리 주지 않는다). 리스크 관리자는 다른 의견을 참고할 수 있도록 마지막에 한 번 더 돌려도 된다.

## 4-1. 인용 검증 기록(코드가 요구함)
에이전트 의견에 인용이 있으면, 오케스트레이터가 직접 TaxDoctor `verify_citations`/`get_article` 또는 korean-law `verify_citations` 를 불러 결과를 `runs/<key>/raw/citation_checks.json` 에 `{"checks":[{"id","ok","tool","checked_at","response_excerpt"}]}` 로 남긴다. 기록에 없는 인용은 '검증됨'으로 인정되지 않는다.
사람 확인 사실은 각각 파일로: 권리 결론 `raw/rights_manual.json`, REVIEW 해소 `raw/human_checks.json`(code·basis·document·checked_by 필수), 배당요구 접수일 `raw/dividend_demand_manual.json`, 조정대상지역 `raw/regulated_manual.json`({"designated", "basis"}).

## 5. 판정
`python -m auction_pipeline decide runs/<key> --record` → `decision.json`, `report.md`, `runs/ledger.jsonl` 기록.
스키마 오류가 나면 해당 agent 에게 오류 메시지를 주고 다시 쓰게 한다.

## 6. 상한 검증
`decision.json.ceiling.verify` 에 있는 호출(get_investment_return bid_amount=상한)을 실제로 불러, 취득세·필요현금이 코드 계산과 크게 다르면(±5%) 세무사 agent 를 다시 돌린다.

## 7. 사용자에게 전달
- **원문 우선(사용자 요구 2026-12-07)**: 물건마다 매각물건명세서 특이사항·비고와 현황조사 원문(`decision.json` source_texts)을 글자 그대로 먼저 싣고, 그 아래 쉬운 말 해석과 에이전트별 쟁점을 붙인다. 원문 없이 요약만 전달하지 않는다.
- 첫 줄: 판정(입찰/조건부/패스)과 이유 한 줄.
- 입찰상한은 **세후** 기준(최소 세후 이익 profile.min_after_tax_profit, 기본 300만원)이고, 출구 비교표(단기매도 vs 전세·월세 후 13·25개월)에서 세후 최선을 고른 결과다. 어떤 출구가 골라졌는지와 '낙찰~잔금 확인 게이트'(decision.pre_balance_gate)를 함께 전한다.
- 경매레이더 예상 범위는 받은 그대로("예상이며 보장 아님"), 내 입찰상한은 "내 조건으로 역산한 최대치"로 구분해서 말한다. 범위 안의 한 금액을 골라 예상낙찰가라고 말하지 않는다.
- 출처는 '경매레이더'로 밝히고 detail_url 을 준다.
- 입찰 전 할 일 체크리스트와 report.md 경로.

## 7-1. 입찰표 검증(입찰표를 쓰기 직전, 반드시)
사용자가 입찰가·보증금을 정하면 `python -m auction_pipeline bidcheck runs/<key> --bid N --deposit N [--bid-date YYYY-MM-DD]` 를 돌린다.
오류가 하나라도 있으면 "이대로 내면 안 된다"고 먼저 말한다(자릿수 실수·실행상한 초과·보증금 부족·패스 물건). 오류가 없어도 출력의 `verify` 인자로 경매레이더 `check_bid_sheet` 를 불러 법원 자료와 한 번 더 대조하고, 입찰가를 한글 금액(`bid_korean`)으로 다시 읽어 준다.
배당요구 접수일을 문건접수내역에서 확인했으면 `raw/dividend_demand_manual.json`(`{"tenants":[{"name","dividend_demand_date"}]}`)에 적고 decide 를 다시 돌린다(DIVIDEND_DEMAND_UNVERIFIED 해소 또는 DIVIDEND_DEMAND_LATE 확정).

## 8. 사후(매각기일 다음 날)
결과를 `get_court_records` 로 확인해 `python -m auction_pipeline ledger outcome --case-no … --court … [--sold --price N] --source get_court_records` 로 기록하고, `ledger summary` 로 트랙레코드(예상범위 적중률·매각확률 Brier·상한 승률)를 갱신한다.
