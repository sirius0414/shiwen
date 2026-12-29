# 拾问 · Shiwen

[English](README.md) · 简体中文

拾问是面向 ChatGPT 和 Codex 用户的开源个人知识与复习助手。网页可以查看问题、核对原始证据、编辑知识和专题、检索并复习。桌面应用负责本机授权、采集和同步。当前是开发版，尚未发布正式安装包。

## 先试用

准备 Python 3.11 或更新版本、[uv](https://docs.astral.sh/uv/)、Node.js 22.12 或更新的受支持版本及 npm。在本仓库根目录运行以下命令。

```sh
uv sync --locked
npm --prefix web ci
npm --prefix web run build
uv run --locked python -m shiwen demo
```

在运行服务的电脑上打开终端显示的 `/demo/` 地址。示例使用临时数据库和虚构问答，无需配对、模型账户或本机 Codex。试着搜索「星轨」，打开一条知识核对出处，再从今日清单揭晓答案并自评。按 Ctrl+C 停止服务。正常退出时临时数据随之清理。

## 连接自己的资料库

1. 在存放资料的电脑上按[部署说明](docs/server.zh-CN.md)新建并启动一个库。首次打开网页时设置独立密码。分机使用需要可信 HTTPS。
2. 在「数据与设置」中选择来源、时间范围和保留方式，创建权限最少的设备配对。个人库和设备状态都应保存在代码仓库以外的私有位置。
3. 在 [macOS 菜单栏](desktop/macos/README.zh-CN.md) 或 [Windows 托盘](desktop/windows/README.zh-CN.md)里连接同一服务，确认本机项目和读取范围。也可使用[命令行客户端](docs/client.zh-CN.md)。手动同步后到网页检查覆盖情况。
4. 按需启用后台同步、查库、复习提醒和[模型调用](docs/models.zh-CN.md)。请定期[备份并演练恢复](docs/backup.zh-CN.md)。

浏览已有资料只需连接服务端。桌面应用退出后，来自这台设备的新采集会暂停。网页和服务端可以继续使用。设置窗口关闭后，常驻客户端仍可按已授予的后台权限运行。

## 可用范围

- 本机 Codex 需要兼容的 App Server 和已明确授权的个人项目。答前查询需要独立的项目授权和宿主支持。详见[采集与会话接入](docs/client.zh-CN.md)。
- 当前无法自动读取普通 Chat 和 Work 的完整历史。跨设备同步、模型登录和 MCP 接入都不授予此权限。手动快照的覆盖范围单独标示。
- 服务端支持不启用模型的规则提炼、关键词检索和复习。向量检索需要配置兼容模型并先建立索引。资料可在网页上核对和更正。请在依据不足时保持待核状态。
- 页面提供简体中文和英文。学习日按北京时间归档。模型服务可能产生费用，请先核对接收方、权限和预算。

## 开发与验证

[构建与核验](docs/builds.zh-CN.md)介绍托管测试、构建包来源校验，以及在 Linux NAS 和 Mac 上部署的方法。

```sh
uv sync --locked --all-extras
uv run --locked --all-extras python -m pytest
npm --prefix web test
npm --prefix web run build
uv run --locked --all-extras python scripts/build_wheel.py
```

直接运行 pytest 即可，无需另建 `TMPDIR`。每轮测试在 `.shiwen-pytest/` 下使用独立目录。通过的用例随即清理临时文件，剩余文件在整轮通过、失败、按 Ctrl+C 或收到可处理的终止信号后清理。若进程被强制结束或电脑断电，下次在同一工作副本按默认方式运行时会回收遗留目录。并行运行的任务和调用方创建的目录不受影响。显式指定 `--basetemp` 时沿用 pytest 自身的规则，启动时可能清空指定目录，请只使用专门的临时路径。

网页编译产物位于 `web/dist`。使用上面的打包脚本将网页和服务端一起装入 `build/dist` 下的 wheel。浏览器测试在 `web` 目录安装 Playwright 所需浏览器后运行 `npm run test:browser`。

贡献前请阅读[开发规约](AGENTS.md)。反馈问题、测试和截图仅使用虚构资料。请勿在公开交流或 Git 历史中留下私人讨论和敏感数据。

## 开源许可

[MIT](LICENSE)
