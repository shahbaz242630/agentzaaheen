import { Search, TriangleAlert } from "lucide-react";
import { useEffect, useState } from "react";

import {
  api,
  type LogFilters,
  type LogLevel,
  type LogLine,
  type LogsPage,
  type ProjectSummary,
} from "../api";
import { OUTER_SIGN_IN_WORDS, useOuterSignInEnded } from "../outerSignIn";
import { BUTTON_PRIMARY, FIELD, FIELD_MONO, LABEL, LINK_BUTTON, SEG_BUTTON, SEG_GROUP } from "./ui/controlStyles";
import { StatusChip, type Status } from "./ui/StatusChip";

// The Logs page (ADR-034 slice 3): every kept log line says what happened, why, and what to do next.
// Every sentence was written by Agent Zaaheen's own templates; this page only lays them out and filters them.

const LEVELS: { value: LogLevel; label: string }[] = [
  { value: "info", label: "Everything" },
  { value: "warning", label: "Warnings and errors" },
  { value: "error", label: "Errors only" },
];
const DAYS: { value: number; label: string }[] = [
  { value: 1, label: "Today" },
  { value: 7, label: "Last 7 days" },
  { value: 30, label: "Last 30 days" },
];
// Each level has its own icon and word (design A2), never colour alone.
const LEVEL_LOOK: Record<LogLevel, { status: Status; word: string }> = {
  info: { status: "up", word: "Info" },
  warning: { status: "degraded", word: "Warning" },
  error: { status: "down", word: "Error" },
};
const TRACE = /^[0-9a-f]{32}$/;

type Load =
  | { state: "loading" }
  | { state: "ready"; data: LogsPage }
  | { state: "failed" };

// "25 Oct 13:05:09", in the viewer's own time zone.
export function logTime(iso: string | null): string {
  if (iso === null) return "time unknown";
  const at = new Date(iso);
  if (Number.isNaN(at.getTime())) return "time unknown";
  const day = at.toLocaleDateString("en-GB", {
    day: "numeric",
    month: "short",
  });
  const clock = at.toLocaleTimeString("en-GB", {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
  return `${day} ${clock}`;
}

interface Props {
  workspaces: ProjectSummary[];
}

export function LogsView({ workspaces }: Props) {
  const [filters, setFilters] = useState<LogFilters>({
    level: "warning",
    days: 1,
  });
  const [traceText, setTraceText] = useState("");
  const [load, setLoad] = useState<Load>({ state: "loading" });

  useEffect(() => {
    let live = true;
    api.logs(filters).then(
      (data) => {
        if (live) setLoad({ state: "ready", data });
      },
      () => {
        if (live) setLoad({ state: "failed" });
      },
    );
    return () => {
      live = false;
    };
  }, [filters]);

  function set(change: Partial<LogFilters>) {
    setLoad({ state: "loading" });
    setFilters((now) => ({ ...now, ...change }));
  }

  function followTrace(trace: string) {
    setTraceText(trace);
    set({ trace, days: 30, level: "info" });
  }

  const traceOk = traceText === "" || TRACE.test(traceText);

  return (
    <div className="flex flex-col gap-4">
      <div>
        <h1 className="text-[26px] leading-tight font-semibold tracking-[-0.015em] text-ink max-[860px]:text-[22px]">
          Logs
        </h1>
        <p className="mt-1 max-w-[80ch] text-[13px] text-muted">
          Everything Agent Zaaheen did, newest first, in plain English: what happened, why, and what to do next. Kept for 30
          days, with secrets and personal details removed.
        </p>
      </div>

      <div className="flex flex-wrap items-center gap-4">
        <div role="group" aria-label="Time range" className={SEG_GROUP}>
          {DAYS.map((d) => (
            <button
              key={d.value}
              type="button"
              aria-pressed={filters.days === d.value}
              onClick={() => {
                if (filters.days !== d.value) set({ days: d.value });
              }}
              className={SEG_BUTTON}
            >
              {d.label}
            </button>
          ))}
        </div>
        <div role="group" aria-label="Which lines" className={SEG_GROUP}>
          {LEVELS.map((l) => (
            <button
              key={l.value}
              type="button"
              aria-pressed={filters.level === l.value}
              onClick={() => {
                if (filters.level !== l.value) set({ level: l.value });
              }}
              className={SEG_BUTTON}
            >
              {l.label}
            </button>
          ))}
        </div>
      </div>

      <form
        className="flex flex-wrap items-start gap-4"
        onSubmit={(event) => {
          event.preventDefault();
          if (traceOk) set({ trace: traceText === "" ? undefined : traceText });
        }}
      >
        <div className="w-full sm:w-56">
          <label htmlFor="logs-project" className={LABEL}>
            Project
          </label>
          <select
            id="logs-project"
            value={filters.project ?? ""}
            onChange={(event) => {
              set({
                project: event.target.value === "" ? undefined : event.target.value,
              });
            }}
            className={`${FIELD} py-[7px]`}
          >
            <option value="">All projects</option>
            {workspaces.map((w) => (
              <option key={w.id} value={w.id}>
                {w.name}
              </option>
            ))}
          </select>
        </div>
        <div className="flex min-w-0 flex-1 basis-72 flex-col">
          <label htmlFor="logs-trace" className={LABEL}>
            Trace ID (from an error)
          </label>
          <div className="flex gap-2">
            <input
              id="logs-trace"
              value={traceText}
              onChange={(event) => {
                setTraceText(event.target.value.trim().toLowerCase());
              }}
              placeholder="32 letters and digits"
              aria-invalid={!traceOk}
              aria-describedby={traceOk ? undefined : "logs-trace-error"}
              className={`${FIELD_MONO} max-w-md py-[7px]`}
            />
            <button type="submit" disabled={!traceOk} className={BUTTON_PRIMARY}>
              <Search className="size-4" aria-hidden="true" />
              Find
            </button>
          </div>
          {!traceOk && (
            <p id="logs-trace-error" className="mt-1.5 inline-flex items-center gap-1.5 text-xs text-alert">
              <TriangleAlert className="size-3.5 shrink-0" aria-hidden="true" />
              A trace ID is 32 letters (a–f) and digits.
            </p>
          )}
          {filters.trace !== undefined && (
            <button
              type="button"
              onClick={() => {
                setTraceText("");
                set({ trace: undefined });
              }}
              className={`${LINK_BUTTON} mt-1.5 self-start text-xs`}
            >
              Clear the trace
            </button>
          )}
        </div>
      </form>

      <LogsBody load={load} onTrace={followTrace} />
    </div>
  );
}

const PANEL = "rounded-lg border border-line bg-panel shadow-panel";

function LogsBody({
  load,
  onTrace,
}: {
  load: Load;
  onTrace: (trace: string) => void;
}) {
  const outerEnded = useOuterSignInEnded();
  if (load.state === "loading") return <p className="text-[13px] text-muted">Loading…</p>;
  if (load.state === "failed") {
    return (
      <p role="alert" className="inline-flex items-center gap-1.5 text-[13px] text-alert">
        <TriangleAlert className="size-4 shrink-0" aria-hidden="true" />
        The logs could not be read. {outerEnded ? OUTER_SIGN_IN_WORDS : "Is the dashboard server running?"}
      </p>
    );
  }
  const { kept, lines, more, cut } = load.data;
  if (!kept) {
    return (
      <p className={`${PANEL} px-4 py-7 text-center text-[13px] text-muted`}>
        Logs are not kept yet. Start the dashboard with{" "}
        <code className="font-mono text-ink">--log-dir ~/AppData/Local/AgentZaaheen/logs</code> to keep them.
      </p>
    );
  }
  if (lines.length === 0) {
    return <p className={`${PANEL} px-4 py-7 text-center text-[13px] text-muted`}>Nothing matches these filters.</p>;
  }
  return (
    <div className="flex flex-col gap-3">
      {(more || cut) && (
        <p className="text-[13px] text-muted">
          {more && `Showing the newest ${String(lines.length)} lines; narrow the filters to see older ones.`}
          {more && cut && " "}
          {cut && "One day had so many lines that only its newest part was searched."}
        </p>
      )}
      <section aria-label="Log lines" className={PANEL}>
        <ol className="divide-y divide-line">
          {lines.map((line, index) => (
            <LogItem key={`${line.timestamp ?? ""}-${String(index)}`} line={line} onTrace={onTrace} />
          ))}
        </ol>
      </section>
    </div>
  );
}

function LogItem({
  line,
  onTrace,
}: {
  line: LogLine;
  onTrace: (trace: string) => void;
}) {
  const values = Object.entries(line.fields);
  const look = LEVEL_LOOK[line.level];
  return (
    <li className="grid grid-cols-1 items-baseline gap-1 px-4 py-[11px] min-[860px]:grid-cols-[132px_112px_minmax(0,1fr)] min-[860px]:gap-3.5">
      <time dateTime={line.timestamp ?? undefined} className="font-mono text-xs text-muted">
        {logTime(line.timestamp)}
      </time>
      <StatusChip status={look.status} label={look.word} />
      <div className="min-w-0">
        <p className="text-[13.5px] text-ink">{line.what ?? line.event}</p>
        {line.why !== null && <p className="mt-0.5 text-[13px] text-body">Why: {line.why}</p>}
        {line.next !== null && <p className="mt-0.5 text-[13px] text-body">Next: {line.next}</p>}
        <p className="mt-0.5 flex flex-wrap gap-x-1.5 font-mono text-xs text-muted">
          <code>{line.event}</code>
          {line.component !== null && <span>· {line.component}</span>}
        </p>
        {(values.length > 0 || line.trace_id !== null) && (
          <div className="mt-2 flex flex-wrap gap-1.5">
            {values.map(([key, value]) => (
              <span
                key={key}
                className="rounded border border-line px-[7px] py-px font-mono text-[11px] break-all text-body"
              >
                {key}: {String(value)}
              </span>
            ))}
            {line.trace_id !== null && (
              <button
                type="button"
                onClick={() => {
                  if (line.trace_id !== null) onTrace(line.trace_id);
                }}
                className="rounded border border-line-strong bg-brand-soft px-[7px] py-px font-mono text-[11px] text-brand-ink underline underline-offset-2 hover:text-brand-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand"
                aria-label={`Show every line of trace ${line.trace_id}`}
              >
                trace {line.trace_id.slice(0, 8)}…
              </button>
            )}
          </div>
        )}
      </div>
    </li>
  );
}
