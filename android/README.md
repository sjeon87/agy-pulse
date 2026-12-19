# agy-pulse Companion (Android)

안드로이드 알림과 기기 컨텍스트를 `agy-pulse` 데몬으로 실시간 전달하고, 추후 도구 사용·행동 지시로 확장할 수 있는 양방향 WebSocket 동반 앱입니다.

## 주요 기능

- **양방향 채팅 인터페이스 (기본 시작 탭)**
  - 텔레그램과 동일한 `agy-pulse` 메인 세션에 직접 대화 (마크다운/코드 블록 렌더링, 슬래시 명령 퀵 칩, 이미지·파일 첨부 최대 8 MB)
  - **`PreToolUse` 인라인 승인 카드(`✅ 승인` / `❌ 거절`)**: 텔레그램과 실시간 양방향 동기화되어 어느 쪽에서 눌러도 즉시 반영
  - 프로액티브 알림·브리핑 수신(설정에서 토글 가능), 오프라인 전송 큐 + 재연결 시 누락 메시지(`chat_sync`) 자동 복구
- **실시간 알림 수집 (`NotificationListenerService`)**
  - 일반 알림, `BigTextStyle`, 메신저 대화형(`MessagingStyle`: 카카오톡/슬랙/텔레그램/문자 등) 메시지 목록, 빠른 답장(`RemoteInput`) 가능 여부, 알림 액션 목록 파싱
  - 앱별 **차단 목록(Blocklist)** / **허용 목록(Allowlist)** 필터 + 진행 중(`Ongoing`) / 그룹 요약(`Summary`) 필터
  - 동일 채팅방 내 새 메시지와 중복 리포스트를 구분하는 콘텐츠 기반 중복 방지 키
- **Room 오프라인 큐 & 자동 재전송**
  - 오프라인·지하철·데몬 재시작 중 발생한 알림을 SQLite(Room)에 영구 보관하고, 재연결 후 서버 `event_ack`를 받을 때만 삭제
  - 지수 백오프 자동 재연결 + Android 14/15 `specialUse` 포그라운드 서비스 + 재부팅 자동 시작(`BootReceiver`)
- **기기 컨텍스트 모니터링 (`DeviceStateMonitor`)**
  - 배터리 잔량·충전 상태·네트워크 종류·화면/잠금·벨소리 모드를 LLM 토큰 소모 없이 조용히 스냅샷 갱신 (`context` 프레임)
  - 저배터리 임계치 이하 방전 시 1회 경보 이벤트 전송 (`device.battery`)
- **양방향 명령/행동 확장 골격 (`ActionRegistry`)**
  - 기본 내장 읽기 도구(`kind = "read"`): `device.status`, `notifications.list`
  - 기본 내장 쓰기 행동(`kind = "action"`): `notification.reply` (`RemoteInput` 인라인 답장), `notification.dismiss`, `notification.open`
  - **세분화된 이중 보안 게이트**: 전역 스위치 3종(**답장 · 알림 삭제 · 알림 열기**)을 각각 독립 제어하고, **앱 권한** 탭에서 앱별 개별 예외(**전역 따름 / 허용 / 차단**)를 지정할 수 있습니다. 허용된 행동도 `agy-pulse` 데몬의 텔레그램/앱 인라인 `PreToolUse` 승인을 통과해야 실행됩니다.

## 빌드 및 사이드로드 설치

필요 환경: JDK 17+ (21/23 지원), Android SDK (`compileSdk 35`, `ANDROID_HOME` 설정)

```bash
cd android

# 단위 테스트 실행
./gradlew testDebugUnitTest

# Debug APK 빌드
./gradlew assembleDebug
# 출력 경로: android/app/build/outputs/apk/debug/app-debug.apk

# USB / 무선 ADB로 설치
adb install -r app/build/outputs/apk/debug/app-debug.apk
```

### USB 로컬 테스트 (`adb reverse`)

Tailscale 없이 USB 연결만으로 로컬 데몬(`127.0.0.1:8766`)에 바로 붙어 테스트할 수 있습니다:

```bash
adb reverse tcp:8766 tcp:8766
```
그 후 앱 **설정** 탭에서 서버 URL을 `ws://127.0.0.1:8766/ws`로 입력하고 **헬스체크 테스트**를 누르세요.

### Tailscale 직결 설정 (권장)

1. 호스트(Mac/Linux) `~/.agy-pulse/config.toml`:
   ```toml
   [android]
   enabled = true
   host = "0.0.0.0" # 또는 호스트의 Tailscale IP (예: "100.65.97.57")
   port = 8766
   ```
2. `~/.agy-pulse/.env`에 `PULSE_ANDROID_TOKEN=<agy-pulse android token-gen 결과>` 추가 후 데몬 재시작.
3. 앱 **설정** 탭에 `ws://<호스트 Tailscale IP>:8766/ws` 및 동일 토큰 입력 → **저장 및 재연결**.
4. 앱 **대시보드** 탭에서 **알림 접근 권한**, **포그라운드 알림 표시**, **배터리 최적화 제외** 3가지를 모두 허용하고 브리지 스위치를 ON으로 켭니다.

## 새 원격 도구/행동 추가하기

프로토콜 변경 없이 `ActionHandler` 1개만 구현해 등록하면 됩니다:

1. `app/src/main/java/com/agypulse/companion/action/`에 `ActionHandler` 구현체 작성 (`capability = CapabilitySpec(name, kind, description, paramsSchema)`).
2. `ActionRegistry.defaultRegistry()` 리스트에 추가.
3. 앱 재연결 시 `hello.capabilities`로 자동 광고되며 `agy-pulse android capabilities`와 `agy-pulse android call <name> --params '{...}'`로 즉시 호출 가능합니다.
