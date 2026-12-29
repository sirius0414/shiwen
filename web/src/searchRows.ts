import type { Knowledge, List, Question } from "./models";

type Metadata = Pick<
  Knowledge,
  "id" | "domain" | "pending_update" | "search_match" | "scope_label" | "source"
>;
export type KnowledgeRow = Metadata & Pick<Knowledge, "question" | "status" | "first_at">;
export type QuestionRow = Metadata &
  Pick<Question, "text" | "sent_at" | "precision" | "day" | "manual_domain" | "kind" | "complete">;
export type Row = KnowledgeRow | QuestionRow;
export type SearchRow = Metadata &
  (Pick<Knowledge, "question" | "first_at"> | Pick<Question, "text" | "manual_domain">);

// Select only fields used in search lists. The complete record, including drafts
// and evidence, is loaded by its own detail view.
function metadata(
  item: Metadata & Partial<Record<"scope_id" | "thread_id" | "message_id" | "version_id", string>>,
) {
  const { id, source, domain, pending_update, search_match } = item;
  const label = item.scope_label?.trim();
  const internal = [id, item.scope_id, item.thread_id, item.message_id, item.version_id].includes(label);
  return {
    id,
    source,
    domain,
    pending_update,
    scope_label: internal ? undefined : label,
    search_match: search_match && {
      relation: search_match.relation,
      differences: search_match.differences,
    },
  };
}

function entryFields(item: KnowledgeRow): KnowledgeRow {
  const { question, status, first_at } = item;
  return { ...metadata(item), question, status, first_at };
}

function questionFields(item: QuestionRow): QuestionRow {
  const { text, sent_at, precision, day, manual_domain, kind, complete } = item;
  return { ...metadata(item), text, sent_at, precision, day, manual_domain, kind, complete };
}

export function listFields(item: Row): SearchRow {
  return "question" in item
    ? { ...metadata(item), question: item.question, first_at: item.first_at }
    : { ...metadata(item), text: item.text, manual_domain: item.manual_domain };
}

export function knowledgePage({ items, limited, total }: List<KnowledgeRow>) {
  return { items: items.map(entryFields), limited, total };
}

export function questionPage({ items, limited, total }: List<QuestionRow>) {
  return { items: items.map(questionFields), limited, total };
}

type Titled = { id: string } & ({ question: string } | { text: string });

export function repeatedRows(items: Titled[] = [], offset = 0) {
  const seen = new Map<string, { id: string; position: number }>();
  const positions = new Map<string, number>();
  items.forEach((item, index) => {
    const title = ("question" in item ? item.question : item.text)
      .trim()
      .replace(/\s+/g, " ")
      .normalize("NFC");
    const previous = seen.get(title);
    if (previous !== undefined) {
      positions.set(previous.id, previous.position);
      positions.set(item.id, offset + index + 1);
    } else seen.set(title, { id: item.id, position: offset + index + 1 });
  });
  return positions;
}
