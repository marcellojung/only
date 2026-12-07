# 한투 국내주식 30분봉 자동매매

> 이 문서는 원래 kis-autotrader 저장소의 README입니다. 이제 코드는 `trader/`에 있고, 모아 실행기가 함께 띄웁니다. 단독 실행(`python trader/app.py`, `trader/build_windows.bat`)도 그대로 가능합니다.

한국투자증권 Open API 실전투자 계좌용 최소 구성 프로그램입니다. FastAPI + SQLite로 실행되며, `H0STCNT0` 웹소켓 체결가를 30분 OHLCV로 집계하고 일봉·일목균형표를 함께 판정합니다.

> 실제 돈이 주문되는 프로그램입니다. 먼저 `AUTO_TRADE_ENABLED=false` 상태로 시세 수신과 신호를 충분히 검증하세요. 이 코드는 투자 수익을 보장하지 않습니다.

## 파일 구성

- `app.py`: API 인증, 웹소켓, 30분봉, 전략, 주문, FastAPI 화면을 한 파일에 구성
- `ui/market.js`: 왼쪽 관심종목 시세, 매매 상태, 전략 스위치, 주문 내역
- `ui/chart.js`: 중앙 30분봉/일봉 캔들·거래량·20/120이평 차트
- `ui/conditions.js`: 사용자 조건 생성·수정·삭제와 SQLite 저장
- `ui/api.js`: 화면과 FastAPI 통신
- `ui/styles.css`, `ui/index.html`: 데스크톱 트레이딩 화면 레이아웃
- `config.env.example`: 설정 예제
- `requirements.txt`: 실행 의존성
- `build_windows.bat`: Windows 단일 EXE 빌드
- `test_app.py`: 네트워크를 사용하지 않는 핵심 테스트

실행 후 생성되는 `autotrading.db`에 봉, 관심종목·한글명, 전략 ON/OFF, 조건식과 주문 이력이 계속 저장됩니다. 재실행해도 DB를 새로 만들거나 초기화하지 않으며 `.env`의 상대 경로 `DB_PATH=autotrading.db`는 항상 `app.py` 또는 EXE가 있는 폴더를 기준으로 사용합니다. 시작 로그의 `SQLite DB 영구 저장 경로`에서 실제 파일을 확인할 수 있습니다. 당일 분봉도 REST 조회가 모두 성공한 뒤 한 번에 교체하므로 초기 조회 오류가 나도 기존 봉은 유지됩니다.

차트는 30분봉과 일봉을 각각 최근 200봉부터 표시합니다. `확대 +`/`축소 −` 버튼 또는 차트 위 마우스 휠로 30~200봉 범위를 확대·축소할 수 있습니다. `추세선`을 누르고 차트의 시작점과 끝점을 차례로 클릭하면 선이 그려지며, 종목·주기별로 브라우저에 보존됩니다. `선 삭제`로 해당 차트의 추세선을 모두 지울 수 있습니다.

재시작할 때 DB에 일봉 200개, 과거 30분봉 200개가 이미 있으면 해당 과거 REST 조회를 생략합니다. 오늘 날짜의 30분봉이 하나라도 저장되어 있으면 당일 분봉도 다시 받지 않고, 재시작 이후 데이터는 WebSocket 체결로 이어서 갱신합니다. 200개가 부족한 종목만 누락된 과거 거래일을 보완합니다.

왼쪽 관심종목의 **+ 종목 추가** 버튼에 국내주식 6자리 코드를 입력하면 유효 종목과 한글명을 확인한 뒤 SQLite에 저장합니다. 왼쪽 시세 목록과 중앙 차트 제목에는 한글명과 종목코드가 함께 표시됩니다. 기존 관심종목의 한글명이 비어 있으면 다음 실행 시 한투 API에서 자동으로 보완합니다. 과거 차트를 자동 적재하고 WebSocket을 새 관심종목까지 재구독하므로 프로그램을 다시 시작할 필요가 없습니다.

**차트 불러오기** 버튼에는 보고 싶은 6자리 종목코드를 입력합니다. 이미 관심종목이면 즉시 중앙 차트로 전환하고, 없는 종목이면 종목 확인 후 관심종목에 저장한 다음 차트를 엽니다.

한투 REST 조회는 기본 0.20초 간격으로 직렬화합니다. `EGW00201`(초당 거래건수 초과)이 오면 1초, 2초, 4초 간격으로 자동 재시도합니다. 종목이 많아 초기 적재가 느리더라도 제한을 낮추지 않는 편이 안전하며, 필요하면 `.env`의 `KIS_REST_INTERVAL` 값을 더 크게 설정할 수 있습니다.

## 매수 전략

SQLite의 `strategies` 테이블에 ON/OFF가 저장됩니다. 웹 화면에서 `CONTROL_KEY`를 입력해 바꿀 수 있으며 재시작해도 유지됩니다.

1. **30분봉 쌍바닥·이평 출발(기본 ON)**: 최근 24봉에서 3~18봉 간격의 두 스윙 저점 차이가 설정 허용폭 이내이고 중간 반등이 2% 이상인 쌍바닥을 찾습니다. 쌍바닥 뒤 종가가 20이평을 상향 돌파하거나, 한 봉에서 20·120이평을 동시에 상향 돌파하면 매수 후보입니다.
2. **일봉 120이평 지지(기본 ON)**: 상승하는 120일선 위에서 최근 60일 고점 대비 설정 비율 이상 조정받고, 앞선 10일에는 120일선에 닿지 않다가 당일 저가/종가가 처음 120일선을 지지하면 매수 후보입니다. 일반 종목 목표가는 양운 하단, 20일선 위에서 20일선이 상승하는 강한 종목은 양운 상단입니다.
3. **일봉 일목구름 진입(기본 ON)**: 전일 종가가 구름 하단 아래이고 현재 일봉 종가가 구름 내부로 진입하면 매수 후보입니다. 목표가는 구름 상단입니다.
4. **추세·거래량 돌파(기본 OFF)**: 종가가 이전 20일 고가를 돌파하고 거래량이 20일 평균의 1.5배 이상이며 `20일선 > 120일선`, 120일선 상승, RSI(14)가 50~75일 때 매수 후보입니다. 흔히 쓰는 돌파·거래량·추세 필터를 함께 적용한 보조 전략입니다.

왼쪽의 **조건 만들기** 화면에서는 30분봉/일봉의 가격, 거래량, 20·120이평, 거래량 평균, RSI, 일목구름 지표를 조합할 수 있습니다. 최대 10개 조건을 AND로 묶으며 `conditions` 테이블에 저장됩니다. 활성화된 사용자 조건도 기본 전략과 함께 자동 판정됩니다.

여러 전략이 동시에 충족되면 위 순서로 한 전략만 주문하고 일치한 모든 전략은 상태의 `all_matches`에 표시합니다. 어떤 전략도 손실을 방지하거나 수익을 보장하지 않습니다.

## 매도와 안전장치

- 일목 목표가가 있는 매수는 목표가 도달 시 전량 매도합니다.
- 그 외에는 완성된 30분봉 종가가 20이평을 하향 이탈하면 전량 매도합니다.
- 1회 매수금액은 `MAX_ORDER_KRW` 이하이며 일일 주문은 `MAX_DAILY_ORDERS`회로 제한합니다.
- 같은 종목·봉·방향의 중복 주문을 SQLite UNIQUE 제약으로 차단합니다.
- 시장가가 아니라 현재 완성봉 종가의 지정가(`ORD_DVSN=00`)로 주문합니다. 미체결 주문의 자동 정정/취소는 이 최소 버전에 포함하지 않았습니다.
- `AUTO_TRADE_ENABLED=true`와 `REAL_TRADE_CONFIRM=I_UNDERSTAND_REAL_MONEY`가 동시에 있어야 주문을 전송합니다.
- 웹 화면의 **긴급 정지**는 신규 주문만 중지합니다. 이미 접수된 주문은 한투 앱/HTS에서 직접 확인·취소해야 합니다.

## 준비

1. 한국투자증권 KIS Developers에서 Open API 서비스를 신청하고 **실전투자** 앱키·앱시크릿을 발급합니다.
2. Python 3.11 이상을 설치합니다.
3. `config.env.example`을 `.env`로 복사하고 값을 입력합니다.

```powershell
cd C:\path\to\autotrading
copy config.env.example .env
py -3.11 -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python app.py
```

브라우저가 `http://127.0.0.1:8000`으로 열립니다. API 문서는 `http://127.0.0.1:8000/docs`에서 확인할 수 있습니다.

처음에는 아래처럼 주문을 잠가 둡니다.

```env
AUTO_TRADE_ENABLED=false
REAL_TRADE_CONFIRM=
```

시세·봉·신호를 검증한 뒤 실전 주문을 정말 사용할 때만 다음 두 값을 바꾸고 프로그램을 다시 시작합니다.

```env
AUTO_TRADE_ENABLED=true
REAL_TRADE_CONFIRM=I_UNDERSTAND_REAL_MONEY
```

## API

- `GET /api/status`: 웹소켓, 주문 활성화, 오류, 최근 체결 상태
- `GET /api/candles/005930`: 저장된 30분봉
- `GET /api/daily/005930`: 저장된 일봉
- `GET /api/orders`: 주문 시도 및 결과
- `GET /api/conditions`: 사용자 조건 목록
- `POST /api/control`: `X-Control-Key` 헤더와 `{"paused":true}`로 긴급 정지/재개
- `POST /api/strategies/{code}`: 같은 헤더와 `{"enabled":true}`로 전략 ON/OFF
- `POST/PUT/DELETE /api/conditions`: 사용자 조건 저장·수정·삭제

## 테스트

```powershell
python -m unittest -v test_app.py
```

테스트는 KIS 서버에 접속하거나 주문하지 않습니다.

## Windows EXE 만들기

Windows에서 `build_windows.bat`을 실행합니다. 완료되면 `dist\KISAutoTrader.exe`가 생성됩니다. EXE와 같은 폴더에 `.env`를 두고 실행하세요. 방화벽 창이 나오면 사설 네트워크만 허용해도 되며, 서버는 `127.0.0.1`에만 바인딩됩니다.

macOS에서 만든 실행파일을 Windows EXE로 교차 빌드할 수는 없으므로 Windows PC 또는 Windows CI에서 빌드해야 합니다.

## 운영 전 확인

1. `.env`와 `autotrading.db`는 Git에 올리지 않습니다.
2. 한투 앱/HTS에서 계좌번호, 보유 수량, 주문 가능 금액을 확인합니다.
3. 장중 `/api/status`의 `websocket_connected=true`와 최근 체결을 확인합니다.
4. 최소 며칠은 주문 잠금 상태로 30분봉·일봉과 각 전략 신호를 HTS 차트와 대조합니다.
5. 프로그램 재시작 후에도 SQLite 주문 이력과 긴급 정지 상태가 유지되는지 확인합니다.
6. PC 절전, 네트워크 끊김, Windows 자동 업데이트를 비활성화하거나 운영 시간과 충돌하지 않게 설정합니다.

## 공식 참고자료

- [한국투자증권 Open API 공식 저장소](https://github.com/koreainvestment/open-trading-api)
- [국내주식 종목정보 파일](https://github.com/koreainvestment/open-trading-api/tree/main/stocks_info)
- [KIS Developers API 문서](https://apiportal.koreainvestment.com/apiservice-apiservice)

사용 API: 접근토큰발급, 실시간(웹소켓) 접속키 발급, 국내주식기간별시세 `FHKST03010100`, 주식당일분봉조회 `FHKST03010200`, 주식일별분봉조회 `FHKST03010230`, 주식잔고조회 `TTTC8434R`, 주식주문(현금) 매수 `TTTC0012U`/매도 `TTTC0011U`, 국내주식 실시간체결가(KRX) `H0STCNT0`.
