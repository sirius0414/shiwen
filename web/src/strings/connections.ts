export const connections = {
  connectionsTitle: ["API 连接", "API connections"],
  connectionAdd: ["添加 API 连接", "Add API connection"],
  connectionEdit: ["编辑 API 连接", "Edit API connection"],
  connectionIntro: [
    "选择协议，填写服务商提供的地址、密钥和模型 ID。保存后可单独测试，不会自动发送对话。",
    "Choose a protocol and enter your provider’s URL, API key and model ID. Saving a connection never sends conversations. You can test it separately.",
  ],
  connectionName: ["连接名称", "Connection name"],
  connectionNameHint: ["我的模型服务", "My model provider"],
  connectionProtocol: ["API 协议", "API protocol"],
  connectionUrl: ["API 基础地址", "API base URL"],
  connectionPath: [
    "保留服务商要求的路径，如 /v1。请勿填入密钥或具体操作路径。",
    "Include any required prefix such as /v1. Leave out credentials and the operation path.",
  ],
  connectionKey: ["API 密钥", "API key"],
  connectionKeyHint: ["输入 API 密钥", "Enter your API key"],
  connectionKeep: ["留空以沿用当前密钥", "Leave blank to keep the existing key"],
  connectionRemember: ["在这台服务器上记住密钥", "Remember this key on the server"],
  connectionSession: [
    "密钥仅在本次登录期间保存在服务端内存中。退出登录或重启服务后需要重新填写。",
    "The server keeps this key in memory for your login session. Enter it again after signing out or restarting the server.",
  ],
  connectionVault: [
    "密钥会写入服务端加密凭据库，其他已登录的会话也能使用这条连接。",
    "The server stores the key in its encrypted credential store. Other signed-in sessions can use this connection.",
  ],
  connectionModel: ["模型 ID", "Model ID"],
  connectionModelHint: ["输入模型 ID 或从列表中选择", "Enter a model ID or choose from the list"],
  connectionFetch: ["加载模型", "Load models"],
  connectionOptions: ["选择模型，共 {count} 个", "Choose from {count} models"],
  connectionListHelp: [
    "加载列表会把密钥发送到上方地址的 /models。也可以直接填写模型 ID。",
    "Loading sends the key to /models at the URL above. You can also enter a model ID directly.",
  ],
  connectionMore: ["输出格式与费用", "Output format and costs"],
  connectionFormat: ["结构化输出", "Structured output"],
  connectionRates: ["填写每百万 Token 的美元费率", "Set USD rates per million tokens"],
  connectionNoRates: [
    "未填写费率，仅限制调用次数。服务商仍可能收费。",
    "Without rates, only request counts are capped. Your provider may still charge you.",
  ],
  connectionDefault: ["用作默认知识提炼模型", "Use by default for extraction"],
  connectionActive: ["用于知识提炼", "Extraction default"],
  connectionConsent: [
    "允许按上述限额调用模型，费用由服务商收取。",
    "Allow model requests within these limits. Provider charges may apply.",
  ],
  connectionChange: [
    "保存会关闭后台模型处理。更换接收方或密钥后，需要重新授权来源。",
    "Saving turns off background model processing. Changing the recipient or key requires new source permissions.",
  ],
  connectionSave: ["保存连接", "Save connection"],
  connectionTest: ["测试连接", "Test connection"],
  connectionTesting: ["正在请求模型…", "Waiting for the model…"],
  connectionProbe: [
    "测试将实际调用一次模型，发送随机算术题并核对 JSON 回答。占用调用额度，可能产生费用。不会发送个人资料。",
    "Testing uses one live generation to check a JSON answer to a random arithmetic problem. It counts toward your allowance and may incur charges. No personal data is sent.",
  ],
  connectionVerified: ["模型验证通过", "Model response verified"],
  connectionReceipt: ["{ms} 毫秒", "{ms} ms"],
  connectionNoUsage: ["服务商未返回用量", "The provider did not report usage"],
  connectionUnpriced: ["费用未估算", "Cost unavailable"],
  connectionSkippedCosts: [
    "有 {count} 次调用未配置费率，未计入预计费用。",
    "The estimate excludes {count} requests without configured rates.",
  ],
  connectionTemporary: ["仅本次登录", "This login only"],
  connectionSaved: ["已加密保存", "Stored securely"],
  connectionMissing: ["需要重新填写密钥", "Enter the key again"],
  connectionRemove: ["移除连接", "Remove connection"],
  connectionRemoveHint: [
    "将移除「{name}」和对应密钥，并停用对它的调用。已有用量记录会保留。",
    "Remove “{name}” and its key and stop using it for model requests. Usage records are retained.",
  ],
  connection_key: [
    "请重新填写密钥。更改地址、协议或保存方式需要再次输入密钥。",
    "Enter the key again after changing the URL, protocol or storage option.",
  ],
  connection_url: [
    "请填写公网 HTTPS 基础地址，不含凭据、查询参数或 /responses、/chat/completions、/models 等操作路径。",
    "Use a public HTTPS base URL without credentials, query parameters or an operation path such as /responses, /chat/completions or /models.",
  ],
  connection_limit: ["最多可保存 32 条 API 连接。", "You can save up to 32 API connections."],
  connection_name: ["该名称已使用，请更换连接名称。", "That connection name is in use. Choose another."],
  connection_prices: [
    "已设置每日费用上限。请填写输入和输出费率，才能按金额限制调用。",
    "A daily cost limit is set. Enter input and output rates so that the limit can be enforced.",
  ],
  connection_vault: [
    "服务器的凭据库不可用。可取消勾选「记住密钥」，仅在本次登录期间使用。",
    "The server credential store is unavailable. Uncheck Remember to use this key for this session only.",
  ],
  connection_foreground: [
    "临时密钥仅支持前台调用。请关闭后台处理，或加密保存密钥。",
    "Session keys are for foreground requests. Disable background processing or store the key securely.",
  ],
  connection_answer: [
    "模型已返回结果，但答案未通过核对。请检查所选模型与输出格式。",
    "The model responded with an incorrect answer. Check your model and output format.",
  ],
  connection_inactive: [
    "请先将这条连接启用为默认知识提炼模型。",
    "Enable this connection as the extraction default first.",
  ],
  no_connection_models: [
    "没有可选模型。请直接填写模型 ID。",
    "No models were available. Enter a model ID directly.",
  ],
  https_required: [
    "请通过 HTTPS 或本机回环地址管理密钥。",
    "Manage keys over HTTPS or a loopback connection.",
  ],
  connectionAuthError: [
    "请核对密钥和所选模型的访问权限。",
    "Check the API key and access to the selected model.",
  ],
} as const;
