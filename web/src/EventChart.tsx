import { useLayoutEffect, useRef, useState } from "react";
import {
  BadgeHelp,
  BookmarkMinus,
  Check,
  Clock3,
  Eye,
  Lightbulb,
  ListChecks,
  MessageCircleQuestion,
  MessagesSquare,
  MinusCircle,
  X,
  type LucideIcon,
} from "lucide-react";
import { useLocale, type Key } from "./i18n";
import type { Timeline } from "./models";

type Event = Timeline["events"][number];
type Lane = "questions" | "practices" | "results";
type Code = { lane: Lane; title: Key; icon: LucideIcon };
const codes = new Map(
  Object.entries({
    asked: { lane: "questions", title: "asked", icon: MessageCircleQuestion },
    asked_again: { lane: "questions", title: "asked_again", icon: MessagesSquare },
    forgot: { lane: "questions", title: "forgot", icon: BookmarkMinus },
    practice: { lane: "practices", title: "practiceEvent", icon: ListChecks },
    hint: { lane: "practices", title: "hintEvent", icon: Lightbulb },
    hint2: { lane: "practices", title: "hint2Event", icon: Lightbulb },
    reveal: { lane: "practices", title: "revealEvent", icon: Eye },
    skipped: { lane: "practices", title: "skippedEvent", icon: Clock3 },
    independent: { lane: "results", title: "independent", icon: Check },
    assisted: { lane: "results", title: "assisted", icon: MinusCircle },
    miss: { lane: "results", title: "miss", icon: X },
  } satisfies Record<string, Code>),
);
export function eventLabel(kind: string): Code {
  return codes.get(kind) ?? { lane: "practices", title: "unknown", icon: BadgeHelp };
}
export type Observation = { lane: Lane; start: number; stop: number };
// Keep the calendar independent of the prediction axis. A forecast never creates a recorded event.
const day = (at: number) => Math.floor((at + 28800) / 86400);
export function includesEvent(window: Observation, event: Event) {
  const date = day(event.at);
  return eventLabel(event.kind).lane === window.lane && window.start <= date && date < window.stop;
}
type Bucket = Observation & { kinds: Set<string>; count: number };
function groups(events: Event[], maximum: number, first: number, last: number) {
  const stride = Math.max(1, Math.ceil((last - first + 1) / maximum));
  const length = Math.floor((last - first) / stride) + 1;
  const lanes: Lane[] = ["questions", "practices", "results"];
  const rows = lanes.map((lane) => ({
    lane,
    kinds: new Set<string>(),
    bins: Array.from({ length }, (_, i): Bucket => ({
      lane,
      start: first + i * stride,
      stop: Math.min(first + (i + 1) * stride, last + 1),
      kinds: new Set<string>(),
      count: 0,
    })),
  }));
  for (const event of events) {
    const row = rows[lanes.indexOf(eventLabel(event.kind).lane)];
    const bucket = row?.bins[Math.floor((day(event.at) - first) / stride)];
    if (!row || !bucket) continue;
    bucket.count++;
    bucket.kinds.add(event.kind);
    row.kinds.add(event.kind);
  }
  return rows.filter((row) => row.kinds.size);
}
export function EventChart({
  events,
  selected,
  choose,
}: {
  events: Event[];
  selected?: Observation;
  choose: (slot: Observation) => void;
}) {
  const { fmt, t, n } = useLocale();
  const container = useRef<HTMLElement>(null);
  const [size, resize] = useState(1);
  useLayoutEffect(() => {
    const el = container.current;
    if (!el || !events.length) return;
    const layout = () => resize(Math.max(1, Math.min(16, Math.floor(el.clientWidth / 54))));
    layout();
    const observer = new ResizeObserver(layout);
    observer.observe(el);
    return () => observer.disconnect();
  }, [events.length]);
  const first = events.at(0),
    last = events.at(-1);
  if (!first || !last) return null;
  const rows = groups(events, size, day(first.at), day(last.at));
  const date = (value: number) => fmt(value * 86400, "day");
  return (
    <section ref={container} className="observations" aria-label={t("actualEvents")}>
      <h3>{t("actualEvents")}</h3>
      <small>{t("eventGuide")}</small>
      <div className="between wrap observed-range">
        <time>{fmt(first.at, "day")}</time>
        {day(first.at) !== day(last.at) && <time>{fmt(last.at, "day")}</time>}
      </div>
      {rows.map((row) => (
        <div className="observation-row" key={row.lane}>
          <div className="observed-keys" aria-hidden="true">
            {Array.from(row.kinds, (kind) => {
              const { icon: Icon, title } = eventLabel(kind);
              return (
                <span key={kind}>
                  <Icon size={14} />
                  {t(title)}
                </span>
              );
            })}
          </div>
          <div className="observation-bins">
            {row.bins.map((slot) => {
              if (!slot.count) return <span key={slot.start} aria-hidden="true" />;
              const range =
                slot.stop === slot.start + 1
                  ? date(slot.start)
                  : date(slot.start) + " – " + date(slot.stop - 1);
              const labels = Array.from(slot.kinds, (kind) => t(eventLabel(kind).title)).join(" · ");
              const description = range + " · " + labels + " · " + t("eventCount", { number: slot.count });
              const active =
                selected?.lane === row.lane && selected.start === slot.start && selected.stop === slot.stop;
              return (
                <button
                  key={slot.start}
                  type="button"
                  aria-pressed={active}
                  title={description}
                  aria-label={description}
                  onClick={() => choose({ lane: row.lane, start: slot.start, stop: slot.stop })}
                >
                  <span className="observation-shapes" aria-hidden="true">
                    {Array.from(slot.kinds, (kind) => {
                      const Icon = eventLabel(kind).icon;
                      return <Icon size={15} key={kind} />;
                    })}
                  </span>
                  {slot.count > 1 && <span>{n(slot.count)}</span>}
                </button>
              );
            })}
          </div>
        </div>
      ))}
    </section>
  );
}
