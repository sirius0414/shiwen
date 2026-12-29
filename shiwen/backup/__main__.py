"""Interactive local backup administration. Secrets are never command-line options."""

from __future__ import annotations

import argparse
import getpass
import locale
import sqlite3
import sys
import warnings
from contextlib import closing
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from ..db import Database, Problem
from ..ownership import exclusive
from . import (
    BackupError,
    configure_backup,
    create_backup,
    forget_backup,
    get_backup_status,
    restore_backup,
    run_scheduled_backup,
    set_backup_enabled,
    verify_backup,
)
from .snapshot import sqlite_failure

_TEXT = {
    "help": (
        """{prog} [--lang en|zh-CN] --db FILE COMMAND
  create FILE       Write a new encrypted backup
  verify FILE [--scratch DIR]
                    Rehearse in memory or on a private disk, no --db needed
  restore FILE      Restore into an empty library and disable access
  configure DIR [--interval-days N] [--keep N]
                    Store the passphrase in the OS vault and enable automatic backups
  status            Show the schedule and last result
  pause | resume    Pause or resume automatic backups
  run               Run one scheduled backup if due
  forget            Disable the schedule and remove its stored passphrase""",
        """{prog} [--lang en|zh-CN] --db FILE COMMAND
  create FILE       新建加密备份
  verify FILE [--scratch DIR]
                    默认在内存中演练恢复，可指定私有磁盘，无需 --db
  restore FILE      恢复到空库，保持访问权限关闭
  configure DIR [--interval-days N] [--keep N]
                    在系统凭据库保存密语并启用自动备份
  status            查看计划与上次结果
  pause | resume    暂停或恢复自动备份
  run               到期时执行一次自动备份
  forget            关闭计划并移除已保存的密语""",
    ),
    "enter": ("Backup passphrase (12–256 characters) ", "输入备份密语（12–256 个字符） "),
    "repeat": ("Repeat the passphrase ", "再次输入备份密语 "),
    "create": ("Encrypted backup saved and checked.", "已保存并校验加密备份。"),
    "verify": ("In-memory restore and integrity checks passed.", "内存恢复演练与完整性校验通过。"),
    "disk_verify": ("Restore rehearsal and integrity checks passed.", "磁盘恢复演练与完整性校验通过。"),
    "scratch_warning": (
        (
            "Unencrypted data will be written temporarily. Use private encrypted storage. "
            "After interruption, check for remaining .shiwen-verify- folders."
        ),
        "将临时写入未加密资料。请使用私有加密磁盘，中断后检查有无遗留的 .shiwen-verify- 目录。",
    ),
    "backup_private_directory": (
        "Choose a directory accessible only to this account.",
        "请选择仅当前账户可访问的目录。",
    ),
    "backup_scratch": (
        "Check available space, permissions and any remaining .shiwen-verify- folders.",
        "请检查可用空间、权限和遗留的 .shiwen-verify- 目录。",
    ),
    "restore": (
        "Restored. Review exclusions, confirm the only writable host, then authorize sources again.",
        "已恢复。请核对排除项，确认唯一写入主机，再重新授权来源。",
    ),
    "history": (
        "Older backups may retain deleted material. For migration, stop writes on the old host.",
        "旧备份可能仍含已删除的资料。迁移时，请先停止旧主机写入。",
    ),
    "forget": (
        "Schedule and stored passphrase removed. Files remain.",
        "已移除计划和保存的密语。备份文件保留。",
    ),
    "unconfigured": ("Automatic backups are not configured.", "尚未配置自动备份。"),
    "paused": ("Automatic backups are paused.", "已暂停自动备份。"),
    "running": ("Backup in progress.", "正在备份。"),
    "ready": (
        "Automatic backups enabled. Waiting for the first run.",
        "已启用自动备份，等待首次运行。",
    ),
    "ok": ("The latest backup succeeded.", "最近一次备份成功。"),
    "error": ("The latest run needs attention.", "最近一次运行需要处理。"),
    "daily": ("Daily · Keep {keep}", "每天备份一次 · 保留 {keep} 份"),
    "policy": ("Every {days} days · Keep {keep}", "每 {days} 天备份一次 · 保留 {keep} 份"),
    "last": ("Last success · {date} Beijing time", "最近成功 · {date} 北京时间"),
    "next": ("Next due · {date} Beijing time", "下次到期 · {date} 北京时间"),
    "backup_invalid": ("Incorrect passphrase or damaged backup.", "密语不正确或备份已损坏。"),
    "backup_format": (
        "Unsupported backup format. Check the application version.",
        "不支持该格式，请核对应用版本。",
    ),
    "backup_data": ("Library or backup data failed validation.", "资料库或备份数据未通过校验。"),
    "backup_demo": ("Demo libraries cannot use backups.", "样例库不支持备份与恢复。"),
    "backup_counts": (
        "Record counts do not match. Check another copy.",
        "记录数不一致，请检查其他副本。",
    ),
    "backup_relations": ("Broken references. Check another copy.", "记录引用不完整，请检查其他副本。"),
    "backup_passphrase": (
        "Use a passphrase of 12–256 characters. Enter it identically twice when creating a backup.",
        "密语长度应为 12–256 个字符。新建备份时，两次输入须一致。",
    ),
    "library_busy": ("Stop the server before restoring.", "请先停止服务端，再执行恢复。"),
    "backup_io": (
        "Check available disk space, the file, the private folder and access permissions.",
        "请检查可用磁盘空间、文件、私有目录及访问权限。",
    ),
    "backup_exists": ("File already exists. Choose a new filename.", "文件已存在，请使用新文件名。"),
    "backup_not_empty": (
        "Recovery requires an empty library. Choose a new file.",
        "恢复需要空库，请选择新文件。",
    ),
    "backup_not_configured": ("Configure backups on the server first.", "请先在服务端配置自动备份。"),
    "backup_keyring": (
        "Unlock a supported system vault or use manual backup.",
        "请解锁受支持的系统凭据库，或手动备份。",
    ),
    "backup_previous_secret": (
        "Schedule updated. Remove the previous Shiwen backup entry from the system vault.",
        "已更新计划。请从系统凭据库移除上一条拾问备份密语。",
    ),
    "backup_settings": ("Set the interval and copy count to 1–365.", "间隔天数和保留份数应为 1–365。"),
    "backup_too_large": ("A record exceeds the backup size limit.", "单条记录超出备份大小限制。"),
    "backup_transaction": ("Use a dedicated database connection.", "请使用独立数据库连接。"),
    "backup_cleanup": (
        "Backup saved. Check permissions to remove expired copies.",
        "已保存备份，请检查过期副本的清理权限。",
    ),
    "backup_terminal": ("Use a terminal with hidden input.", "请在支持隐藏输入的终端运行。"),
    "cancelled": ("Cancelled.", "已取消。"),
}


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise BackupError("help")


def _options(args: list[str]) -> argparse.Namespace:
    parser = _Parser(add_help=False, allow_abbrev=False)
    parser.add_argument("--db", type=Path)
    parser.add_argument("--lang", choices=("en", "zh-CN"))
    parser.add_argument("--interval-days", type=int)
    parser.add_argument("--keep", type=int)
    parser.add_argument("--scratch", type=Path)
    files = ("create", "verify", "restore", "configure")
    parser.add_argument("command", choices=(*files, "status", "pause", "resume", "run", "forget"))
    parser.add_argument("target", type=Path, nargs="?")
    options = parser.parse_args(args)
    if (options.command in files) != (options.target is not None):
        raise BackupError("help")
    if options.command != "verify" and (options.scratch is not None or not options.db):
        raise BackupError("help")
    if options.command != "configure" and (
        options.interval_days is not None or options.keep is not None
    ):
        raise BackupError("help")
    return options


def _phrase(lang: int, repeat: bool) -> str:
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            phrase = getpass.getpass(_TEXT["enter"][lang])
            if repeat and phrase != getpass.getpass(_TEXT["repeat"][lang]):
                raise BackupError("backup_passphrase")
        except (EOFError, getpass.GetPassWarning):
            raise BackupError("backup_terminal") from None
    return phrase


def _show_status(info: dict, lang: int) -> int:
    print(_TEXT[info["status"]][lang])
    if info["configured"]:
        policy = "daily" if info["interval_days"] == 1 else "policy"
        print(_TEXT[policy][lang].format(days=info["interval_days"], keep=info["keep"]))
        for title, key in (("last", "last_success"), ("next", "next_due")):
            if info[key] is not None:
                date = datetime.fromtimestamp(info[key], ZoneInfo("Asia/Shanghai"))
                print(_TEXT[title][lang].format(date=date.strftime("%Y-%m-%d %H:%M")))
    if info["error"]:
        print(_TEXT.get(info["error"], _TEXT["backup_data"])[lang], file=sys.stderr)
        return 1
    return 0


def _run(options: argparse.Namespace, lang: int) -> int:
    command = options.command
    target = options.target
    if command in {"create", "restore", "configure"}:
        print(_TEXT["history"][lang])
    if command == "verify":
        if options.scratch is not None:
            print(_TEXT["scratch_warning"][lang], file=sys.stderr)
            command = "disk_verify"
        result = verify_backup(None, target, _phrase(lang, False), scratch_dir=options.scratch)
    else:
        path = options.db.expanduser()
        if path.is_symlink() or (command != "restore" and not path.is_file()):
            raise BackupError("backup_io")
        database = Database(path)
        if command == "restore":
            if not target.is_file() or target.is_symlink():
                raise BackupError("backup_io")
            if not path.exists() or path.stat().st_size == 0:
                database.initialize()
        with closing(database.connect()) as db:
            if command == "create":
                result = create_backup(db, target, _phrase(lang, True))
            elif command == "restore":
                result = restore_backup(db, target, _phrase(lang, False))
            elif command == "configure":
                info = configure_backup(
                    db,
                    target,
                    _phrase(lang, True),
                    interval_days=1 if options.interval_days is None else options.interval_days,
                    keep=7 if options.keep is None else options.keep,
                )
                return _show_status(info, lang)
            elif command == "forget":
                forget_backup(db)
                print(_TEXT["forget"][lang])
                return 0
            elif command in ("pause", "resume"):
                return _show_status(set_backup_enabled(db, command == "resume"), lang)
            elif command == "run":
                return _show_status(run_scheduled_backup(db), lang)
            else:
                return _show_status(get_backup_status(db), lang)
    print(_TEXT[command][lang])
    print(" · ".join(f"{k}={v}" for k, v in result["counts"].items()))
    return 0


def main(args: list[str] | None = None, *, prog: str = "python -m shiwen.backup") -> int:
    args = sys.argv[1:] if args is None else args
    language = (locale.getlocale()[0] or "").lower()
    lang = int(language.startswith(("zh_cn", "zh_hans")))
    if "--lang" in args and args.index("--lang") + 1 < len(args):
        lang = int(args[args.index("--lang") + 1] == "zh-CN")
    if "-h" in args or "--help" in args:
        print(_TEXT["help"][lang].format(prog=prog))
        return 0
    try:
        options = _options(args)
        if options.lang:
            lang = int(options.lang == "zh-CN")
        if options.command == "restore":
            if not options.target.is_file() or options.target.is_symlink():
                raise BackupError("backup_io")
            with exclusive(options.db, creating=True):
                return _run(options, lang)
        return _run(options, lang)
    except Problem as exc:
        error = "library_busy" if exc.code == "library_busy" else "backup_io"
    except BackupError as exc:
        error = exc.code
    except sqlite3.Error as exc:
        error = sqlite_failure(exc)
    except (OSError, ValueError, RuntimeError):
        error = "backup_io"
    except KeyboardInterrupt:
        error = "cancelled"
    message = _TEXT.get(error, _TEXT["backup_data"])[lang]
    print(message.format(prog=prog) if error == "help" else message, file=sys.stderr)
    return 2 if error == "help" else 1


if __name__ == "__main__":
    sys.exit(main())
