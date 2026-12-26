# 拾问开发规约 · Shiwen development rules

## 提交与发布边界

1. **需求讨论留在仓库外。** 不把需求讨论、对话摘录、提示词记录、会议纪要、需求草稿、内部调研、方案取舍、路线图或内部验收清单写入 Git。转述、翻译、截图和附件同样适用。公开说明只写已核准发布的项目事实和使用方法。
2. **敏感信息不得进入仓库。** 禁止提交真实聊天、个人或组织数据、私人账号标识、设备路径、内部地址、数据库、导出、日志、备份、令牌、密钥、Cookie 和配对信息。代码、测试、样例、截图和演示使用独立构造的虚拟数据。配置模板仅用无效占位符。
3. **所有入口遵守同一规则。** 覆盖本地提交、分支和标签、文件名、提交说明、代码注释、Issue、PR、讨论区、CI 日志和发布附件。只描述公开可复现的工程行为。检查图片、文件元数据和压缩包内容。
4. **先检查再提交。** 逐项暂存已审阅的文件。用 `git diff --cached --name-status` 和 `git diff --cached` 复查实际提交内容，另查二进制文件和提交身份。推送前检查全部待推送提交。不要强制添加被忽略的私人文件。
5. **拿不准就暂停相关发布。** 先排除可疑内容并在本地核对。已泄露的凭据应立即撤销或轮换，通过私下渠道报告，避免在公开记录中复述或粘贴原值。

## 协作方式

- 用户界面、帮助、公开文档和辅助功能标签同步维护简体中文和英文。
- 交互改动检查手机、桌面、键盘操作、深浅色及减少动态效果。报告已验证和未验证的范围。

## Commit and publication boundaries

1. **Keep requirements discussions outside the repository.** Exclude conversation excerpts, prompt histories, meeting notes, draft requirements, internal research, design deliberations, roadmaps and internal acceptance checklists from Git. This includes paraphrases, translations, screenshots and attachments. Public documentation covers approved project facts and usage.
2. **Keep sensitive material out of Git.** Exclude real chats, personal or organizational data, private account identifiers, machine paths, internal addresses, databases, exports, logs, backups, tokens, keys, cookies and pairing data. Use synthetic examples in code, tests, fixtures, screenshots and demos. Use inert placeholders in configuration templates.
3. **Apply these rules everywhere.** This includes local commits, branches, tags, filenames, commit messages, code comments, issues, pull requests, discussions, CI logs and release assets. Describe only behavior that can be reproduced publicly. Inspect images, file metadata and archive contents.
4. **Review before committing.** Stage reviewed files individually. Inspect `git diff --cached --name-status` and `git diff --cached`, then separately check binaries and author identity. Review every outgoing commit before pushing. Never force-add ignored private files.
5. **Withhold uncertain material.** Exclude it and verify locally. Revoke or rotate any exposed credentials promptly. Report incidents privately without repeating sensitive values in public.

## Collaboration

- Maintain Simplified Chinese and English together for the UI, help, public documentation and accessibility labels.
- For interaction changes, check mobile and desktop layouts, keyboard use, light and dark modes, and reduced motion. Report what you verified and what remains untested.
