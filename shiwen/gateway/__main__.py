"""Local model catalog and credential commands. No command accepts secrets as arguments."""

from __future__ import annotations

import argparse
import getpass
import locale
import sys
import warnings

from . import GatewayError, load_profiles
from .subscription import login, logout, models
from .vault import Vault

_HELP = """{prog} --config FILE [--lang en|zh-CN] COMMAND [ROUTE] [--consent]

Manage model credentials on the server. Select a route ID from the local file.
在服务端管理模型凭据。请使用本机配置中的路由 ID。

  check      Check the catalog offline · 离线校验模型目录（无需路由 ID）
  set-key    Save an API key securely  · 安全保存 API 密钥
  clear-key  Remove the API key        · 移除 API 密钥
  login      Continue with ChatGPT     · 使用 ChatGPT 继续
  models     Refresh visible models    · 更新可用模型列表
  logout     Disconnect ChatGPT        · 断开 ChatGPT 连接

  --consent  Request plan permission again during login.
             登录时重新请求套餐使用许可。
"""

_MESSAGES = {
    "checked": (
        "The catalog is valid ({count} routes). Credentials, connectivity, model availability and rates remain unverified.",
        "模型目录格式有效，共 {count} 条路由。尚未验证凭据、网络连接、模型可用性和实际费率。",
    ),
    "credential_busy": (
        "The credential store is busy. Try again shortly.",
        "凭据库正忙，请稍后重试。",
    ),
    "credential": (
        "Check the OS credential store and your login. Sign out before signing in again.",
        "请检查系统安全存储与登录状态。重新登录前请先退出。",
    ),
    "invalid_config": (
        "Check the local configuration, route ID and command.",
        "请检查本机配置、路由 ID 和命令。",
    ),
    "consent": (
        "Plan use is off. To allow it, sign in with --consent.",
        "套餐使用未开启。如需授权，请加 --consent 重新登录。",
    ),
    "timeout": ("Timed out. Check the browser and try again.", "请求超时。请检查浏览器后重试。"),
    "offline": ("Check the connection and try again later.", "请检查连接，稍后重试。"),
    "provider": ("The service could not confirm this step.", "服务未能确认本次操作。"),
    "ok": (
        "Saved locally. Review the model settings in Shiwen before use.",
        "已在本机保存。使用前请在拾问里核对模型设置。",
    ),
    "removed": ("Disconnected on this server.", "已在本机断开连接。"),
    "uncertain": (
        "Cleared locally. Check the remote connection in ChatGPT settings.",
        "本机凭据已清除。请在 ChatGPT 设置中核对远端连接。",
    ),
    "key": ("API key (hidden): ", "API 密钥（隐藏输入） "),
    "notice": (
        (
            "Continue with ChatGPT only on a private host you control. Shiwen stores this registration and encrypted "
            "credentials locally. Only authorized excerpts can be sent for inference. "
            "Plan use can consume credits. Background processing needs separate consent. "
            "Manage usage at https://chatgpt.com/settings/usage"
        ),
        (
            "仅在本人独占并控制的主机上使用 ChatGPT 继续。拾问在本机保存应用注册信息和加密凭据。"
            "推理只发送获准片段，套餐使用可能消耗额外点数。后台处理需要单独同意。"
            "在 https://chatgpt.com/settings/usage 管理用量。"
        ),
    ),
    "models": ("Available models", "可用模型"),
    "profile": ("ChatGPT profile", "ChatGPT 账号标签"),
}


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise GatewayError("invalid_config")


def main(argv: list[str] | None = None, *, prog: str = "python -m shiwen.gateway") -> int:
    args = sys.argv[1:] if argv is None else argv
    if "-h" in args or "--help" in args:
        print(_HELP.format(prog=prog))
        return 0
    lang = int((locale.getlocale()[0] or "en").lower().startswith("zh"))

    def msg(code: str) -> str:
        return _MESSAGES.get(code, _MESSAGES["provider"])[lang]

    parser = _Parser(add_help=False, allow_abbrev=False)
    parser.add_argument("--config", required=True)
    parser.add_argument("--lang", choices=("en", "zh-CN"))
    parser.add_argument("--consent", action="store_true")
    parser.add_argument(
        "command", choices=("check", "login", "logout", "models", "set-key", "clear-key")
    )
    parser.add_argument("route", nargs="?")
    try:
        options = parser.parse_args(args)
        if options.lang:
            lang = int(options.lang == "zh-CN")
        checking = options.command == "check"
        if checking != (options.route is None) or (options.consent and options.command != "login"):
            raise GatewayError("invalid_config")
        profiles = load_profiles(options.config)
        if checking:
            print(msg("checked").format(count=len(profiles.routes)))
            return 0
        route = next((r for r in profiles.routes if r.id == options.route), None)
        if not route:
            raise GatewayError("invalid_config")
        vault = Vault(profiles.path)
        if options.command in ("login", "logout", "models"):
            if route.kind != "plan":
                raise GatewayError("invalid_config")
            print(msg("profile"), route.profile_label, flush=True)
        if options.command in ("login", "models"):
            if options.command == "login":
                print(msg("notice"), flush=True)
                choices = login(route, vault, consent=options.consent)
            else:
                choices = models(route, vault)
            print(msg("models"))
            for slug, name in choices:
                print(f"  {name} ({slug})")
        elif options.command == "logout":
            if not logout(route, vault):
                print(msg("uncertain"), file=sys.stderr)
                return 1
        elif options.command == "set-key":
            if route.auth != "system" or route.kind == "plan" or not sys.stdin.isatty():
                raise GatewayError("invalid_config")
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                vault.set_key(route, getpass.getpass(msg("key")))
        else:
            vault.clear_key(route)
        print(msg("ok") if options.command in ("login", "models", "set-key") else msg("removed"))
        return 0
    except GatewayError as error:
        print(msg(error.code), file=sys.stderr)
    except (OSError, EOFError, KeyboardInterrupt, getpass.GetPassWarning):
        print(msg("credential"), file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
