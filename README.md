# 부동산 관련 데이터 크롤링 프로젝트

## 📌 프로젝트 개요
> 개인적으로 부동산 시장 동향을 데이터 기반으로 파악하고, 투자 판단의 근거를 만들기 위해 여러 부동산 관련 사이트의 데이터를 크롤링하여 정제·구조화하는 프로젝트입니다. 크롤링된 데이터는 추후 시각화, 통계 분석, 머신러닝 기반 예측 모델 개발 등에 활용할 수 있도록 데이터 구조를 설계하고 있습니다.
<br/>

## 🔍 크롤링 대상 사이트 및 주요 수집 정보

<br/>

| 사이트 | 수집 정보 | 링크 |
|------|---------|-------------|
| 대법원 경매정보 | 부동산 경매 관련 정보 - 경매 일정, 감정가, 입찰 결과 등 | [Link](https://www.courtauction.go.kr/pgj/index.on) |
| Jumpoline | 점포 매매 관련 정보 - 지역, 면적, 권리금, 월수익 등 | [Link](https://www.jumpoline.com/) |
| 아싸점포거래소 | 점포 매매 관련 정보 - 보증금, 월세, 권리금, 월매출, 월수익 등 | [Link](https://xn--v69ap5so3hsnb81e1wfh6z.com/) |

<br/>

(※ 수집 대상은 계속해서 추가 예정)

<br/>

## 🛠️ 기술 스택
- Python
- Selenium
- Pandas
<br/>

## 📁 폴더 구조
```
property-crawling/
├── assajumpo/
│ └── assajumpo_list.py
├── courtAuction/
│ ├── auction/
│ │ └── __init__.py
│ │ └── auction_info.py
│ │ └── auction_list.py
│ │ └── crawling_utils.py
│ └── main.py
│ └── requirements.txt
├── jumpoline/
│ └── jumpoline_home.py
│ └── jumpoline_type.py
└── README.md
```

<br/>

## ⚙️ 실행 방법
```bash
git clone https://github.com/tori1624/property-crawling.git
cd property-crawling

# 예: 대법원 경매 리스트 크롤링 실행
cd courtAuction
python main.py list
python main.py info
```

<br/>

## ⚠️ 주의사항
- 일부 사이트는 동적 페이지로 구성되어 있어 Selenium 사용이 필요합니다.
- 사이트 구조 변경 시 크롤링 코드 수정이 필요할 수 있습니다.

<br/>

## 🧠 경매 멀티 에이전트 파이프라인 (`auction_pipeline/`)
경매 물건 탐색 → 적정가치·입지·서류위험 분석 → 변호사·공인중개사·리스크 관리자·세무사 겸 회계사 agent 검토 → 판정(입찰/조건부/패스)과 **내 조건으로 역산한 입찰상한** → 트랙레코드 원장까지 한 파이프라인으로 돈다. 설계는 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

```bash
pip install -r requirements.txt
cp profile.example.yaml profile.yaml        # 가용현금·보유주택수·전략 등 채우기
python -m auction_pipeline collect 2026타경100172 --court 서울중앙지방법원
python -m auction_pipeline analyze runs/서울중앙지방법원_2026타경100172_1
python -m auction_pipeline decide  runs/서울중앙지방법원_2026타경100172_1 --record
python -m pytest -q tests
```

Claude Code 에서는 `auction-analyze` 스킬이 위 단계와 agent 병렬 호출을 대신한다. 연결할 것:
- MCP: `.mcp.json`(경매레이더·korean-law·TaxDoctor). korean-law 는 `LAW_OC` 환경변수(선택).
- 플러그인: `claude plugin marketplace add chrisryugj/korean-law-mcp && claude plugin install korean-law@korean-law-marketplace`, `claude plugin marketplace add GwakJunwoo/finance-ai-skills && claude plugin install tax@finance-ai-skills accounting@finance-ai-skills`
- k-skill: `npx --yes skills add NomaDamas/k-skill --all -g`

> 경매레이더 예상 범위는 예상이며 낙찰가를 보장하지 않는다. 입찰상한은 예상낙찰가가 아니라 본인 조건의 최대치다. 투자 권유·법률/세무 자문이 아니다.
