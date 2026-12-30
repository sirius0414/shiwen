export const connections = {
  connectionsTitle: ["API 连接", "API connections"],
  connectionAdd: ["添加 API 连接", "Add API connection"],
  connectionEdit: ["编辑 API 连接", "Edit API connection"],
  connectionIntro: [
    "保存后可测试连接。保存时不会调用模型或发送对话。",
    "You can test the connection after saving. Saving makes no model calls and sends no conversations.",
  ],
  connectionName: ["连接名称", "Connection name"],
  connectionNameHint: ["我的模型服务", "My model provider"],
  connectionProtocol: ["API 协议", "API protocol"],
  connectionUrl: ["API 基础地址", "API base URL"],
  connectionPath: [
    "保留 /v1 等必要路径，省略 /responses 等操作名。",
    "Include a prefix such as /v1 if required. Omit operation paths such as /responses.",
  ],
  connectionKey: ["API 密钥", "API key"],
  connectionKeyHint: ["输入 API 密钥", "Enter your API key"],
  connectionKeep: ["留空以沿用当前密钥", "Leave blank to keep the existing key"],
  connectionRemember: ["在这台服务器上记住密钥", "Remember this key on the server"],
  connectionSession: [
    "密钥暂存在服务器内存中，退出登录或服务重启后需重新填写。",
    "The key stays in server memory until your session ends or the server restarts.",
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
    "加载列表会将密钥发送到上方地址的 /models。",
    "Loading sends the key to /models at the address above.",
  ],
  connectionEffort: ["思考强度", "Reasoning effort"],
  effortDefault: ["跟随服务商", "Provider default"],
  effort_none: ["关闭 (none)", "Off (none)"],
  effort_minimal: ["极低 (minimal)", "Minimal"],
  effort_low: ["低 (low)", "Low"],
  effort_medium: ["中 (medium)", "Medium"],
  effort_high: ["高 (high)", "High"],
  effort_xhigh: ["超高 (xhigh)", "Extra high (xhigh)"],
  effort_max: ["最高 (max)", "Maximum (max)"],
  effortHelp: [
    "测试和提炼使用同一强度。支持的档位因模型而异，强度越高可能越慢、消耗越多。",
    "Tests and extraction use the same effort. Supported levels vary by model. Higher effort may take longer and use more tokens.",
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
    "测试仅发送一道算术题，实际调用一次模型，可能收费。",
    "The test sends only a math problem. One live request counts toward your limit and may incur charges.",
  ],
  connectionVerified: ["模型验证通过", "Model response verified"],
  connectionPrefix: [
    "服务商省略了路由前缀，返回的模型名称与所选模型相符。",
    "The provider omitted the routing prefix. The returned model name matches your selection.",
  ],
  connectionUnreported: [
    "已核对答案。服务商未返回模型 ID，无法核对模型名称。",
    "The answer is correct. The provider omitted the model ID, so its name could not be checked.",
  ],
  connectionReceipt: ["{ms} 毫秒", "{ms} ms"],
  connectionNoUsage: ["服务商未返回用量", "The provider did not report usage"],
  connectionUnpriced: ["费用未估算", "Cost unavailable"],
  connectionSkippedCosts: [
    "有 {count} 次调用未配置费率，未计入预计费用。",
    "The estimate excludes {count} requests without configured rates.",
  ],
  connectionTemporary: ["仅本次登录", "This login only"],
  connectionSaved: ["已加密保存", "Stored securely"],
  connectionMissing: ["缺少密钥", "Key needed"],
  connectionReenter: ["重新填写密钥", "Re-enter API key"],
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
  connection_response: [
    "服务商没有返回有效的 JSON 响应。请核对 API 基础地址和协议。",
    "The provider did not return a valid JSON response. Check the API base URL and protocol.",
  ],
  connection_model_mismatch: [
    "服务商返回的模型 ID 与所选模型不符。请核对模型 ID 和服务商的转发设置。",
    "The returned model ID differs from your selection. Check the model ID and provider routing.",
  ],
  connection_message: [
    "已收到响应，但未找到符合协议的文本回答。请核对 API 协议，或改用支持文本生成的模型。",
    "The response contained no supported text answer. Check the API protocol or choose a text generation model.",
  ],
  connection_json: [
    "模型已回答，但无法解析成 JSON 对象。请检查「输出格式与费用」里的结构化输出选项。",
    "The answer was not a valid JSON object. Check structured output under Output format and costs.",
  ],
  connection_schema: [
    "模型返回了 JSON，但答案格式不符合要求。请检查结构化输出设置或换用支持该格式的模型。",
    "The model returned JSON in the wrong format. Check structured output or use a model that supports the selected format.",
  ],
  connectionUnsupported: [
    "服务商不接受这项请求。请核对协议和模型 ID，尝试让思考强度跟随服务商，并检查输出格式。",
    "The provider rejected the request. Check the protocol and model ID, try the default reasoning effort and check the output format.",
  ],
  connectionIncomplete: [
    "模型没有完整回答。可降低思考强度后再测试，之前的调用可能已计费。",
    "The answer was incomplete. Try a lower reasoning effort. The request may have incurred charges.",
  ],
  connectionTimeout: [
    "等候模型回答超时，未自动重试。请先查看用量，或降低思考强度。",
    "The model timed out. No retry was sent. Check usage or lower the reasoning effort.",
  ],
  connectionOffline: [
    "服务器无法连接服务商。请检查 API 基础地址和网络。",
    "The server could not reach the provider. Check the API base URL and network.",
  ],
  connectionRate: ["已达到请求频率上限，请稍后再试。", "Request rate limit reached. Try again later."],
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
