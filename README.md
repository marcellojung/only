# 모아 — 우리 가족의 자산

Windows 바탕화면의 **모아 자산.exe**를 더블클릭하면 앱 전체를 실행하고 브라우저를 엽니다.

- [실행기·자동화 사용법 및 구현 현황](docs/IMPLEMENTATION.md)
- [프로젝트 안내·개발 환경](docs/README.md)
- [Windows 호스팅 안내](docs/WINDOWS_HOSTING.md)
- [기능 비교·선택 문서](docs/PROJECT_COMPARISON.md)
- [통합 구조 검토](docs/ARCHITECTURE_REVIEW.md)
- [한투 자동매매(trader/) 안내](docs/TRADER.md)

상세 Markdown 문서는 `docs/`에 모았습니다.

## 한투 자동매매 (`trader/`)

kis-autotrader 저장소를 `trader/`로 합쳤습니다(커밋 이력 보존). `trader/.env`가 있으면 **모아 자산.exe**가
화면(3000)·자산 API(8000)와 함께 자동매매(127.0.0.1:8001)를 띄웁니다.

- 자동매매는 별도 프로세스입니다. 비정상 종료 시 최대 5회 자동 재시작하고, 그래도 안 되면 자동매매만 멈추고 모아는 계속 동작합니다.
- 8001은 로컬 전용입니다. Tailscale funnel에 절대 올리지 마세요.
- 끄려면 `trader/.env`를 치우거나 `ONLY_TRADER_ENABLED=false`를 설정합니다.
- `trader/.env`, `trader/autotrading.db`는 git에 올라가지 않습니다.

