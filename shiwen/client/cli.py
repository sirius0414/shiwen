"""Bilingual console interface and the entry point shared with native shells."""

from __future__ import annotations

import argparse
import getpass
import sqlite3
import sys
import time
from collections.abc import Iterable
from pathlib import Path
from typing import NoReturn

from ..privacy import redact
from . import review
from .bindings import bind_project, enabled, permitted, stop
from .collector import Collector, Result
from .desktop import Desktop, enroll, last_sync_issue, manual_sync, run_desktop
from .errors import ClientError
from .i18n import Language
from .integration import install, remove
from .lookup import run_hook
from .selection import PAGE_SIZE, confirmed_file, preview
from .snapshot import selected_file
from .state import DeviceState, default_folder, local_status
from .transport import DeviceAPI


class _Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, add_help=False, allow_abbrev=False, **kwargs)

    def error(self, message: str) -> NoReturn:
        # The input can contain a private server address or directory.
        raise ClientError("invalid_request")


def _arguments(argv: list[str]) -> argparse.Namespace:
    parser = _Parser(prog="shiwen-client")
    parser.add_argument("--lang", choices=("zh-CN", "en"))
    parser.add_argument("--state", type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("desktop", "status", "pause", "resume"):
        commands.add_parser(command)
    pair = commands.add_parser("pair")
    pair.add_argument("--server", required=True)
    pair.add_argument("--code-stdin", action="store_true")
    commands.add_parser("unpair").add_argument("--confirm", required=True, action="store_true")
    bind = commands.add_parser("bind")
    bind.add_argument("--scope", required=True)
    bind.add_argument("--project", type=Path, required=True)
    bind.add_argument("--personal", action="store_true")
    bind.add_argument("--allow-lookup", dest="lookup", action="store_true", default=None)
    bind.add_argument("--allow-review", dest="review", action="store_true", default=None)
    commands.add_parser("stop-lookup").add_argument("--scope", required=True)
    commands.add_parser("stop-review").add_argument("--scope", required=True)
    integrate = commands.add_parser("integrate")
    integrate.add_argument("--scope", required=True)
    integrate.add_argument("--project", type=Path, required=True)
    integrate.add_argument("--remove", action="store_true")
    integrate.add_argument("--confirm", action="store_true", required=True)
    sync = commands.add_parser("sync")
    sync.add_argument("--scope")
    sync.add_argument("--day")
    background = commands.add_parser("background").add_mutually_exclusive_group(required=True)
    background.add_argument("--enable", dest="enabled", action="store_true")
    background.add_argument("--disable", dest="enabled", action="store_false")
    commands.add_parser("run").add_argument("--once", action="store_true")
    inspect = commands.add_parser("preview")
    snapshot = commands.add_parser("snapshot")
    for command in (inspect, snapshot):
        command.add_argument("--scope", required=True)
        command.add_argument("--file", type=Path, required=True)
        command.add_argument("--personal", action="store_true")
        command.add_argument("--confirmation")
    inspect.add_argument("--offset", type=int, default=0)
    snapshot.add_argument("--current-branch", action="store_true")
    snapshot.add_argument("--revision", type=int)
    snapshot.add_argument("--thread", action="append")
    hook = commands.add_parser("hook")
    mcp = commands.add_parser("mcp")
    for command in (hook, mcp):
        target = command.add_mutually_exclusive_group(required=True)
        target.add_argument("--scope")
        target.add_argument("--bound", action="store_true")
    mcp.add_argument("--session-id")
    commands.add_parser("today").add_argument("--claim", action="store_true")
    reply = commands.add_parser("review")
    reply.add_argument("--id", required=True)
    reply.add_argument("--version", type=int, required=True)
    reply.add_argument("--action", choices=review.ACTIONS, required=True)
    reply.add_argument("--confirm", action="store_true")
    commands.add_parser("delivered").add_argument("--day", required=True)
    return parser.parse_args(argv)


def _pair(folder: Path, args: argparse.Namespace, ui: Language) -> None:
    if args.code_stdin:
        code = sys.stdin.readline(514).rstrip("\r\n")
    elif sys.stdin.isatty():
        code = getpass.getpass(ui("一次性配对码  ", "One-time pairing code  "))
    else:
        raise ClientError("invalid_request")
    enroll(folder, args.server, code)
    print(ui("本机已配对。用 status 查看范围。", "Device paired. Use status to see its scopes."))


def _progress(flags: dict, ui: Language) -> None:
    if flags.get("in_progress"):
        units = flags["confirmed_units"]
        batches = flags["confirmed_batches"]
        checked = (
            ui(f"已完整核对 {units} 个主会话", f"Root conversations fully checked · {units}")
            if units
            else ui("首个主会话尚未核对完", "Checking the first root conversation")
        )
        print(
            ui(
                f"扫描未完成。{checked}，服务端已确认 {batches} 批。",
                f"Scan in progress. {checked}. Batches acknowledged · {batches}.",
            ),
            flush=True,
        )


def _status(runner: Collector, folder: Path, ui: Language) -> None:
    flags = local_status(folder)
    print(
        ui("本机", "Device"),
        ui("暂停", "Paused"),
        ui.flag(flags["paused"]),
        ui("后台", "Background"),
        ui.flag(flags["background"]),
        ui("待传", "Pending"),
        flags["pending"],
    )
    _progress(flags, ui)
    if issue := last_sync_issue(flags):
        print(ui("上次桌面同步遇到问题。", "Previous desktop sync issue."), ui.message(issue))
    plan = runner.read_plan()
    cadence = (
        ui(f"每 {plan.interval_minutes} 分钟", f"Every {plan.interval_minutes} min")
        if plan.mode == "incremental"
        else ui("每日 ", "Daily ") + plan.daily_time + " · Asia/Shanghai"
    )
    print(
        ui("服务端已连接", "Server connected"),
        cadence,
        ui("暂停", "Paused"),
        ui.flag(plan.paused),
        ui("后台", "Background"),
        ui.flag(plan.background),
    )
    for scope in plan.scopes:
        local = runner.state.get("binding", scope.id)
        allowed = scope.enabled and not scope.paused
        lookup = permitted(plan, scope, "lookup") and enabled(runner.state, scope.id)
        reminders = permitted(plan, scope, "review") and enabled(runner.state, scope.id, "review")
        parts = [
            scope.id,
            ui.term(scope.kind),
            " ".join(redact(scope.label).split()),
            ui.term(scope.retention),
            ui("启用 ", "Enabled ") + ui.flag(allowed),
        ]
        if scope.kind in {"codex", "side"}:
            bound = bool(local and local["target"] == scope.target)
            parts.extend(
                (
                    ui("已绑定 ", "Bound ") + ui.flag(bound),
                    ui("查库 ", "Lookup ") + ui.flag(lookup and bound),
                    ui("复习提醒 ", "Review reminders ") + ui.flag(reminders and bound),
                )
            )
        elif scope.kind in {"chat", "work"} and runner.reader is None:
            parts.append(ui.term("unsupported"))
        print(" · ".join(parts))


def _print_results(results: Iterable[Result], ui: Language) -> int:
    failed = False
    seen = False
    for item in results:
        seen = True
        print(
            item.scope_id,
            ui.term(item.status),
            ui(f"新增 {item.accepted}", f"Added {item.accepted}"),
            ui(f"重复 {item.duplicates}", f"Duplicates {item.duplicates}"),
            ui(f"跳过 {item.skipped}", f"Skipped {item.skipped}"),
            sep=" · ",
        )
        if item.reason in {"continuation", "interrupted"} or item.complete:
            continue
        failed = True
        print(ui.message(item.reason or item.status))
    if not seen:
        print(ui.message("invalid_window"))
        return 1
    return int(failed)


def _print_snapshot(results: Iterable[Result], ui: Language) -> int:
    """Count only confirmed messages. A missing receipt does not mean a failed write."""
    added = duplicates = skipped = batches = 0
    finished = False
    partial = False
    try:
        for item in results:
            batches += 1
            added += item.accepted
            duplicates += item.duplicates
            skipped += item.skipped
            finished = item.status == "success"
            print(
                ui(
                    f"服务端已确认第 {batches} 批，本次累计",
                    f"Batch {batches} confirmed. Totals so far",
                ),
                ui(f"新增 {added}", f"Added {added}"),
                ui(f"重复 {duplicates}", f"Duplicates {duplicates}"),
                ui(f"跳过 {skipped}", f"Skipped {skipped}"),
                sep=" · ",
                flush=True,
            )
            if not finished and item.reason != "continuation":
                partial = True
                print(ui.message(item.reason or item.status), file=sys.stderr)
    except ClientError as exc:
        if exc.code == "server_update":
            print(ui.message("snapshot_update"), file=sys.stderr)
        else:
            print(ui.message(exc.code), file=sys.stderr)
        if batches or exc.temporary or exc.code == "invalid_reply":
            print(ui.message("snapshot_interrupted"), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print(ui.message("snapshot_interrupted"), file=sys.stderr)
        return 130
    print(
        ui(
            "快照仅供手动补录，不能证明同步完整。",
            "Manual snapshots do not establish sync coverage.",
        )
    )
    if not batches or not (added or duplicates):
        print(ui.message("snapshot_branch"), file=sys.stderr)
        return 1
    if not finished or partial or skipped:
        print(ui.message("snapshot_partial"), file=sys.stderr)
        return 1
    return 0


def _poll(folder: Path, ui: Language, *, once: bool) -> int:
    desktop = Desktop(folder)
    while True:
        result = desktop.handle({"action": "tick"})
        _progress(result, ui)
        if not result["ok"] or (once and not result.get("in_progress")):
            print(ui.message("idle" if result.get("idle") else result["code"]), flush=True)
        if once or result["code"] in {
            "unpaired",
            "unauthorized",
            "storage",
            "background_denied",
            "server_update",
            "paused",
        }:
            return int(not result["ok"])
        time.sleep(result["next_check"])


def _preview(runner: Collector, args: argparse.Namespace, ui: Language) -> None:
    result = preview(
        runner,
        args.scope,
        args.file,
        personal=args.personal,
        offset=args.offset,
        confirmation=args.confirmation,
    )
    print(
        ui(
            "本地快照预览 · 仅当前分支 · 北京时间",
            "Local snapshot preview · Current path only · Beijing time",
        )
    )
    print(ui("可选", "Available"), result["total"], ui("跳过", "Skipped"), result["skipped"])
    if result["items"] and (result["skipped"] or any(item["partial"] for item in result["items"])):
        print(ui.message("snapshot_time"))
    for item in result["items"]:
        print()
        print("--thread", item["id"])
        if item["title"]:
            print("  │ " + item["title"])
        print("  │ " + item["excerpt"])
        print(review._moment(item["first_at"]), "–", review._moment(item["last_at"]))
        print(
            ui("消息数", "Messages"),
            item["count"],
            ui("时间不详", "Undated"),
            item["undated"],
            ui("已脱敏", "Redacted"),
            item["redacted"],
            ui("含不完整消息", "Incomplete") + " " + ui.flag(item["partial"]),
            ui("已归档", "Archived") + " " + ui.flag(item["archived"]),
        )
    if not result["items"]:
        print(ui.message("snapshot_branch"))
        return
    print()
    print("--confirmation", result["confirmation"])
    if args.offset + PAGE_SIZE < result["total"]:
        print(
            ui("带上确认值继续预览", "Continue preview with the confirmation value"),
            "--offset",
            args.offset + PAGE_SIZE,
        )
    print(
        ui(
            "确认后用 snapshot，附上确认值和已选会话的 --thread",
            "After checking, use snapshot with the confirmation and each selected --thread",
        )
    )
    print("--current-branch --revision", result["revision"])
    print(
        ui(
            "30 分钟内有效，提交后重新预览。未上传会话。",
            "Valid for 30 minutes and one submission. No conversation has been uploaded.",
        )
    )


def _remote(
    folder: Path, state: DeviceState, api: DeviceAPI, args: argparse.Namespace, ui: Language
) -> int:
    runner = Collector(state, api)
    if args.command == "status":
        _status(runner, folder, ui)
    elif args.command == "integrate":
        if folder.absolute() != default_folder().absolute():
            raise ClientError("integration_profile")
        install(state, runner.read_plan(), args.scope, args.project)
        print(
            ui(
                "已为本项目生成配置。请在 Codex 中核对并信任这两个钩子。",
                "Project configuration created. Review and trust both hooks in Codex.",
            )
        )
    elif args.command == "bind":
        bind_project(
            state,
            runner.read_plan(),
            args.scope,
            args.project,
            personal=args.personal,
            allow_lookup=args.lookup,
            allow_review=args.review,
        )
        print(ui("个人项目已绑定。", "Personal project bound."))
    elif args.command == "sync":
        return _print_results(manual_sync(runner, scope_id=args.scope, day=args.day), ui)
    elif args.command == "preview":
        _preview(runner, args, ui)
    elif args.command == "snapshot":
        if (
            args.current_branch
            or args.thread is not None
            or args.revision is not None
            or args.confirmation is not None
        ):
            reader = confirmed_file(
                state,
                args.file,
                personal=args.personal,
                current_branch=args.current_branch,
                confirmation=args.confirmation,
                revision=args.revision,
                thread_ids=args.thread,
            )
        else:
            if args.file.suffix.lower() == ".zip":
                raise ClientError("snapshot_zip_preview")
            reader = selected_file(args.file, personal=args.personal)
        return _print_snapshot(runner.snapshot(args.scope, reader), ui)
    elif args.command == "today":
        review.today(api, ui, claim=args.claim)
    elif args.command == "review":
        review.review(
            api, ui, key=args.id, version=args.version, action=args.action, confirm=args.confirm
        )
    elif args.command == "delivered":
        review.delivered(api, ui, args.day)
    else:
        raise ClientError("invalid_request")
    return 0


def _execute(folder: Path, args: argparse.Namespace, ui: Language) -> int:
    if args.command == "desktop":
        return run_desktop(folder)
    if args.command == "hook":
        run_hook(folder, args.scope, ui.code)
    elif args.command == "mcp":
        try:
            from .mcp import server
        except ImportError:
            raise ClientError("missing_mcp") from None
        server(folder, args.scope, ui.code, session_id=args.session_id).run(transport="stdio")
    elif args.command == "pair":
        _pair(folder, args, ui)
    elif args.command == "run":
        return _poll(folder, ui, once=args.once)
    else:
        with DeviceState.open(folder) as state:
            if args.command == "unpair":
                state.forget()
                print(
                    ui(
                        "本机配对已清除。请另在网页撤销设备。",
                        "Local pairing cleared. Revoke this device in the web app too.",
                    )
                )
            elif args.command in {"pause", "resume"}:
                state.control(paused=args.command == "pause")
                print(ui("本机同步暂停", "Sync paused on device"), ui.flag(args.command == "pause"))
            elif args.command == "background":
                state.control(background=args.enabled)
                print(ui("本机后台许可", "Device background access"), ui.flag(args.enabled))
            elif args.command == "stop-review":
                stop(state, "review", args.scope)
                print(
                    ui(
                        "本机已停止该项目的复习提醒和回复。",
                        "Reminders and replies stopped for this project on this device.",
                    )
                )
            elif args.command == "stop-lookup":
                stop(state, "lookup", args.scope)
                print(
                    ui(
                        "已停止后续查库。已经交给 Codex 的内容无法收回。",
                        "Future lookups stopped. Context already shared with Codex cannot be recalled.",
                    )
                )
            elif args.command == "integrate" and args.remove:
                remove(state, args.scope, args.project)
                print(ui("本项目的拾问配置已移除。", "Shiwen configuration removed from this project."))
            else:
                link = state.connection()
                with DeviceAPI(link.server, link.token) as api:
                    return _remote(folder, state, api, args, ui)
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    ui = Language.select()
    try:
        for idx, arg in enumerate(argv):
            if arg == "--lang" and idx + 1 < len(argv):
                ui = Language.select(argv[idx + 1])
            if arg.startswith("--lang="):
                ui = Language.select(arg.split("=", 1)[1])
        if not argv or "--help" in argv or "-h" in argv:
            print(ui.help())
            return 0
        args = _arguments(argv)
        return _execute(args.state or default_folder(), args, ui)
    except KeyboardInterrupt:
        return 130
    except ClientError as exc:
        print(ui.message(exc.code), file=sys.stderr)
    except (OSError, sqlite3.Error):
        print(ui.message("storage"), file=sys.stderr)
    except (EOFError, ValueError, TypeError, KeyError, OverflowError):
        print(ui.message("invalid_reply"), file=sys.stderr)
    except Exception:  # noqa: BLE001 - omit private input and local paths from terminal errors.
        print(ui.message("rejected"), file=sys.stderr)
    return 1
