# 경매 멀티 에이전트 파이프라인 설계

## 원칙
1. **판단은 LLM, 숫자와 거부(gate)는 코드.** 입찰상한·위험 등급·최종 판정은 `auction_pipeline` 의 결정론적 코드가 낸다. 같은 입력이면 같은 결론 → 트랙레코드로 채점 가능.
2. **한 개의 데이터 계약(CaseBundle).** 경매레이더 MCP 응답, 법원경매 크롤러, 에이전트 의견이 모두 `runs/<법원_사건번호_물건>/` 한 폴더에 모인다. 분석 모듈·에이전트·대시보드는 이 폴더만 읽는다.
3. **원본 불변 + 근거 추적.** raw/*.json 은 수정하지 않는다. 모든 결론은 `tool.path=value` 근거를 들고 다닌다.
4. **모르는 것은 위험이다.** '기재 없음'·'자료 없음'은 문제없음이 아니다. 규칙으로 설명되지 않는 경매레이더 위험 표시는 `UNEXPLAINED_FLAG` 로 사람에게 올린다.
0. **권리분석이 중심축.** 모든 단계와 에이전트는 권리분석(누가 무엇을 인수하고, 소유권이 온전히 넘어오고, 누가 언제 나가는가)을 위해 움직인다. `analysis/rights.py` 가 먼저 돌고, 서류위험·입찰상한·에이전트가 그 결과를 받는다.
5. **예상낙찰가를 만들지 않는다.** 경매레이더 `estimate_bid` 범위를 받은 그대로 쓰고, 우리는 '내 조건으로 역산한 최대 입찰가(상한)'만 계산해 나란히 비교한다.

## 흐름
```
search_auctions ──► screen (flag KILL 거르기) ──► 후보
                                                   │
collect (경매레이더 12개 도구 + 크롤러 교차검증) ◄──┘
   │  runs/<key>/raw/*.json, crawler.json
   ▼
analyze (결정론적)
   ├─ rights ★       권리분석(중심): 말소기준 독립 재계산 → 권리별 인수/소멸·임차인 대항력을 경매레이더 표시와 대조(불일치=REVIEW)
   │                 → 점유자 분류·명도 난이도·기간(rules/eviction.yaml) → 인수부담 시나리오(기본·확약실패·꼬리)
   │                 → funding 에 인수액·보유기간(프로필+명도) 공급, 시나리오별 '손실 없는 상한' 산출
   ├─ valuation      적정가치: 최근 실거래·추정시세·과거 실거래·감정가를 시점감쇠 가중 분위수로. 앵커 괴리·이중계산·초소형 유동성 플래그
   ├─ location       입지: 전략별 가중치, 거리/개수 곡선, 기피시설·전력시설 감점, 규제 레짐
   ├─ document_risk  서류 위험: 실패 케이스 라이브러리(30 규칙, KILL/REVIEW/WARN/INFO) × 등기·임차인·명세서·안전점검·대장·규제·데이터 품질
   └─ funding        입찰상한: 비용구조(경매레이더 취득세 실효세율·명도비·미납관리비 + 인수금액 + 이자 + 양도세) × 요구수익률(목표 + 위험 프리미엄) × 가용현금 → 이분탐색
   ▼  analysis.json
agents (병렬, .claude/agents)
   ├─ lawyer          권리표 확정(인수/소멸·확약 효력·소유권 이전 완결성). korean-law 로 조문·판례 원문 확인, REVIEW 해소 제안(검증된 인용만 인정)
   ├─ broker          점유자별 명도 실행계획. k-skill 실거래·전월세로 가치 보강(출처 있는 extra_anchors), 명도·입찰 당일 실무
   ├─ risk-manager    권리 시나리오 확률·채택할 상한 시나리오, 시나리오·스트레스·한도, 근거 있는 추가 프리미엄(≤10%p)
   └─ tax-accountant  인수 보증금의 취득가액·필요경비 처리, TaxDoctor·korean-law·finance-ai-skills 로 취득세·양도세·명의 비교·월별 현금흐름. 검증된 세율만 상한에 반영
   ▼  opinions/*.json (스키마 검증)
decide (결정론적) ──► decision.json · report.md ──► ledger.jsonl (매각기일 전 기록, 해시)
                                                     ▼
                                       outcome 기록 → 적중률·Brier·상한 승률
```

## 판정 규칙 (decision.py)
1. 활성 KILL → 패스 (에이전트가 해소 불가, 프로필 명시 허용만 가능)
2. 에이전트 STOP → 패스
3. 상한 계산 불가(현금·수익률) → 패스
4. 입지 점수 < 하한 → 패스
5. 해소 안 된 REVIEW → 조건부
6. 단기매도인데 양도세 미반영, 또는 에이전트 의견 누락 → 조건부
7. 그 외 → 입찰(상한 이하)

## 통합 자산 지도
| 자산 | 어디에 쓰나 | 연결 방식 |
|---|---|---|
| 경매레이더 MCP | 수집 전부, estimate_bid 범위, 수익계산 교차검증 | `.mcp.json` auction-radar, `sources/mcp_client.py` |
| korean-law MCP / 플러그인 | 변호사·세무사 인용 검증 | `.mcp.json` korean-law (`LAW_OC` 선택), 플러그인 `korean-law@korean-law-marketplace` |
| TaxDoctor MCP | 세무사 겸 회계사 agent | `.mcp.json` taxdoctor 또는 claude.ai 커넥터 |
| finance-ai-skills | 양도소득세 엔진(경매 양도 포함), 세법자문-회신, 현금흐름표·자금일보 | 플러그인 마켓 `GwakJunwoo/finance-ai-skills` → `tax`, `accounting` |
| k-skill | 실거래·전월세·공시가·건축물대장·법원 매각공고·지도/교통 | `npx --yes skills add NomaDamas/k-skill --all -g` |
| courtAuction 크롤러 | 법원 원자료 교차검증(SOURCE_MISMATCH) | `sources/court_crawler.py` → crawler.json |
| cityuncle 대시보드(포크 예정) | runs/*/decision.json · ledger.jsonl 시각화 | M5 |

## 마일스톤과 검증
| 단계 | 내용 | 검증 |
|---|---|---|
| **M1 (이번 PR)** | CaseBundle, 분석 4모듈, 판정부, 원장, 수집기, 에이전트 5종 정의, 오케스트레이터 스킬 | 실물건(서울중앙 2026타경100172) 응답 12종 fixture + 전세사기형 빌라 3건으로 단위테스트 32개 |
| M2 | 실물건 3건 end-to-end(에이전트 포함), 인용 전수 검증 | 변호사·세무사 인용을 korean-law/TaxDoctor verify 로 100% 대조, 사람 검토와 판정 일치율 |
| M3 | 탐색 퍼널 고도화 + 크롤러 부활(사이트 개편 대응) | 경매레이더 vs 법원 원자료 감정가·최저가·기일 불일치율 측정 |
| M4 | 페이퍼워크 자동화: 입찰표 초안 + check_bid_sheet, 명도 내용증명·인도명령 신청서 초안, 대출 서류 목록 | 알려진 실수(0 하나 더, 보증금 부족, 물건번호 누락) 주입 시 전부 잡히는지 |
| M5 | 트랙레코드 운영 + 대시보드 | 매주 원장 채점: 예상범위 적중률, 매각확률 Brier, 상한 승률, 패스 판정의 사후 결과 |

## 아직 사람이 해야 하는 것
- `profile.yaml` 실제 값(가용현금·보유주택수·전략·목표수익률)
- 현장 확인(점유자·관리비·하자), 등기부 재발급, 전입세대 열람
- 최종 입찰 결정과 입찰표 작성

## 판정 원칙 보강(전체 리뷰 2026-12-07)

1. **더 나쁜 쪽 원칙**: 경매레이더와 등기 재계산이 다르면 낙찰자에게 불리한 쪽(늦은 말소기준, '있음' 대항력, 재계산 인수후보=KILL)으로 판정한다. 사람이 원문으로 확인한 사실(`raw/rights_manual.json`·`raw/human_checks.json`·`raw/dividend_demand_manual.json`·`raw/regulated_manual.json`)만 이를 되돌린다.
2. **검증은 기록으로**: 인용의 `verified` 자기신고는 무시하고 `raw/citation_checks.json`(실제 검증 도구 호출 결과)에 있는 것만 인정한다. 권리·인수액 계열 REVIEW 는 사람만 해소한다.
3. **세후 상한**: 공식 입찰상한은 `rules/tax_rules.yaml`(TaxDoctor 원문 확인) 세율로 계산한 세후 이익이 `min_after_tax_profit` 이상인 최대 입찰가다. 출구는 단기매도·전세/월세 후 13·25개월 중 세후 최선(`analysis/exit_plan.py`).
4. **잔금 전 손실 상한**: 낙찰~잔금 사이 최대 손실은 입찰보증금이다. `decision.pre_balance_gate` 의 확인을 잔금 전에 끝낸다.
