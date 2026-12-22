# agy-pulse Android Bridge Protocol (v1)

`agy-pulse`와 안드로이드 동반 앱(`agy-pulse Companion`) 사이의 양방향 통신 프로토콜 명세입니다.

- **전송 계층**: 단일 영구 WebSocket 연결 (`GET /ws`, RFC 6455) + 동일 포트 HTTP 헬스체크 (`GET /healthz`)
- **인증**: HTTP Upgrade 요청 헤더 `Authorization: Bearer <token>` 또는 `X-Android-Token: <token>` (`PULSE_ANDROID_TOKEN`, 상수시간 비교)
- **네트워크**: Tailscale / 사설 LAN 직결(`ws://`) 및 리버스 프록시/Tailscale Serve(`wss://`) 모두 지원
- **인코딩**: UTF-8 JSON 텍스트 프레임, 모든 메시지에 `"v": 1`과 `"type"` 포함
- **확장성**: 디바이스가 연결 직후 `hello` 프레임으로 지원하는 센서(`sensors`)와 도구/행동(`capabilities`) 목록을 광고하고, 데몬은 동일한 WebSocket 연결로 `command` 프레임을 내려보내 `command_result`를 수신합니다.

---

## 1. HTTP 엔드포인트

| 경로 | 메서드 | 인증 | 설명 |
|---|---|---|---|
| `/healthz` | `GET` | 불필요 | 데몬 상태, 프로토콜 버전, 연결된 기기 수 반환 |
| `/ws` | `GET` (Upgrade: websocket) | 필수 (`require_auth = true`) | 안드로이드 기기 양방향 WebSocket 채널 |

---

## 2. 메시지 타입 요약

| 방향 | `type` | 용도 |
|---|---|---|
| Android → Daemon | `hello` | 기기 정보·센서·지원 행동(capability) 광고 |
| Daemon → Android | `hello_ack` | 세션 ID 및 하트비트 간격 응답 |
| Android → Daemon | `event` | 알림·배터리 경보 등 라우터로 전달할 센서 이벤트 (오프라인 큐 대상) |
| Daemon → Android | `event_ack` | 이벤트 수신 확인 (Android Room 큐에서 제거 트리거) |
| Android → Daemon | `context` | 배터리·화면·네트워크 등 수동 컨텍스트 스냅샷 갱신 (LLM 미호출) |
| Daemon → Android | `command` | 도구/행동 지시 (`device.status`, `notifications.list`, `notification.reply`, …) |
| Android → Daemon | `command_result` | `command` 실행 결과 또는 표준 에러 코드 응답 |
| Android → Daemon | `chat_send` | 사용자 채팅 메시지 / 슬래시 명령 / 첨부파일(base64) 전송 |
| Android → Daemon | `chat_cancel` | 현재 생각 중/도구 승인 대기 중인 메인 턴 즉시 중지 요청 |
| Daemon → Android | `chat_ack` | 채팅 메시지 수신 확인 및 서버 시퀀스 번호(`seq`) 반환 |
| Daemon → Android | `chat_message` | 에이전트 응답·슬래시 명령 출력·프로액티브 알림/브리핑 전달 (`silent: true` 시 앱 채팅 기록만 저장하고 푸시 알림 억제) |
| Android → Daemon | `chat_sync` | 재연결 시 누락된 채팅 메시지(`after_seq`), 대기 중 승인 카드, 진행 중인 `chat_typing` 상태 동기화 요청 |
| Android → Daemon | `chat_prefs` | 프로액티브 알림 수신 여부(`receive_proactive`) 실시간 변경 |
| Android → Daemon | `daemon_prefs_get` | 데몬의 현재 런타임 설정(Quiet Hours 등) 조회 요청 |
| Android → Daemon | `daemon_prefs_set` | 데몬의 방해 금지 시간(`quiet_hours`: `enabled`, `start`, `end`, `mode`) 실시간 변경 |
| Daemon → Android | `daemon_prefs` | 데몬의 현재 방해 금지 시간 설정 응답·브로드캐스트 (`ok`, `error` 포함) |
| Daemon → Android | `chat_typing` | 에이전트 생각 중/도구 승인 대기 인디케이터 |
| Daemon → Android | `approval_request` | `PreToolUse` 도구 실행 인라인 승인 요청 카드 (`request_reason`, `policy_reason`, `can_always_allow`, `allow_rule_label`, `allow_rule_scope` 포함) |
| Android → Daemon | `approval_decision` | 사용자의 승인/항상 허용(`always: true`)/거절 선택 전송 (텔레그램과 실시간 양방향 동기화) |
| Daemon → Android | `approval_resolved` | 승인/거절/타임아웃 확정 결과 브로드캐스트 |
| 양방향 | `ping` / `pong` | 애플리케이션 레벨 연결 유지 (RFC 6455 Ping/Pong 프레임 병행) |

---

## 3. 프레임 상세 스키마

### 3.1 `hello` (Android → Daemon)

```json
{
  "v": 1,
  "type": "hello",
  "device_id": "s25u-7f3a1c2b",
  "device_name": "Galaxy S25 Ultra",
  "model": "SM-S938N",
  "android_version": "15",
  "sdk_int": 35,
  "app_version": "0.1.0",
  "sensors": ["notification", "device_state", "chat", "accessibility"],
  "capabilities": [
    {
      "name": "device.status",
      "kind": "read",
      "description": "Read battery, charging, network, screen, ringer, and listener state",
      "params_schema": {}
    },
    {
      "name": "notifications.list",
      "kind": "read",
      "description": "List currently active notifications on the device",
      "params_schema": {
        "package_name": "string?",
        "include_ongoing": "boolean?"
      }
    },
    {
      "name": "notification.reply",
      "kind": "action",
      "description": "Reply inline to an active notification with RemoteInput",
      "params_schema": {
        "key": "string",
        "text": "string"
      }
    },
    {
      "name": "notification.action",
      "kind": "action",
      "description": "Invoke a quick action button on an active notification by action_title or action_index",
      "params_schema": {
        "key": "string",
        "action_title": "string?",
        "action_index": "int?",
        "text": "string?"
      }
    },
    {
      "name": "notification.dismiss",
      "kind": "action",
      "description": "Dismiss a clearable notification by key",
      "params_schema": {
        "key": "string"
      }
    },
    {
      "name": "notification.open",
      "kind": "action",
      "description": "Open a notification's contentIntent",
      "params_schema": {
        "key": "string"
      }
    },
    {
      "name": "screen.capture",
      "kind": "read",
      "description": "Capture the current Android screen via AccessibilityService (Android 11+)",
      "params_schema": {
        "format": "string? (jpeg|webp|png, default jpeg)",
        "quality": "int? (10..100, default 80)",
        "max_dimension": "int? (240..4096 or 0, default 1280)",
        "display_id": "int? (default 0)"
      }
    },
    {
      "name": "ui.tree",
      "kind": "read",
      "description": "Inspect the active window accessibility hierarchy (text, view_id, bounds, center; masks passwords)",
      "params_schema": {
        "interactive_only": "boolean?",
        "include_invisible": "boolean?",
        "max_depth": "int?",
        "max_nodes": "int?",
        "query": "string?",
        "all_windows": "boolean?"
      }
    },
    {
      "name": "ui.tap",
      "kind": "action",
      "description": "Tap, double-tap, or long-press at screen coordinates or matching UI element",
      "params_schema": {
        "x": "number?",
        "y": "number?",
        "normalized": "boolean?",
        "ref_width": "int?",
        "ref_height": "int?",
        "text": "string?",
        "content_desc": "string?",
        "view_id": "string?",
        "long_press": "boolean?",
        "duration_ms": "int?",
        "count": "int?"
      }
    },
    {
      "name": "ui.swipe",
      "kind": "action",
      "description": "Swipe, scroll, drag-and-drop (hold_start_ms), or trace multi-point touch path",
      "params_schema": {
        "start_x": "number?",
        "start_y": "number?",
        "end_x": "number?",
        "end_y": "number?",
        "points": "array<{x,y}>?",
        "direction": "string? (up|down|left|right)",
        "distance": "number?",
        "duration_ms": "int?",
        "hold_start_ms": "int?"
      }
    },
    {
      "name": "ui.input_text",
      "kind": "action",
      "description": "Set or append text into the focused or matching editable input field",
      "params_schema": {
        "text": "string",
        "clear": "boolean?",
        "append": "boolean?",
        "submit": "boolean?",
        "view_id": "string?",
        "x": "number?",
        "y": "number?"
      }
    },
    {
      "name": "device.key",
      "kind": "action",
      "description": "Perform a global Android navigation/system key action",
      "params_schema": {
        "key": "string (back|home|recents|notifications|quick_settings|power_dialog|lock_screen|dismiss_notification_shade)"
      }
    },
    {
      "name": "app.launch",
      "kind": "action",
      "description": "Launch an installed Android app by package_name or app_name",
      "params_schema": {
        "package_name": "string?",
        "app_name": "string?"
      }
    }
  ]
}
```

### 3.2 `hello_ack` (Daemon → Android)

```json
{
  "v": 1,
  "type": "hello_ack",
  "server": "agy-pulse",
  "server_version": "0.1.0",
  "protocol_version": 1,
  "session_id": "asess_a1b2c3d4",
  "heartbeat_interval_sec": 30,
  "daemon_prefs": {
    "quiet_hours": {
      "enabled": true,
      "start": "23:30",
      "end": "07:30",
      "mode": "digest",
      "timezone": "Asia/Seoul",
      "active_now": false
    }
  }
}
```

`quiet_hours.mode`:
- `"digest"`: 방해 금지 시간 중 비긴급 프로액티브 보고를 `digest_items` 버퍼에 보류
- `"silent"`: 방해 금지 시간 중 비긴급 프로액티브 보고를 채팅 기록에 즉시 남기되 `chat_message.silent = true`(안드로이드 푸시 알림 억제) 및 텔레그램 `disable_notification = true`로 전달

`daemon_prefs_set` (Android → Daemon) & `daemon_prefs` (Daemon → Android):

```json
{
  "v": 1,
  "type": "daemon_prefs_set",
  "quiet_hours": {
    "enabled": true,
    "start": "23:30",
    "end": "07:30",
    "mode": "silent"
  }
}
```

```json
{
  "v": 1,
  "type": "daemon_prefs",
  "quiet_hours": {
    "enabled": true,
    "start": "23:30",
    "end": "07:30",
    "mode": "silent",
    "timezone": "Asia/Seoul",
    "active_now": true
  },
  "ok": true,
  "error": ""
}
```

### 3.3 `event` (Android → Daemon) & `event_ack` (Daemon → Android)

```json
{
  "v": 1,
  "type": "event",
  "event_id": "evt_1797660000_ab12",
  "device_id": "s25u-7f3a1c2b",
  "timestamp_ms": 1797660000000,
  "kind": "notification.posted",
  "dedupe_key": "notif:com.kakao.talk:9d8a7b6c",
  "priority": "normal",
  "data": {
    "key": "0|com.kakao.talk|1234|null|10234",
    "package_name": "com.kakao.talk",
    "app_name": "카카오톡",
    "channel_id": "chat_msg",
    "category": "msg",
    "title": "홍길동",
    "text": "오늘 7시에 저녁 어때요?",
    "big_text": "",
    "sub_text": "개발팀 단톡방",
    "conversation_title": "개발팀 단톡방",
    "messages": [
      {
        "sender": "홍길동",
        "text": "오늘 7시에 저녁 어때요?",
        "timestamp_ms": 1797660000000
      }
    ],
    "post_time_ms": 1797660000000,
    "is_ongoing": false,
    "is_clearable": true,
    "is_group_summary": false,
    "can_reply": true,
    "reply_action_title": "답장",
    "actions": ["답장", "읽음 표시"],
    "action_items": [
      {
        "index": 0,
        "title": "답장",
        "has_remote_input": true,
        "requires_auth": false,
        "semantic_action": "reply"
      },
      {
        "index": 1,
        "title": "읽음 표시",
        "has_remote_input": false,
        "requires_auth": false,
        "semantic_action": "mark_as_read"
      }
    ]
  }
}
```

`event_ack`:

```json
{
  "v": 1,
  "type": "event_ack",
  "event_id": "evt_1797660000_ab12",
  "status": "accepted"
}
```

`status` 값: `accepted` | `filtered` | `duplicate` | `rejected`

### 3.4 `context` (Android → Daemon)

LLM 트리아지나 메인 파이프를 깨우지 않고 데몬의 최신 기기 스냅샷만 조용히 갱신합니다.

```json
{
  "v": 1,
  "type": "context",
  "device_id": "s25u-7f3a1c2b",
  "timestamp_ms": 1797660000000,
  "data": {
    "battery_pct": 84,
    "is_charging": false,
    "charge_source": "none",
    "network_type": "wifi",
    "screen_on": true,
    "device_locked": false,
    "ringer_mode": "vibrate",
    "notification_listener_connected": true,
    "accessibility_service_connected": true,
    "foreground_package": "com.kakao.talk",
    "actions_enabled": true,
    "active_notification_count": 6
  }
}
```

### 3.5 `command` (Daemon → Android) & `command_result` (Android → Daemon)

```json
{
  "v": 1,
  "type": "command",
  "command_id": "cmd_8f9a0b1c",
  "action": "notification.reply",
  "params": {
    "key": "0|com.kakao.talk|1234|null|10234",
    "text": "좋아요! 7시에 봬요."
  },
  "timeout_ms": 15000
}
```

```json
{
  "v": 1,
  "type": "command_result",
  "command_id": "cmd_8f9a0b1c",
  "ok": true,
  "data": {
    "key": "0|com.kakao.talk|1234|null|10234",
    "replied": true
  },
  "error": null,
  "error_code": null
}
```

표준 `error_code`:
- `UNKNOWN_ACTION`: 등록되지 않은 행동 이름
- `ACTION_DISABLED`: 앱 설정의 전역/앱별 보안 정책에서 해당 행동(`notification.*`, `screen.read`, `ui.control`)이 비활성화됨
- `PERMISSION_DENIED`: 알림 접근 권한 또는 접근성 서비스 미활성화
- `NOT_FOUND`: 대상 알림 키, UI 요소, 또는 실행 가능한 앱을 찾을 수 없음
- `INVALID_PARAMS`: 필수 파라미터 누락 또는 좌표/형식 오류
- `RATE_LIMITED`: Android `takeScreenshot` 호출 간격 제한(~1초) 초과
- `SECURE_WINDOW`: 현재 포그라운드 앱 창에 `FLAG_SECURE`가 설정되어 캡쳐 불가
- `UNSUPPORTED`: 현재 기기 Android SDK 버전에서 미지원 기능
- `EXECUTION_FAILED`: 실행 중 안드로이드 API 예외 또는 제스처 취소 발생

### 3.6 `chat_cancel` (Android → Daemon)

진행 중인 메인 파이프 턴("생각 중…", 브리핑 생성, 또는 도구 승인 대기)을 즉시 중지합니다. 데몬은 대기 중인 승인 요청을 거절 처리하고 현재 턴을 중단한 뒤 기존 `conversation_id`를 유지한 채 `chat_typing(active: false)` 및 `chat_message(kind: "chat.cancelled")`를 반환합니다. 진행 중인 턴이 없을 때는 유휴 파이프를 재시작하지 않고 `chat_typing(active: false)`만 반환합니다.

```json
{
  "v": 1,
  "type": "chat_cancel",
  "reason": "user_requested"
}
```

---

## 4. 보안 모델 (이중 방어)

1. **전송 인증**: `PULSE_ANDROID_TOKEN` Bearer 토큰 필수 (`require_auth = true` 기본값, 토큰 미설정 시 fail-closed).
2. **프롬프트 인젝션 격리**: 알림 이벤트는 기본적으로 `trust = "untrusted"`로 라우팅되어 트리아지 파이프(도구 완전 차단)를 먼저 거칩니다.
3. **데몬 측 `PreToolUse` 정책 게이트**:
   - 패시브 조회(`agy-pulse android devices|status|notifications|capabilities`): 항상 자동 허용
   - 화면 캡쳐·UI 트리 조회(`agy-pulse android call screen.capture`, `agy-pulse android call ui.tree`): 신뢰 턴(`hybrid`/`autonomous`, `allow_trusted_android_reads = true`)에서는 자동 허용(`--out`은 워크스페이스 내부 경로만 자동 허용), 비신뢰 알림·이메일·웹훅 턴에서는 **승인 필수**
   - 쓰기/조작 명령(`reply`, `action`, `dismiss`, `open`, `ui.tap`, `ui.swipe`, `ui.input_text`, `device.key`, `app.launch` 등): 하이브리드 정책에 따라 **텔레그램/앱 인라인 승인(`✅ 승인` / `❌ 거절`)** 필수, `/stop` 킬 스위치 활성 시 즉시 차단
   - 선택적 자동 허용: `[policy]`에서 `allow_android_actions = ["dismiss", "action"]`(신뢰 턴) 또는 `allow_untrusted_android_actions = ["dismiss"]`(비신뢰 알림 턴 포함)를 지정하면, 따옴표 안전 셸 파서로 알림 키의 `|` 문자를 안전하게 검증한 뒤 승인 카드 없이 실행할 수 있습니다. (폰 측 전역/앱별 보안 스위치가 2차 방어선으로 계속 작동합니다.)
4. **기기 측 안전 스위치 (전역 + 앱별 예외 + 분할화면 차단)**:
   - 알림 행동(`notification.reply`, `notification.action`, `notification.dismiss`, `notification.open`)과 접근성 기반 **화면 읽기(`screen.read`: `screen.capture`, `ui.tree`)**, **화면 조작(`ui.control`: `ui.tap`, `ui.swipe`, `ui.input_text`, `device.key`, `app.launch`)** 6종을 기본 OFF 상태로 독립 제어합니다.
   - 앱 권한 탭에서 금융/비밀번호 앱에 개별 **차단(`DENY`)**을 걸면, 해당 앱이 포그라운드 또는 분할화면에 떠 있는 동안 화면 캡쳐·UI 트리·제스처 실행이 기기 측에서 즉시 `ACTION_DISABLED`로 차단됩니다.
   - `ui.tree`는 `isPassword = true` 입력 필드의 텍스트를 자동으로 `••••`로 마스킹합니다.

---

## 5. 향후 행동/도구 확장 가이드

새 안드로이드 도구(예: `app.launch`, `clipboard.read`, `clipboard.write`, `intent.send`, `media.control`, `accessibility.tap`, `audio.volume`, `location.get`)를 추가할 때 프로토콜을 바꿀 필요는 없습니다.

1. Android 측 `ActionRegistry`에 `ActionHandler` 구현체 1개를 등록하고 `ActionCapability(name, kind, description, paramsSchema)`를 선언합니다.
2. 기기가 연결될 때 `hello.capabilities`에 자동 포함되어 데몬에 광고됩니다.
3. 데몬/에이전트는 `agy-pulse android capabilities`로 사용 가능한 행동 목록을 발견하고 `agy-pulse android call <action> --params '{...}'`로 호출합니다.
