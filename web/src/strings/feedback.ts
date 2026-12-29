export const feedback = {
  feedbackOpen: ["模型点评", "Model feedback"],
  feedbackChoose: ["先核对，再决定是否发送", "Review before sending"],
  feedbackBefore: [
    "预览会把你的回答交给拾问服务端，展示本题的参考片段，计作查看提示。此时不会调用模型或评分。",
    "Previewing sends your draft to your Shiwen server and shows reference excerpts. It counts as a hint. No model call or grade is made.",
  ],
  feedbackTemporary: [
    "拾问不长期保存作答文字和点评。是否答出由你判断。",
    "Shiwen doesn’t retain your written answer or feedback long term. You decide how well you recalled it.",
  ],
  feedbackPrivacy: [
    "请检查以上内容有无隐私遗漏。",
    "Check these excerpts for sensitive details the filter missed.",
  ],
  feedbackShow: ["预览并查看提示", "Preview and view hints"],
  feedbackPayload: ["核对发送内容", "Check what will be sent"],
  feedbackAllow: [
    "允许 {recipient} 仅为本次点评使用以上内容",
    "Allow {recipient} to use these excerpts for this feedback request",
  ],
  feedbackSend: ["确认发送一次", "Confirm and send once"],
  feedbackLocal: ["确认在本机处理", "Confirm local processing"],
  feedbackSending: [
    "正在请求点评。关闭窗口无法撤回已经发出的内容。",
    "Requesting feedback. Closing this window cannot recall sent data.",
  ],
  feedbackSkip: ["返回练习", "Back to practice"],
  feedbackUnavailableTitle: ["暂时无法点评", "Feedback unavailable"],
  feedbackUnmetered: [
    "拾问没有此模型的计费信息。请向服务方核对是否收费。",
    "Shiwen has no pricing information for this model. Check with the provider for any charges.",
  ],
  feedbackUnavailable: [
    "尚未启用可用的生成模型。你可以用本地对照，也可以直接查看参考答案并自评。",
    "No generation model is enabled and available. Compare with the evidence locally or reveal the answer and rate yourself.",
  ],
  feedbackReady: ["点评只供参考，成绩由你填写。", "Feedback is a suggestion. You choose your grade."],
  feedbackManual: [
    "可以继续作答，用本地对照或查看答案后自行评价。",
    "Keep practicing, compare locally or reveal the answer and rate yourself.",
  ],
  feedbackSent: [
    "本题已请求过点评，不会重复发送。",
    "Feedback was already requested for this question. It won’t be sent again.",
  ],
  feedbackCheckUsage: [
    "请核对模型用量。本题不会自动重发，也没有记录成绩。",
    "Check model usage. The request won’t be resent automatically and no grade was recorded.",
  ],
  feedbackHintRecorded: ["已计作查看提示，尚未评分。", "Recorded as a hint. No grade has been recorded."],
  feedbackFields: ["查看全部发送字段", "View all fields to be sent"],
  feedbackTitle: ["对照你的回答", "Compare your answer"],
  feedbackFollow: ["再想一步", "One more question"],
  feedbackRetire: ["收起并清除点评", "Dismiss and clear feedback"],
  feedbackCorrect: ["核对依据或更正参考答案", "Check sources or correct the reference answer"],
  feedback_matched: ["可能表达了同一意思", "May express the same idea"],
  feedback_missing: ["值得补充的要点", "Worth checking for an omission"],
  feedback_conflict: ["可能存在分歧", "Possible disagreement"],
  feedback_uncertain: ["暂时无法判断", "Unable to tell"],
  feedbackWhy: [
    "现有文字不足以判断你的说法与参考内容是否一致。",
    "These excerpts aren’t enough to tell whether your explanation agrees with the reference.",
  ],
  feedback_support: ["参考片段", "Reference"],
  feedback_condition: ["适用条件", "Condition"],
  feedback_exception: ["例外或限制", "Exception or limit"],
  feedbackAnswer: ["你的作答片段", "Your answer"],
  feedbackAccess: [
    "本题已有变化，请关闭并刷新后再练习。",
    "This question changed. Close and refresh before practicing again.",
  ],
  feedbackProtected: [
    "为了保护隐私，已拦截整次请求。请自行移除敏感内容后再预览。",
    "The request was blocked for privacy. Remove sensitive information yourself before previewing again.",
  ],
  feedbackLimit: [
    "请尽量在 12 句内作答。若本题材料过长，可以用本地对照。",
    "Keep your answer to 12 sentences or fewer. You can compare locally if the reference is too long.",
  ],
  feedbackUsage: ["查看用量或设置", "View usage or settings"],
} as const;
