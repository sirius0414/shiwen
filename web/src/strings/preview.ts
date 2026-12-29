export const preview = {
  previewTitle: ["核对模型处理范围", "Review model inputs"],
  previewPage: ["第 {page} 组，共 {pages} 组", "Batch {page} of {pages}"],
  previewFields: ["查看本组完整资料字段", "View all data fields for this batch"],
  previewRepetitions: [
    "此句在原文中连续出现 {count} 次。只发送一份，并附上总行数。",
    "This sentence appears on {count} consecutive lines. Only one copy and the line count will be sent.",
  ],
  previewExpand: ["展开其余 {count} 条片段", "Show remaining excerpts ({count})"],
  previewRecipient: ["接收方", "Recipient"],
  previewReview: ["复核", "Review"],
  previewPlan: [
    "处理可能消耗 ChatGPT 套餐额度或已启用的额外点数。",
    "Processing may use your ChatGPT plan allowance or enabled credits.",
  ],
  previewLanguageZh: ["标签使用简体中文", "Simplified Chinese labels"],
  previewLanguageEn: ["标签使用英文", "English labels"],
  previewParts: ["提问", "Questions"],
  previewSources: ["依据片段", "Evidence excerpts"],
  previewTexts: ["用于检索的提问文本", "Question text for search"],
  previewGenerate: [
    "模型只根据这些片段提出知识点和出处。预览不调用模型。",
    "The model proposes entries and citations from these excerpts. Previewing makes no model calls.",
  ],
  previewEmbed: [
    "用提问文本生成搜索向量。预览不调用模型。",
    "Question text is used to create search embeddings. Previewing makes no model calls.",
  ],
  previewCheck: [
    "如有疑点，复核模型可接收同样的资料，最多 {count} 组。",
    "If a claim is disputed, the review model may receive the same data for up to {count} batches.",
  ],
  previewRemote: [
    "确认后，所有组都会加入队列。请检查脱敏后是否仍有敏感信息。已交给服务方的内容无法收回。",
    "Confirming queues all batches. Check for sensitive details the privacy filter may have missed. Data already delivered to a provider cannot be recalled.",
  ],
  previewLocal: [
    "确认后，所有组都由拾问服务端的离线模型处理。",
    "Confirming queues every batch for the offline model on your Shiwen server.",
  ],
  previewCount: [
    "共 {count} 组，每组调用一次，受用量上限约束。",
    "One request per batch ({count} total). Usage limits apply.",
  ],
  review_inputs_again: [
    "上次提炼中断，无法核实当时的处理范围。已停止发送。请打开原题，重新核对并确认。",
    "Extraction stopped because the previous inputs could not be verified. Open the original question to review and confirm again.",
  ],
  previewRenewal: [
    "上次提炼中断，无法核实当时的处理范围。请核对这次发送的全部资料。重新提炼可能另计费用，已记账或用量未知的同一请求不会重发。",
    "The previous extraction stopped because its inputs could not be verified. Review all batches before confirming. New requests may incur charges. Identical requests already billed or with unknown usage stay blocked.",
  ],
  previewRenewSubmit: ["重新确认 {count} 组", "Confirm batches again ({count})"],
  previewSupplement: [
    "已保留上次 {retained} 个子问的提案。这次只补 {missing} 个漏项，会另计调用。你可以确认续做一次，全部核验通过后再一起保存。",
    "Proposals from the last run ({retained}) are kept. Only missing questions ({missing}) will be sent. This one-time follow-up uses additional requests. All proposals must pass validation before saving.",
  ],
  previewSupplementSubmit: ["仅补 {count} 个漏项", "Submit missing questions only ({count})"],
  supplement_unavailable: [
    "无法把漏项和已保留的内容分开处理。请对照原文核对，不会重复发送整条记录。",
    "The missing items could not be isolated. Check the original evidence. The full record will not be resent.",
  ],
  supplemented: ["已转入缺项续做", "Continued with missing items only"],
  invalid_supplement: [
    "补充结果未通过核验，原有知识未改动。请对照原文核对。",
    "The follow-up failed validation. Existing entries are unchanged. Review the original evidence.",
  ],
  previewSubmit: ["处理全部 {count} 组", "Process all batches ({count})"],
  preview_no_pending: [
    "这些提问已有所选模型的向量。",
    "These questions already have embeddings from the selected model.",
  ],
} as const;
