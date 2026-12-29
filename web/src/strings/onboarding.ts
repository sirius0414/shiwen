export const onboarding = {
  temporaryTitle: ["仅供临时体验", "Temporary sample only"],
  temporaryHelp: [
    "这里是独立的临时样例，关闭服务后数据会清理。要长期保存资料，请单独初始化个人库。",
    "This sample is isolated. Its data is cleared when the service closes. Initialize a separate personal library to keep your records.",
  ],
  startPersonal: ["创建并启动个人库", "Create and start a personal library"],
  setupCommands: [
    "请在已安装拾问的服务端，进入受保护的私人数据目录。仅首次使用时初始化。已有库直接启动原文件。",
    "On the server with Shiwen installed, open a protected data folder. Initialize only on first use. For an existing library, serve its original file.",
  ],
  returnSample: ["返回样例", "Return to sample"],
  openExisting: ["已有主库？", "Already have a library?"],
  otherServer: ["打开已有主库", "Open an existing library"],
  trustedServer: [
    "仅打开你信任的拾问服务端。这里的密码和配对信息不会随地址发送。若原主机离线，请先恢复连接。",
    "Open only a Shiwen server you trust. This page won’t forward passwords or pairing details. If your server is offline, reconnect to it first.",
  ],
  serverAddress: ["主库的 HTTPS 地址", "Library HTTPS address"],
  serverAddressHelp: [
    "仅填主机和端口，不含用户名、密码或路径。请在目标页核对地址和证书后再登录。",
    "Enter just the HTTPS host and optional port. Check the address and certificate on the destination before signing in.",
  ],
  addressIssue: [
    "请使用另一台服务端的完整 HTTPS 地址。请勿附加路径、参数或凭据。",
    "Use an HTTPS address for a different server. Leave out paths, query parameters and credentials.",
  ],
  openServer: ["前往主库", "Open library"],
  accountStep: ["进入个人库", "Sign in to your library"],
  accountReady: [
    "已登录。样例与个人资料分开保存。",
    "You’re signed in. Samples are kept separate from your own records.",
  ],
  targetStep: ["确认数据位置", "Check where your library lives"],
  whichHost: ["本机与分机如何连接", "Connect from this computer or another one"],
  sameHost: [
    "同一台电脑上，桌面客户端连接浏览器地址栏中的拾问服务端。",
    "On the same computer, connect the desktop app to the Shiwen server in the browser address bar.",
  ],
  remoteHost: [
    "分机部署时，每台采集电脑都应连接同一个可信 HTTPS 地址。离线请重试原地址，避免在其他电脑创建第二份库。",
    "On separate computers, connect each desktop to the same trusted HTTPS server. If it’s offline, retry that address to avoid creating a second library.",
  ],
  scopeStep: ["选择个人来源与设备", "Choose sources and devices"],
  chooseSource: ["选择个人来源", "Choose a personal source"],
  connectDevice: ["管理采集设备", "Manage capture devices"],
  deviceReady: [
    "已有设备配对并获准同步。请在各台电脑上核对本机绑定与后台权限。",
    "A paired device has sync access. Check the local project binding and background permission on each computer.",
  ],
  devicePendingGuide: [
    "采集设备待配对。请在目标电脑的拾问客户端输入配对码。若已丢失，请撤销邀请后重新配对。",
    "Pairing is pending. Enter the code in Shiwen on the capture computer. If you lost it, revoke the invitation and pair again.",
  ],
  deviceExpiredGuide: [
    "采集设备的配对邀请已过期。请在设备授权中重新生成配对码。",
    "The capture device invitation expired. Create a new pairing code under Devices.",
  ],
  studyStep: ["决定如何整理与复习", "Choose how to process and review"],
  dailyChoices: [
    "每日最多 {limit} 题 · {minutes} 分钟",
    "Daily limits · {limit} questions · {minutes} minutes",
  ],
  backgroundShort: ["后台同步", "Background sync"],
  chooseSchedule: ["设置复习和同步", "Choose review and sync settings"],
  chooseModels: ["查看模型和费用", "Check models and costs"],
  checkResult: ["查看收录结果", "Check what arrived"],
  checkJobs: ["查看需要处理的任务", "Check jobs needing attention"],
  storedCount: [
    "当前可查看 {count} 条知识。选一条回看依据。",
    "Visible entries · {count}. Open an entry to check its evidence.",
  ],
  emptyAfterSync: [
    "暂时没有可回查的知识。请核对下方已检查区间，可按日补查。",
    "No entries yet. Check the dates covered below or request a specific day.",
  ],
  awaitDesktop: [
    "还没有成功同步的记录。请在采集电脑上完成绑定并运行一次同步。",
    "No successful sync yet. Bind a project and run a sync on the capture computer.",
  ],
  archiveAccess: [
    "需在采集电脑上绑定一个可确认归属的个人项目。归档对话也需可见，未分类或归属不明的对话不在范围内。侧边会话需单独授权。",
    "Bind a verified personal project on the capture computer. Archived conversations must be visible. Unclassified and unverified chats are excluded. Side conversations need separate permission.",
  ],
  sideAccess: [
    "仅可接入已绑定主会话中归属明确且可见的侧边会话。",
    "Only visible side conversations linked to a verified primary conversation can be included.",
  ],
  scopePreview: ["授权范围预览", "Preview permissions"],
  previewScopeHint: [
    "实际可读取范围由采集电脑核对。这里不会读取对话。",
    "The capture computer verifies actual access. This preview reads no conversation content.",
  ],
  expectedScan: ["最早检查时间", "Earliest next check"],
  waitingScan: ["等待设备检查", "Waiting for a device to check"],
  manualScan: ["等待手动同步或导入", "Waiting for manual sync or import"],
  noScan: ["当前无法安排自动检查", "Automatic checks unavailable"],
  scanHelp: [
    "这是服务端给出的最早时间。实际检查还需设备在线、绑定有效且已获本机授权。",
    "This is the earliest time requested by the server. A connected device still needs a valid binding and local permission.",
  ],
} as const;
