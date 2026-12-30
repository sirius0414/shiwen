# 构建与核验

[English](builds.md) · 简体中文

[CI 工作流](../.github/workflows/ci.yml)在 Linux、Windows 和 macOS 上检查应用，并在 Chromium、Firefox 和 WebKit 中运行浏览器测试。推送至 `main`、`ci/**` 或手动执行工作流时，还会构建下列安装包。只有主分支通过检查后才会进入来源证明步骤。该步骤只下载两个包，不检出或执行应用代码。工作流不访问正在运行的资料库，也不连接部署目标。

| 目标 | 构建产物 | 检查内容 |
| --- | --- | --- |
| Linux x86-64 Docker 主机 | `nas-amd64` | 首次安装、双设备配对、重复收录、Wiki 与复习、在独立位置恢复加密备份、更新、撤销及确认 |
| Apple 芯片 Mac | `macos-arm64-development` | 构建菜单栏应用，核验签名与许可，在临时用户目录中安装并检查未配对的采集器 |

## NAS 预发布版

个人账号持有的非派生仓库支持发布 Linux x86-64 预发布版。仓库所有者可以向 `main` 推送提交，或在 `main` 上手动启动一次新的 CI。最初发起人和本次执行人都必须是仓库所有者。发布任务会核对当前分支最新提交和安装包来源证明。标签格式为 `nas-<运行 ID>-<尝试次数>`，保留原有的最新稳定版。

从对应的 GitHub Release 下载安装包与 Sigstore 证明到空目录。将 `REPOSITORY` 设为可信的 `OWNER/REPOSITORY`，将 `COMMIT` 设为已独立核对的 40 位提交标识。解压前执行以下校验。

```sh
gh attestation verify shiwen-nas-amd64.tar.gz \
  --bundle shiwen-nas-amd64.tar.gz.sigstore.json --repo "$REPOSITORY" \
  --source-ref refs/heads/main --source-digest "$COMMIT" \
  --signer-workflow "$REPOSITORY/.github/workflows/ci.yml" \
  --deny-self-hosted-runners --predicate-type https://slsa.dev/provenance/v1
```

自动核验时还需核对签名中的仓库 ID、所有者 ID 和运行记录，确认对应的是预期的成功构建及其执行次数。受信根的管理方式见[离线校验说明](https://docs.github.com/en/actions/how-tos/secure-your-work/use-artifact-attestations/verify-attestations-offline)。

## 下载单个 Actions 构建包

请使用可信源码、具备 Actions 读取权限且支持[来源核验的 GitHub CLI](https://cli.github.com/manual/gh_attestation_verify) 和 Python 3.11 或更新版本。独立核对仓库和完整的 40 位提交标识。将 `REPOSITORY` 设为 `OWNER/REPOSITORY`，将 `COMMIT` 设为已检查的提交标识。在项目根目录执行，每次使用新的私有目录。

```sh
mkdir -p build
mkdir -m 700 build/verified
python3 -IB scripts/fetch_build.py nas --repo "$REPOSITORY" --commit "$COMMIT" --output build/verified
```

将 `nas` 改成 `mac` 可检查 Mac 开发包。[下载工具](../scripts/fetch_build.py)检查主分支相应工作流是否成功、产物是否唯一、外层归档摘要和内部文件名是否匹配。接着检查 GitHub 托管环境生成的来源证明，要求工作流、分支和提交全部一致。通过后才会在指定目录留下安装包，并打印该包的 SHA-256。工具不会安装应用。NAS 包保留 7 天，Mac 开发包保留 1 天。过期后可在已核验的主分支版本上重新运行。主分支如有变化，请先检查新的提交标识。

要在接收端再次核对 GitHub 产物的摘要，请添加 `--archive`。工具先验证内部安装包的来源证明，再保存原始 Actions ZIP，输出该 ZIP 的 SHA-256。传输后，应独立从同一工作流取得产物的大小和摘要，核对一致后再取出安装包。

## 部署

**NAS**　通过可信通道传输 `shiwen-nas-amd64.tar.gz`，在目标主机核对 SHA-256 与下载工具输出一致。解压到新的私有目录，按 [NAS 更新说明](../server/nas/README.zh-CN.md#更新已有服务)操作。先保留核验过的异机备份、测试恢复，再停止现有服务。通过原网页入口和设备检查后再确认更新。换版保留原网络和存储配置。

**Mac**　开发包使用临时签名，用于检查构建。GitHub 来源证明不包含 Apple Developer ID 签名和公证。个人开发请使用核验过的提交[在本机构建](../server/macos/BUILD.zh-CN.md)，再按[安装与回滚说明](../desktop/macos/README.zh-CN.md)操作。`--local-build` 仅适用于自己在本机生成的包。保留系统安全检查，在同步核验完成前保留旧应用。
