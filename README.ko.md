# agy-pulse

[English](README.md) | **한국어**

<a href="https://www.buymeacoffee.com/lungo" target="_blank"><img src="https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png" alt="Buy Me A Coffee" height="41" width="174"></a>

**Thin Sensor/Router Daemon + Persistent `agy` CLI Pipe** 구조의 상시·프로액티브 개인 에이전트입니다.

도구·스킬·MCP·메모리는 전부 로그인된 **`agy` CLI**가 직접 소유하고, 앞단의 경량 데몬(`agy-pulse`)은 오직 **센서 감지 · 2단 트리아지 · 상주 파이프 관리 · 텔레그램 입출력 · `PreToolUse` 실시간 승인 게이트**만 담당합니다.

- **멀티 백엔드 CLI 지원 (`agy` / `claude` / `codex` / `openrouter`)**: Google Antigravity CLI(`agy`), Claude Code(`claude`), OpenAI Codex CLI(`codex`), OpenRouter(Codex 하네스 경유) 중 원하는 백엔드로 교체하거나, `main_backend`·`triage_backend`를 파이프별로 혼합 운영 가능
- **핵심 의존성 제로**: Python 3.11+ 표준 라이브러리만 사용
- **구독 계정 그대로 (또는 OpenRouter API 키)**: `agy` / `claude` / `codex`는 별도 API 키 없이 로그인된 구독 계정 그대로 사용, `openrouter` 백엔드는 `OPENROUTER_API_KEY` 사용
- **콜드스타트 제거 & 캐시 유지**: 상주 프로세스(`agy`/`claude` `stream-json`, `codex app-server` JSON-RPC) + 재시작 시 백엔드별 세션 ID 자동 복구
- **턴 중간 텔레그램 실시간 승인**: 백엔드별 `PreToolUse` 훅(`.agents/hooks.json`, Claude `--settings`, `.codex/hooks.json`) 및 Codex `app-server` 네이티브 승인 RPC를 데몬 정책 엔진에 연결해 텔레그램 인라인 버튼(`✅ 승인` / `❌ 거절`)으로 턴을 끊지 않고 도구 실행을 승인·거절

## 아키텍처

```text
[센서 레이어 (asyncio)]
  ├─ Telegram : 롱폴링 + 첨부 다운로드 + 원격 명령(/status /stop /approve …)
  ├─ Email    : IMAP IDLE 실시간 푸시 (읽기전용 SELECT, 폴링 자동 폴백)
  ├─ Calendar : CalDAV / ICS URL / 로컬 .ics (RFC 5545 + RRULE, 임박/변경 감지)
  ├─ Webhook  : 로컬 HTTP 서버 (/hooks/<route>, HMAC-SHA256 / Bearer 검증)
  ├─ Android  : 양방향 WebSocket 브리지 (/ws + /healthz, 알림·기기 컨텍스트·원격 행동 지시)
  └─ Schedule : SQLite Cron + 일회성 타이머 (agy가 직접 자기 예약 가능)
          │
          ▼  Event (dedupe · quiet-hours · trust tag)
[얇은 라우터 & 2단 파이프]
  ├─ Triage Pipe : agy (gemini-4-hydrogen-low, 도구 완전 차단)
  │    └─ drop | digest(브리핑 버퍼) | notify(1줄 알림) | escalate(메인 전달)
  └─ Main Pipe   : agy (gemini-4-hydrogen-medium / 지정 모델, 상주 세션)
       • 도구·스킬(himalaya, calendar, what-now, clip, MCP 등) 직접 사용
       • 메모리: ~/.agy-pulse/workspace/memory/{MEMORY.md,ACTIVE.md,daily/}
       • 자동 롤오버: 토큰/턴 임계치 도달 시 memory/ 정리 후 새 대화로 전환
          │
          ▼
[.agents/hooks.json] ──(Unix Socket 0600)──▶ 데몬 ──▶ Telegram 인라인 승인
  ├─ PreToolUse : 하이브리드 승인 게이트 (실패 시 fail-closed deny)
  └─ PostToolUse: 출력 내 시크릿 자동 마스킹
```

### 경량 트리아지 파이프의 역할

1. **노이즈 컷 & 컨텍스트 보호**: 외부 이메일·웹훅 중 뉴스레터/광고/단순 핑을 저비용 `gemini-4-hydrogen-low`로 걸러 메인 세션의 컨텍스트와 프롬프트 캐시를 보호합니다. (텔레그램 직접 메시지·예약 메인 프롬프트는 트리아지를 건너뛰고 즉시 메인 파이프로 전달)
2. **4단 라우팅**:
   - `drop`: 무시 (감사 로그만 기록)
   - `digest`: SQLite 다이제스트 버퍼에 저장 (정기 브리핑이나 `/digest` 시 묶어서 처리)
   - `notify`: 메인 파이프를 깨우지 않고 1줄 요약만 즉시 텔레그램 알림
   - `escalate`: 조사·도구 호출·답장 초안 등 깊은 처리가 필요할 때만 정제된 브리프와 함께 메인 파이프 호출
3. **간접 프롬프트 인젝션 1차 완충**: 도구 권한이 원천 차단된 파이프에서 외부 데이터를 먼저 구조화합니다. (`/triage off`로 언제든 비활성화 가능)

## 하이브리드 승인 정책 (`[policy] mode = "hybrid"`)

| 상황 | 동작 |
|---|---|
| `triage` 파이프의 모든 도구 호출 | 무조건 **차단 (`deny`)** |
| 민감 경로(`.env`, `config.toml`, `pulse.db`, `run/`, `~/.ssh`, `~/.aws` 등) | 무조건 **차단 (`deny`)** |
| 읽기 전용 내장 도구 (`read_file`, `grep_search`, `search_web` 등) | **자동 허용** |
| 허용된 읽기 전용 셸 명령 (`himalaya envelope list`, `agy-pulse android status/notifications`, `git status` 등, 메타문자 없음) | **자동 허용** |
| 킬 스위치(`/stop`) 활성 중 모든 쓰기/외부 도구 | **차단 (`deny`)** |
| 신뢰 턴(텔레그램/예약/캘린더)의 `workspace/memory/` 및 `allow_write_dirs` 편집, `agy-pulse schedule` | **자동 허용** |
| 비신뢰 턴(이메일/웹훅)의 모든 쓰기·셸·MCP·예약, 또는 일반 셸·외부 전송 | **텔레그램 인라인 버튼 승인** (타임아웃 시 자동 거절) |

## 빠른 시작

```bash
git clone https://github.com/sjeon87/agy-pulse.git
cd agy-pulse
uv sync
uv run agy-pulse init
```

1. `~/.agy-pulse/.env` (`chmod 600`)에 시크릿 입력:
   ```bash
   TELEGRAM_BOT_TOKEN=123456789:...
   # 필요 시 추가:
   # PULSE_EMAIL_PASSWORD=...
   # PULSE_CALDAV_PASSWORD=...
   # PULSE_WEBHOOK_SECRET=...
   # PULSE_ANDROID_TOKEN=...      # `uv run agy-pulse android token-gen` 으로 생성
   ```
2. `~/.agy-pulse/config.toml`에서 `[telegram]`의 `chat_id`와 `allowed_users` 설정 (필수 — `allowed_users`가 비어 있으면 보안을 위해 모든 수신 메시지를 무시합니다).
3. 연결 점검 및 실행:
   ```bash
   uv run agy-pulse doctor --live
   uv run agy-pulse telegram-test "연결 확인"
   uv run agy-pulse ask "안녕! 네가 쓸 수 있는 memory/ 구조를 확인해줘"
   uv run agy-pulse run
   ```

## 백엔드 전환 (`agy` / `claude` / `codex` / `openrouter`)

`~/.agy-pulse/config.toml`의 `[agy]` (또는 `[agent]`) 섹션에서 백엔드를 지정합니다.

```toml
[agy]
backend = "claude"            # agy | claude | codex | openrouter
# 파이프별 혼합 운영도 가능:
# main_backend = "codex"
# triage_backend = "claude"
```

- **Antigravity (`agy`)**: `agy --input-format stream-json` + `.agents/hooks.json` + `.agents/rules/pulse-memory.md` (`@[...]` 메모리 자동 로드)
- **Claude Code (`claude`)**: `claude -p --input-format stream-json --output-format stream-json --permission-prompts none` + `--settings` `PreToolUse` 훅 + `CLAUDE.md`(`@memory/MEMORY.md`·`@memory/ACTIVE.md` 자동 임포트). `claude auth login` 또는 `ANTHROPIC_API_KEY` 필요.
- **OpenAI Codex (`codex`)**: 상주 `codex app-server`(JSON-RPC 2.0) + 네이티브 `requestApproval`을 하이브리드 정책 엔진·텔레그램 인라인 승인에 직결 + `.codex/hooks.json` 이중 방어 + 새 스레드 시작 시 `developerInstructions`로 `MEMORY.md`·`ACTIVE.md` 자동 주입. `codex login` 또는 `OPENAI_API_KEY` 필요.
- **OpenRouter (`openrouter`)**: Codex `app-server` 하네스(도구·승인·스레드 재개)를 그대로 쓰고 `-c model_provider="openrouter"` 오버라이드로 `https://openrouter.ai/api/v1`(OpenAI Responses API)에 연결합니다. 키는 `~/.agy-pulse/.env`에 `OPENROUTER_API_KEY`로 저장하고 `main_model`에 OpenRouter 슬러그(기본 `deepseek/deepseek-v4.1-flash-1214`)를 지정하세요. `codex` CLI가 `PATH`에 있어야 합니다.

CLI 단발 테스트나 텔레그램 실시간 전환도 지원합니다.

```bash
uv run agy-pulse ask --backend claude "memory/ 상태를 확인해줘"
uv run agy-pulse ask --backend codex "memory/ 상태를 확인해줘"
uv run agy-pulse ask --backend openrouter "memory/ 상태를 확인해줘"
```

## 상시 운영 (macOS `launchd`)

```bash
uv run agy-pulse service install   # ~/Library/LaunchAgents/com.agy-pulse.daemon.plist 등록 및 시작
uv run agy-pulse service status    # 실행 상태 · PID 확인
uv run agy-pulse service logs -n 80
uv run agy-pulse service restart | stop | uninstall
```

## 예약 작업 & 웹훅 테스트

```bash
# 정기 브리핑 예약 (매일 오전 8시 30분, 누적 다이제스트 + 일정/메모리 브리핑)
uv run agy-pulse schedule add --cron "30 8 * * *" --target digest --name "아침 브리핑" "오늘 일정과 누적 알림을 정리해줘"

# 일회성 예약 (30분 뒤 메인 agy 깨우기)
uv run agy-pulse schedule add --in 30m --target main "방금 보낸 메일 답장 왔는지 himalaya로 확인해줘"

uv run agy-pulse schedule list

# 로컬 웹훅 테스트 (config.toml에서 [webhook] enabled = true 후)
uv run agy-pulse webhook-test github --body '{"action":"opened","title":"PR #12"}'
```

## 안드로이드 알림 센서 & 양방향 행동 브리지 (`android/`)

안드로이드 동반 앱(`android/`, Kotlin + Jetpack Compose + Room 오프라인 큐 + OkHttp WebSocket)을 통해 **실시간 알림·기기 상태 수집**과 **향후 도구 사용·행동 지시 확장**을 단일 WebSocket 연결로 처리합니다. 상세 프로토콜은 [docs/android-protocol.md](docs/android-protocol.md), 앱 빌드·설치는 [android/README.md](android/README.md)를 참고하세요.

1. 토큰 생성 및 설정:
   ```bash
   uv run agy-pulse android token-gen
   # ~/.agy-pulse/.env 에 PULSE_ANDROID_TOKEN=<생성된 토큰> 추가
   ```
   `~/.agy-pulse/config.toml`에서 `[android]` 활성화 (Tailscale 직결 시 `host = "0.0.0.0"` 또는 Tailscale IP 지정):
   ```toml
   [android]
   enabled = true
   host = "0.0.0.0"
   port = 8766
   vip_packages = ["com.kakao.talk"]
   ```
2. APK 빌드 및 설치:
   ```bash
   cd android && ./gradlew assembleDebug
   adb install -r app/build/outputs/apk/debug/app-debug.apk
   ```
3. CLI / 에이전트 도구 호출 (읽기 명령은 자동 허용, 쓰기·행동 명령은 텔레그램 `PreToolUse` 승인 + 기기 측 안전 스위치 이중 게이트):
   ```bash
   uv run agy-pulse android devices
   uv run agy-pulse android capabilities
   uv run agy-pulse android status
   uv run agy-pulse android notifications
   uv run agy-pulse android reply --key "<notification_key>" --text "확인했습니다!"
   uv run agy-pulse android action --key "<notification_key>" --title "읽음 표시"
   uv run agy-pulse android dismiss --key "<notification_key>"
   uv run agy-pulse android call <future.action> --params '{"arg":"val"}'
   ```

## 텔레그램 원격 제어 명령

- `/status`: 데몬 가동 시간, 메인/트리아지 파이프 상태, 캐시/토큰 사용량, 승인 대기·예약 수
- `/stop` / `/resume`: 킬 스위치 켜기/끄기 (진행 중 턴을 기다리지 않고 즉시 반영)
- `/approve [id]` / `/reject [id]`: 인라인 버튼 대신 텍스트로 승인/거절
- `/new`: 메인 `agy` 대화를 새 세션으로 즉시 초기화
- `/rotate`: `memory/`에 핵심 맥락 정리 후 새 세션으로 롤오버
- `/model [slug]`: 메인 파이프 모델 조회 또는 기존 대화를 유지한 채 즉시 전환 (예: `/model gemini-4-neon-medium`)
- `/backend [agy|claude|codex|openrouter]`: 메인 파이프 백엔드 조회 또는 실시간 전환 (백엔드별 대화 ID 독립 유지)
- `/triage [on|off]`: 경량 트리아지 파이프 실시간 토글
- `/schedule`: 활성 예약 목록 조회
- `/digest`: 버퍼에 쌓인 다이제스트 브리핑 즉시 생성
- `/android [status|notifs]`: 연결된 안드로이드 기기·실시간 상태·활성 알림 조회
- `/cancel`: 응답이 지연된 메인 턴 중단

## 개발 및 테스트

```bash
uv run pytest -v
```
