export const compare = {
  checkLinkPrompt: ["核对目标的原提问", "Check the original question for this entry"],
  linkPromptMissing: [
    "没有找到能唯一对应此版本的原提问。请先核对目标条目的来源。",
    "No single original question could be verified for this version. Check the entry’s sources before linking.",
  ],
  compareOpen: ["对照整理", "Compare entries"],
  compareHint: [
    "先核对两条知识的内容和接收方。预览不会调用模型。",
    "Check the two entries and the recipient first. Previewing makes no model calls.",
  ],
  compareClose: ["收起对照", "Close comparison"],
  compareManual: [
    "生成模型尚未启用或暂不可用。仍可在下方手动填写关联。",
    "The generation model is off or unavailable. You can still write the link below.",
  ],
  compareInputs: ["核对本次材料", "Review the inputs"],
  compareFirst: ["第一条知识", "First entry"],
  compareSecond: ["第二条知识", "Second entry"],
  compareBrief: [
    "模型会根据以下内容归纳共同点与适用边界。请核对是否仍有敏感信息。",
    "The model will compare what these entries have in common and when each applies. Check for sensitive details.",
  ],
  compareRemote: [
    "本次材料将发给所示接收方。已发送的内容无法收回。",
    "These inputs will go to the recipient shown here. Sent data cannot be recalled.",
  ],
  compareLocal: [
    "本次由拾问服务端的离线模型处理。",
    "The offline model on your Shiwen server will handle this request.",
  ],
  compareCost: [
    "按配置估算，本次预留预算 {cost}。实际费用以服务方账单为准。",
    "Estimated budget reservation · {cost}. Actual charges depend on the provider.",
  ],
  compareRetention: [
    "7 天内可复用暂存的建议。确认保存后才会建立关联，不会改动原有知识或练习。",
    "Suggestions can be reused for up to 7 days. Only your confirmation saves a link. Entries and practice stay unchanged.",
  ],
  compareTokens: ["请求输出上限 {count} 个 token", "Requested limit · {count} output tokens"],
  compareLanguage: ["输出语言", "Output language"],
  compareAllow: ["允许本次对照", "Allow one comparison"],
  compareRenew: ["再次授权对照", "Allow another comparison"],
  compareRenewal: [
    "上次建议已过期或不再可用。再次授权会重新发送材料，可能再次计费。你也可以继续手动填写关联。",
    "The previous suggestion expired or is no longer available. Another comparison sends the inputs again and may incur another charge. You can still write the link below.",
  ],
  comparePriorCharge: [
    "之前的请求可能已经扣费。拾问不会自动重发。请核对模型用量，或继续手动填写关联。",
    "An earlier request may have incurred a charge. Shiwen won’t resend automatically. Check model usage or write the link below.",
  ],
  compareBusy: [
    "正在对照。关闭窗口不会撤回已发送的内容。",
    "Comparing entries. Closing this window won’t recall sent data.",
  ],
  compareUnconfirmed: [
    "尚未收到结果。请重新预览以检查进度，拾问不会自动重发。",
    "No result received yet. Preview again to check for a result. Shiwen won’t resend automatically.",
  ],
  compareAgain: ["重新预览", "Preview again"],
  compareSuggestion: ["模型建议", "Model suggestion"],
  compareNoEvidence: [
    "现有依据不足以说明两者的联系。可以手动填写，或先不关联。",
    "The evidence doesn’t establish a link. You can write your own explanation or leave the entries unlinked.",
  ],
  compareBoundary: ["适用边界", "When the link applies"],
  compareCheck: [
    "请对照原文核实。填入后仍可修改，保存关联不会改变练习或成绩。",
    "Check the entries before using this suggestion. You can edit it before saving. Saving a link won’t change practice or grades.",
  ],
  compareUse: ["填入建议", "Use suggestion"],
  compareReplace: ["用建议替换草稿", "Replace draft with suggestion"],
  compareUsed: [
    "已填入模型建议，尚未保存。请核对并修改，保存关联不会改变练习或成绩。",
    "Suggestion added to this draft. Check and edit it before saving. Saving a link won’t change practice or grades.",
  ],
  compareUndo: ["恢复原草稿", "Restore previous draft"],
  compareSave: ["确认并保存关联", "Confirm and save link"],
  compareChanged: [
    "知识版本已变更。请关闭窗口，核对两条知识后重新关联。",
    "An entry has changed. Close this window and check both entries before linking them again.",
  ],
  compareRecheck: ["重新核对关联", "Review link again"],
  link_changed: [
    "无法核对当前关联。请刷新后再试。",
    "The current link couldn’t be verified. Refresh before trying again.",
  ],
  linkChanged: [
    "已有记录或关联已更改。请核对当前内容。",
    "This link already exists or has changed. Check the current version.",
  ],
  linkHidden: [
    "这条关联已隐藏。请核对后再决定是否恢复。",
    "This link is hidden. Check it before deciding whether to restore it.",
  ],
  linkDiscard: ["放弃草稿", "Discard draft"],
  linkReplace: ["确认用草稿覆盖", "Replace with my draft"],
  linkRestore: ["确认恢复并保存草稿", "Restore and save my draft"],
  linkRefresh: ["刷新并核对关联", "Refresh and review link"],
  linkRemoveLatest: ["确认移除当前关联", "Remove latest link"],
  compareNeedsReview: [
    "关联依据已变更，原说明已隐藏。请根据当前版本重新核对。",
    "The evidence changed. The old explanation is hidden. Review the current entries before using this link.",
  ],
  compareOrigin: ["模型建议，已人工核对", "Model suggestion checked by you"],
  compareRestricted: [
    "本次模型处理未获授权。你可以继续手动填写关联。",
    "Model processing isn’t authorized for this comparison. You can still write the link below.",
  ],
  compareUnsupported: [
    "对照需要两条知识都有完整的原始回答作为依据，且内容未经手动改写。你可以继续手动填写关联。",
    "Comparison requires two entries supported by complete original answers, with no manual rewrites. You can still write the link below.",
  ],
  compareExpired: [
    "建议已失效。请恢复原草稿，再核对最新材料和接收方。",
    "This suggestion is out of date. Restore your previous draft and check the current inputs and recipient.",
  ],
  compareInvalid: [
    "模型建议没有通过核验。可以直接在下方手动填写关联。",
    "The model suggestion failed validation. You can write the link below.",
  ],
} as const;
