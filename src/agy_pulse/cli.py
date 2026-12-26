"""CLI entrypoint for agy-pulse."""

from __future__ import annotations

import argparse
import asyncio
import base64
from datetime import datetime
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import secrets
import sys
from urllib import request as urlrequest
from zoneinfo import ZoneInfo

from agy_pulse import __version__
from agy_pulse.config import EXAMPLE_CONFIG_TOML, EXAMPLE_ENV, SUPPORTED_BACKENDS, PulseConfig, default_home_dir, load_config
from agy_pulse.daemon import PulseDaemon
from agy_pulse.doctor import run_doctor
from agy_pulse.env import load_dotenv_files
from agy_pulse.hook_server import HookServer
from agy_pulse.pipe_factory import create_pipe_worker
from agy_pulse.policy import PolicyEngine
from agy_pulse.sensors.android import AndroidCommandError, call_android_ipc
from agy_pulse.sensors.cron import next_cron_time, parse_oneshot_time
from agy_pulse.service import (
    install_service,
    restart_service,
    service_status,
    start_service,
    stop_service,
    uninstall_service,
)
from agy_pulse.store import PulseStore
from agy_pulse.telegram import TelegramClient
from agy_pulse.types import ActiveTurnContext, TrustLevel
from agy_pulse.workspace import ensure_workspaces


def _setup_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)-7s [%(name)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def _load_runtime_cfg(args: argparse.Namespace) -> PulseConfig:
    home = Path(args.home).expanduser().resolve() if getattr(args, "home", None) else default_home_dir()
    cfg_path = Path(args.config).expanduser().resolve() if getattr(args, "config", None) else (home / "config.toml")
    load_dotenv_files(Path.cwd() / ".env", cfg_path.parent / ".env", home / ".env")
    return load_config(config_path=cfg_path, home_dir=home)


def _cmd_init(cfg: PulseConfig) -> int:
    cfg.home_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(cfg.home_dir, 0o700)

    cfg_file = cfg.home_dir / "config.toml"
    if not cfg_file.exists():
        cfg_file.write_text(EXAMPLE_CONFIG_TOML, encoding="utf-8")
        os.chmod(cfg_file, 0o600)
        print(f"Created {cfg_file}")
    else:
        print(f"Exists  {cfg_file}")

    env_file = cfg.home_dir / ".env"
    if not env_file.exists():
        env_file.write_text(EXAMPLE_ENV, encoding="utf-8")
        os.chmod(env_file, 0o600)
        print(f"Created {env_file} (0600)")
    else:
        print(f"Exists  {env_file}")

    main_ws, triage_ws, settings_path = ensure_workspaces(cfg)
    print(f"Main workspace   : {main_ws}")
    print(f"Triage workspace : {triage_ws}")
    print(f"Runtime settings : {settings_path}")
    print("\n다음 단계:")
    print(f"  1) {env_file}에 TELEGRAM_BOT_TOKEN 입력")
    print(f"  2) {cfg_file}에 [telegram] chat_id / allowed_users 설정")
    print("  3) `agy-pulse doctor --live`로 점검 후 `agy-pulse run` 또는 `agy-pulse service install`")
    return 0


def _cmd_run(cfg: PulseConfig) -> int:
    daemon = PulseDaemon(cfg)
    try:
        asyncio.run(daemon.run())
    except KeyboardInterrupt:
        return 0
    return 0


def _cmd_status(cfg: PulseConfig) -> int:
    store = PulseStore(cfg.db_path)
    try:
        main_be = cfg.agy.resolved_backend("main")
        triage_be = cfg.agy.resolved_backend("triage")
        conv_id = store.get_kv(cfg.conv_kv_key(main_be, "main")) or "(none)"
        kill = store.get_kv("daemon:kill_switch") == "1"
        scheds = store.list_schedules(include_disabled=False)
        digests = store.count_unflushed_digest()
        audits = store.recent_audits(limit=8)
        main_model = cfg.agy.resolved_model("main", backend_override=main_be) or "default"
        triage_model = cfg.agy.resolved_model("triage", backend_override=triage_be) or "default"
        triage_desc = f"{triage_be}:{triage_model}" if cfg.agy.triage_enabled else "disabled"
        print(f"agy-pulse v{__version__}")
        print(f"Home        : {cfg.home_dir}")
        print(f"Workspace   : {cfg.resolved_workspace}")
        print(f"Main pipe   : {main_be}:{main_model} (triage={triage_desc})")
        print(f"Policy mode : {cfg.policy.mode} | kill_switch={'ON' if kill else 'OFF'}")
        print(f"Saved conv  : {conv_id}")
        print(f"Schedules   : {len(scheds)} active | Digest buffer: {digests}")
        if audits:
            print("\nRecent audit:")
            for a in audits:
                print(f"  {a['ts'][:19]} [{a['category']}] ({a['source']}) {a['summary'][:90]}")
    finally:
        store.close()
    return 0


def _cmd_doctor(cfg: PulseConfig, live: bool) -> int:
    checks = run_doctor(cfg, live=live)
    failed = 0
    for c in checks:
        mark = "OK  " if (c.ok and not c.warn) else ("WARN" if c.warn else "FAIL")
        if not c.ok:
            failed += 1
        print(f"[{mark}] {c.name:<16} {c.detail}")
    return 1 if failed else 0


async def _run_ask(
    cfg: PulseConfig,
    prompt: str,
    lane: str,
    fresh: bool,
    backend_override: str | None = None,
    model_override: str | None = None,
) -> int:
    main_ws, triage_ws, _ = ensure_workspaces(cfg)
    store = PulseStore(cfg.db_path)
    policy = PolicyEngine(cfg.policy, home_dir=cfg.home_dir, workspace_dir=main_ws, store=store)

    active: dict[str, ActiveTurnContext | None] = {
        lane: ActiveTurnContext(lane=lane, turn_id="cli_ask", source="cli", kind="cli.ask", trust=TrustLevel.TRUSTED, summary=prompt[:80])
    }
    sock_candidate = cfg.home_dir / "run" / f"ask_{os.getpid()}.sock"
    sock_path = sock_candidate if len(str(sock_candidate).encode("utf-8")) <= 96 else Path("/tmp") / f"agyp-ask-{os.getpid()}.sock"
    hook_server = HookServer(
        socket_path=sock_path,
        policy=policy,
        store=store,
        get_active_turn=lambda ln: active.get(ln),
        is_kill_switch=lambda: False,
    )
    ws = triage_ws if lane == "triage" else main_ws
    backend = (backend_override or cfg.agy.resolved_backend(lane)).strip().lower()
    worker = create_pipe_worker(
        cfg,
        lane=lane,
        workspace_dir=ws,
        backend_override=backend,
        model_override=model_override,
        socket_path=sock_path,
        approval_handler=hook_server.evaluate_and_approve,
    )
    await hook_server.start()
    try:
        conv_key = cfg.conv_kv_key(backend, "main")
        resume_id = None if (fresh or lane == "triage") else store.get_kv(conv_key)
        await worker.start(resume_conversation_id=resume_id)
        res = await worker.send_turn(prompt, turn_context=active[lane])  # type: ignore[arg-type]
        if lane == "main" and res.conversation_id and not fresh:
            store.set_kv(conv_key, res.conversation_id)
        print(res.response.strip())
        if res.status != "SUCCESS":
            print(f"[status={res.status} error={res.error}]", file=sys.stderr)
            return 1
        return 0
    finally:
        await worker.stop()
        await hook_server.stop()
        store.close()


def _cmd_schedule(cfg: PulseConfig, args: argparse.Namespace) -> int:
    store = PulseStore(cfg.db_path)
    tz_name = cfg.router.timezone
    tz = ZoneInfo(tz_name)
    try:
        sub = args.sched_cmd
        if sub == "list":
            jobs = store.list_schedules(include_disabled=args.all)
            if not jobs:
                print("등록된 예약 작업이 없습니다.")
                return 0
            for j in jobs:
                nxt = datetime.fromisoformat(j.next_run_at).astimezone(tz).strftime("%Y-%m-%d %H:%M")
                state = "ON " if j.enabled else "OFF"
                print(f"{j.id}  [{state}] {j.kind:<4} {j.target:<6} next={nxt}  {j.name} — {j.prompt[:60]}")
            return 0

        if sub == "add":
            if args.cron:
                kind = "cron"
                expr = args.cron
                next_dt = next_cron_time(expr, tz_name)
            elif args.in_spec:
                kind = "once"
                next_dt = parse_oneshot_time(args.in_spec, tz_name)
                expr = next_dt.isoformat()
            elif args.at_spec:
                kind = "once"
                next_dt = parse_oneshot_time(args.at_spec, tz_name)
                expr = next_dt.isoformat()
            else:
                print("Error: --in, --at, 또는 --cron 중 하나를 지정하세요.", file=sys.stderr)
                return 2

            name = args.name or args.prompt[:40]
            job = store.add_schedule(
                name=name,
                kind=kind,
                expr=expr,
                tz=tz_name,
                target=args.target,
                prompt=args.prompt,
                next_run_at=next_dt.isoformat(),
                max_runs=args.max_runs,
                created_by="agent" if os.environ.get("AGY_PULSE_SOCKET") else "user",
            )
            nxt_local = next_dt.astimezone(tz).strftime("%Y-%m-%d %H:%M %Z")
            print(f"Added {job.id} ({job.kind}/{job.target}) next={nxt_local}: {job.name}")
            return 0

        if sub == "pause":
            job = store.set_schedule_enabled(args.id, False)
            print(f"Paused {job.id}" if job else f"Not found: {args.id}")
            return 0 if job else 1

        if sub == "resume":
            job = store.set_schedule_enabled(args.id, True)
            print(f"Resumed {job.id}" if job else f"Not found: {args.id}")
            return 0 if job else 1

        if sub == "delete":
            job = store.delete_schedule(args.id)
            print(f"Deleted {job.id}" if job else f"Not found: {args.id}")
            return 0 if job else 1
    finally:
        store.close()
    return 0


def _cmd_webhook_test(cfg: PulseConfig, route: str, body_str: str) -> int:
    url = f"http://{cfg.webhook.host}:{cfg.webhook.port}/hooks/{route}"
    body = body_str.encode("utf-8")
    headers = {"Content-Type": "application/json"}
    route_cfg = cfg.webhook.routes.get(route)
    secret = (route_cfg.secret() if route_cfg else "") or cfg.webhook.default_secret()
    if secret:
        sig = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
        sig_hdr = route_cfg.signature_header if route_cfg else "X-Hub-Signature-256"
        headers[sig_hdr] = f"sha256={sig}"
    req = urlrequest.Request(url, data=body, headers=headers, method="POST")
    with urlrequest.urlopen(req, timeout=10.0) as resp:
        print(f"HTTP {resp.status}: {resp.read().decode('utf-8', errors='replace')}")
    return 0


def _cmd_telegram_test(cfg: PulseConfig, message: str) -> int:
    store = PulseStore(cfg.db_path)
    try:
        client = TelegramClient(cfg.telegram, store=store, attachments_dir=cfg.resolved_workspace / "inbox" / "attachments")
        msg_id = asyncio.run(client.send_message(message))
        print(f"Sent Telegram message_id={msg_id}")
        return 0 if msg_id is not None else 1
    finally:
        store.close()


def _materialize_android_screenshot(
    cfg: PulseConfig,
    res: dict[str, object],
    *,
    out_path: str = "",
    include_base64: bool = False,
) -> dict[str, object]:
    """Decode `data.image_base64` from screen.capture into a local image file to keep stdout compact."""
    if not res.get("ok"):
        return res
    data = res.get("data")
    if not isinstance(data, dict):
        return res
    raw_b64 = data.get("image_base64")
    if not isinstance(raw_b64, str) or not raw_b64.strip():
        return res

    try:
        image_bytes = base64.b64decode(raw_b64, validate=True)
    except Exception:
        return res

    fmt = str(data.get("format") or "jpeg").strip().lower()
    ext = {"jpeg": "jpg", "jpg": "jpg", "png": "png", "webp": "webp"}.get(fmt, "jpg")
    if out_path.strip():
        dest = Path(out_path).expanduser().resolve()
    else:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        dest = (cfg.resolved_workspace / "inbox" / "screenshots" / f"screen_{ts}_{secrets.token_hex(3)}.{ext}").resolve()

    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(image_bytes)

    updated_data = dict(data)
    updated_data["saved_path"] = str(dest)
    updated_data["saved_bytes"] = len(image_bytes)
    if not include_base64:
        updated_data.pop("image_base64", None)

    updated_res = dict(res)
    updated_res["data"] = updated_data
    return updated_res


def _cmd_android(cfg: PulseConfig, args: argparse.Namespace) -> int:
    sub = args.android_cmd
    if sub == "token-gen":
        print(secrets.token_urlsafe(32))
        return 0

    as_json = bool(getattr(args, "as_json", False))
    device_id = getattr(args, "device", None) or None
    timeout = float(getattr(args, "timeout", None) or cfg.android.command_timeout_seconds)

    try:
        if sub == "devices":
            res = call_android_ipc(cfg.android_socket_path, {"op": "devices"}, timeout=10.0)
            if as_json:
                print(json.dumps(res, ensure_ascii=False, indent=2))
                return 0 if res.get("ok") else 1
            devs = res.get("devices") or []
            if not devs:
                print("연결된 안드로이드 기기가 없습니다.")
                return 0
            for d in devs:
                ctx = d.get("context") or {}
                batt = f"{ctx['battery_pct']}%" if "battery_pct" in ctx else "-"
                net = ctx.get("network_type") or "-"
                caps = ", ".join(d.get("capability_names") or []) or "-"
                print(f"{d['device_id']}  {d['device_name']} ({d.get('model') or '-'})  batt={batt}  net={net}  caps=[{caps}]")
            return 0

        if sub == "capabilities":
            req: dict[str, object] = {"op": "capabilities"}
            if device_id:
                req["device_id"] = device_id
            res = call_android_ipc(cfg.android_socket_path, req, timeout=10.0)
            if as_json:
                print(json.dumps(res, ensure_ascii=False, indent=2))
                return 0 if res.get("ok") else 1
            if not res.get("ok"):
                print(f"Error ({res.get('error_code')}): {res.get('error')}", file=sys.stderr)
                return 1
            if "capabilities" in res:
                print(f"Device: {res['device_id']}")
                for c in res["capabilities"]:
                    print(f"  - {c.get('name')} [{c.get('kind', 'action')}]: {c.get('description', '')}")
            else:
                for d in res.get("devices") or []:
                    print(f"Device: {d['device_id']} ({d.get('device_name', '')})")
                    for c in d.get("capabilities") or []:
                        print(f"  - {c.get('name')} [{c.get('kind', 'action')}]: {c.get('description', '')}")
            return 0

        action = ""
        params: dict[str, object] = {}
        if sub == "status":
            action = "device.status"
        elif sub == "notifications":
            action = "notifications.list"
            if args.package:
                params["package_name"] = args.package
            if args.ongoing:
                params["include_ongoing"] = True
        elif sub == "reply":
            action = "notification.reply"
            params = {"key": args.key, "text": args.text}
        elif sub == "action":
            action = "notification.action"
            if not (args.title or "").strip() and args.index is None:
                print("Error: --title 또는 --index 중 하나를 지정하세요.", file=sys.stderr)
                return 2
            params = {"key": args.key}
            if (args.title or "").strip():
                params["action_title"] = args.title.strip()
            if args.index is not None:
                params["action_index"] = args.index
            if (args.text or "").strip():
                params["text"] = args.text
        elif sub == "dismiss":
            action = "notification.dismiss"
            params = {"key": args.key}
        elif sub == "open":
            action = "notification.open"
            params = {"key": args.key}
        elif sub == "call":
            action = args.action
            if args.params:
                try:
                    parsed = json.loads(args.params)
                except json.JSONDecodeError as exc:
                    print(f"Invalid --params JSON: {exc}", file=sys.stderr)
                    return 2
                if not isinstance(parsed, dict):
                    print("--params must be a JSON object", file=sys.stderr)
                    return 2
                params = parsed

        res = call_android_ipc(
            cfg.android_socket_path,
            {
                "op": "command",
                "device_id": device_id or "",
                "action": action,
                "params": params,
                "timeout": timeout,
            },
            timeout=timeout + 5.0,
        )
        res = _materialize_android_screenshot(
            cfg,
            res,
            out_path=str(getattr(args, "out", "") or ""),
            include_base64=bool(getattr(args, "include_base64", False)),
        )
    except AndroidCommandError as exc:
        if as_json:
            print(json.dumps({"ok": False, "error": str(exc), "error_code": exc.code}, ensure_ascii=False))
        else:
            print(f"Error ({exc.code}): {exc}", file=sys.stderr)
        return 1

    if as_json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1

    if not res.get("ok"):
        print(f"Command failed ({res.get('error_code') or 'ERROR'}): {res.get('error')}", file=sys.stderr)
        return 1

    print(json.dumps(res.get("data"), ensure_ascii=False, indent=2))
    return 0


def _cmd_service(cfg: PulseConfig, args: argparse.Namespace) -> int:
    sub = args.svc_cmd
    if sub == "install":
        p = install_service(cfg)
        print(f"Installed & started launchd agent: {p}")
        return 0
    if sub == "uninstall":
        removed = uninstall_service()
        print("Uninstalled launchd agent." if removed else "Service plist was not installed.")
        return 0
    if sub == "start":
        res = start_service()
        print(res.stdout or res.stderr or "Started.")
        return res.returncode
    if sub == "stop":
        res = stop_service()
        print(res.stdout or res.stderr or "Stopped.")
        return res.returncode
    if sub == "restart":
        res = restart_service(cfg)
        print(res.stdout or res.stderr or "Restarted.")
        return res.returncode
    if sub == "status":
        print(service_status())
        return 0
    if sub == "logs":
        n = args.lines
        for name in ("daemon.out.log", "daemon.err.log"):
            p = cfg.logs_dir / name
            print(f"=== {p} ===")
            if p.exists():
                lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
                print("\n".join(lines[-n:]))
            else:
                print("(empty)")
        return 0
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="agy-pulse", description="Thin proactive sensor & router daemon for Agy CLI")
    p.add_argument("--version", action="version", version=f"agy-pulse {__version__}")
    p.add_argument("--home", help="Override AGY_PULSE_HOME directory")
    p.add_argument("--config", help="Override config.toml path")
    p.add_argument("-v", "--verbose", action="store_true", help="Enable debug logging")

    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="Initialize ~/.agy-pulse config, .env, and agy workspaces")
    sub.add_parser("run", help="Run the always-on proactive daemon in the foreground")
    sub.add_parser("status", help="Show daemon config, saved session, and recent audits")

    p_doc = sub.add_parser("doctor", help="Diagnose agy CLI, hooks, Telegram, and sensor readiness")
    p_doc.add_argument("--live", action="store_true", help="Perform live network checks (Telegram getMe)")

    p_ask = sub.add_parser("ask", help="Send a single test turn through the configured agent pipe & hook gate")
    p_ask.add_argument("prompt", help="Prompt text")
    p_ask.add_argument("--lane", choices=["main", "triage"], default="main")
    p_ask.add_argument("--backend", choices=list(SUPPORTED_BACKENDS), default=None, help="Override backend (agy|claude|codex|openrouter)")
    p_ask.add_argument("--model", default=None, help="Override model slug")
    p_ask.add_argument("--new", action="store_true", help="Start a fresh conversation instead of resuming")

    p_sch = sub.add_parser("schedule", help="Manage persistent cron / one-shot schedules")
    sch_sub = p_sch.add_subparsers(dest="sched_cmd", required=True)
    p_sl = sch_sub.add_parser("list", help="List schedules")
    p_sl.add_argument("--all", action="store_true", help="Include disabled/completed jobs")

    p_sa = sch_sub.add_parser("add", help="Add a cron or one-shot schedule")
    p_sa.add_argument("prompt", help="Instruction or notification text")
    p_sa.add_argument("--in", dest="in_spec", help="Relative delay (e.g. 30m, 2h, 45s)")
    p_sa.add_argument("--at", dest="at_spec", help='Wall-clock time (e.g. "15:30", "2026-12-20 09:00")')
    p_sa.add_argument("--cron", help='5-field cron (e.g. "0 8 * * mon-fri" or "@daily")')
    p_sa.add_argument("--name", help="Short human label")
    p_sa.add_argument(
        "--target",
        choices=["main", "notify", "digest"],
        default="main",
        help="Execution mode (outputs are automatically delivered to both Telegram and Android app when enabled)",
    )
    p_sa.add_argument("--max-runs", type=int, default=None)

    for act in ("pause", "resume", "delete"):
        sp = sch_sub.add_parser(act, help=f"{act.title()} a schedule by ID prefix")
        sp.add_argument("id")

    p_wh = sub.add_parser("webhook-test", help="Send a signed test POST to local webhook server")
    p_wh.add_argument("route", help="Route name under /hooks/<route>")
    p_wh.add_argument("--body", default='{"event":"ping","title":"테스트 웹훅"}')

    p_tg = sub.add_parser("telegram-test", help="Send a test message to configured Telegram chat")
    p_tg.add_argument("message", nargs="?", default="⚡ agy-pulse 텔레그램 연결 테스트")

    p_and = sub.add_parser("android", help="Inspect connected Android devices and invoke device actions")
    and_sub = p_and.add_subparsers(dest="android_cmd", required=True)

    p_and_dev = and_sub.add_parser("devices", help="List connected Android companion devices")
    p_and_dev.add_argument("--json", dest="as_json", action="store_true", help="Output raw JSON")

    p_and_cap = and_sub.add_parser("capabilities", help="Show advertised tool/action capabilities")
    p_and_cap.add_argument("--device", default="", help="Target device ID or name")
    p_and_cap.add_argument("--json", dest="as_json", action="store_true", help="Output raw JSON")

    p_and_st = and_sub.add_parser("status", help="Query live device status (battery, network, screen, listener)")
    p_and_st.add_argument("--device", default="", help="Target device ID or name")
    p_and_st.add_argument("--timeout", type=float, default=None)
    p_and_st.add_argument("--json", dest="as_json", action="store_true", help="Output raw JSON")

    p_and_not = and_sub.add_parser("notifications", help="List currently active notifications on device")
    p_and_not.add_argument("--device", default="", help="Target device ID or name")
    p_and_not.add_argument("--package", default="", help="Filter by package name")
    p_and_not.add_argument("--ongoing", action="store_true", help="Include ongoing notifications")
    p_and_not.add_argument("--timeout", type=float, default=None)
    p_and_not.add_argument("--json", dest="as_json", action="store_true", help="Output raw JSON")

    p_and_rep = and_sub.add_parser("reply", help="Reply inline to an active notification (requires approval)")
    p_and_rep.add_argument("--key", required=True, help="Android notification key")
    p_and_rep.add_argument("--text", required=True, help="Reply text")
    p_and_rep.add_argument("--device", default="", help="Target device ID or name")
    p_and_rep.add_argument("--timeout", type=float, default=None)
    p_and_rep.add_argument("--json", dest="as_json", action="store_true", help="Output raw JSON")

    p_and_act = and_sub.add_parser("action", help="Invoke a notification quick action button (requires approval)")
    p_and_act.add_argument("--key", required=True, help="Android notification key")
    p_and_act.add_argument("--title", default="", help="Quick action button label (e.g. '읽음 표시', '보관', '삭제')")
    p_and_act.add_argument("--index", type=int, default=None, help="Quick action 0-based index from action_items")
    p_and_act.add_argument("--text", default="", help="Optional RemoteInput text if the action accepts inline input")
    p_and_act.add_argument("--device", default="", help="Target device ID or name")
    p_and_act.add_argument("--timeout", type=float, default=None)
    p_and_act.add_argument("--json", dest="as_json", action="store_true", help="Output raw JSON")

    p_and_dis = and_sub.add_parser("dismiss", help="Dismiss a clearable notification (requires approval)")
    p_and_dis.add_argument("--key", required=True, help="Android notification key")
    p_and_dis.add_argument("--device", default="", help="Target device ID or name")
    p_and_dis.add_argument("--timeout", type=float, default=None)
    p_and_dis.add_argument("--json", dest="as_json", action="store_true", help="Output raw JSON")

    p_and_open = and_sub.add_parser("open", help="Open a notification's contentIntent on device (requires approval)")
    p_and_open.add_argument("--key", required=True, help="Android notification key")
    p_and_open.add_argument("--device", default="", help="Target device ID or name")
    p_and_open.add_argument("--timeout", type=float, default=None)
    p_and_open.add_argument("--json", dest="as_json", action="store_true", help="Output raw JSON")

    p_and_call = and_sub.add_parser("call", help="Invoke any advertised Android action with JSON params")
    p_and_call.add_argument("action", help="Action name (e.g. screen.capture, ui.tree, ui.tap, ui.swipe, ui.input_text, device.key, app.launch)")
    p_and_call.add_argument("--params", default="{}", help="JSON object of action parameters")
    p_and_call.add_argument("-o", "--out", default="", help="Optional output file path for screen.capture image (defaults to workspace/inbox/screenshots/)")
    p_and_call.add_argument("--include-base64", action="store_true", help="Include raw image_base64 in stdout JSON after saving")
    p_and_call.add_argument("--device", default="", help="Target device ID or name")
    p_and_call.add_argument("--timeout", type=float, default=None)
    p_and_call.add_argument("--json", dest="as_json", action="store_true", help="Output raw JSON")

    and_sub.add_parser("token-gen", help="Generate a random secure Bearer token for PULSE_ANDROID_TOKEN")

    p_svc = sub.add_parser("service", help="Manage macOS launchd LaunchAgent")
    svc_sub = p_svc.add_subparsers(dest="svc_cmd", required=True)
    for act in ("install", "uninstall", "start", "stop", "restart", "status"):
        svc_sub.add_parser(act)
    p_logs = svc_sub.add_parser("logs")
    p_logs.add_argument("-n", "--lines", type=int, default=60)

    p_alw = sub.add_parser("allowlist", help="Manage persistent 'approve & always allow' tool rules")
    alw_sub = p_alw.add_subparsers(dest="allow_cmd", required=True)
    alw_sub.add_parser("list", help="List saved allowlist rules")
    p_alw_rm = alw_sub.add_parser("rm", help="Delete an allowlist rule by ID prefix")
    p_alw_rm.add_argument("rule_id")
    alw_sub.add_parser("clear", help="Clear all saved allowlist rules")

    return p


def _cmd_allowlist(cfg: PulseConfig, args: argparse.Namespace) -> int:
    store = PulseStore(cfg.db_path)
    try:
        action = args.allow_cmd
        if action == "list":
            rules = store.list_allowlist_rules()
            if not rules:
                print("No saved allowlist rules.")
                return 0
            for r in rules:
                scope = "any" if r.trust_scope == "any" else "trusted"
                print(f"{r.id}  [{scope:7}]  {r.rule_type:14}  {r.pattern}  ({r.label})")
            return 0
        if action == "rm":
            deleted = store.delete_allowlist_rule(args.rule_id)
            if deleted is None:
                print(f"Rule not found: {args.rule_id}", file=sys.stderr)
                return 1
            store.audit("tool.allowlist.delete", "cli", f"Deleted {deleted.id} ({deleted.label})")
            print(f"Deleted {deleted.id} ({deleted.label})")
            return 0
        if action == "clear":
            count = store.clear_allowlist_rules()
            store.audit("tool.allowlist.clear", "cli", f"Cleared {count} rules")
            print(f"Cleared {count} allowlist rule(s).")
            return 0
        return 1
    finally:
        store.close()


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _setup_logging(args.verbose)
    cfg = _load_runtime_cfg(args)

    if args.command == "init":
        return _cmd_init(cfg)
    if args.command == "run":
        return _cmd_run(cfg)
    if args.command == "status":
        return _cmd_status(cfg)
    if args.command == "doctor":
        return _cmd_doctor(cfg, live=args.live)
    if args.command == "ask":
        return asyncio.run(_run_ask(cfg, args.prompt, args.lane, args.new, args.backend, args.model))
    if args.command == "schedule":
        return _cmd_schedule(cfg, args)
    if args.command == "webhook-test":
        return _cmd_webhook_test(cfg, args.route, args.body)
    if args.command == "telegram-test":
        return _cmd_telegram_test(cfg, args.message)
    if args.command == "android":
        return _cmd_android(cfg, args)
    if args.command == "service":
        return _cmd_service(cfg, args)
    if args.command == "allowlist":
        return _cmd_allowlist(cfg, args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
