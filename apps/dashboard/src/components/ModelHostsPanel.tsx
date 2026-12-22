// The tenant's model hosts on the Customize page (ADR-046 slices 1 and 4). Each host shows its label, the host's
// name (never its full address or a key), whether customer data may go there, what it is used for, which jobs
// it does, and what its last test found. From slice 4 the panel is where a customer sets their models up alone:
//
// - Add a host: fill in its address, model and key, press Test (only fixed words are sent), then Add host;
//   Windows Hello signs exactly those values. A new host is "Cloud: no customer data" until the owner says
//   otherwise. The key is sent once and never kept on the page.
// - Mark private: the owner alone, after a fresh test, with the attestation ticked and Windows Hello.
// - Move a job (chat, meaning, web search) to another host, with Windows Hello.
// - Remove a host that does no job; take a host's private trust away.
//
// Slice 6: the model map's levels 3 and 4 can be pointed at a host too (an unassigned one stays "did not run"),
// the OpenAI door can be added (always api.openai.com, a key and a price), and any host can carry the owner's
// price per million tokens, so the spend caps count it. A cloud model with no price is refused; levels 2 and 2b
// (the dashboard chat, which the caps do not count) take no paid host.
import { Cpu, FlaskConical, Globe, Lock, Plus, ScanFace, ShieldOff, Trash2, TriangleAlert } from "lucide-react";
import { useEffect, useId, useState } from "react";

import {
  ApiError,
  api,
  type HostDraftInput,
  type HostTest,
  type HostUse,
  type ModelHost,
  type ModelHosts,
  type ModelJob,
} from "../api";
import { ago } from "../format";
import { notDone } from "../outerSignIn";
import { PASSKEY_PROBLEM, PasskeyProblem, withPasskeyIfNeeded } from "../passkey";
import {
  BADGE,
  BUTTON,
  BUTTON_GHOST,
  BUTTON_PRIMARY,
  FIELD,
  FIELD_MONO,
  LABEL,
  MODE_CHIP,
  NOTE_ALERT,
  NOTE_PLAIN,
} from "./ui/controlStyles";
import { Panel } from "./ui/Panel";
import { TechDetails } from "./ui/SlickCard";
import { StateTag } from "./ui/StateTag";

const USE: Record<HostUse, string> = { chat: "Chat", embed: "Meaning", search: "Web search" };
// Each job by its plain name; the model map's own names ("Level 2"...) only in a host's Details.
const JOB: Record<ModelJob, string> = {
  level2: "Chat model",
  level2b: "Drafting model",
  embed: "Meaning model (search in your documents)",
  search: "Web search",
  level3: "Deep thinking model",
  level4: "Hardest jobs model",
};
const JOB_TECH: Record<ModelJob, string> = {
  level2: "Level 2",
  level2b: "Level 2b",
  embed: "embed",
  search: "search",
  level3: "Level 3",
  level4: "Level 4",
};
// The jobs this page can move, and what a host must be used for to take each.
const MOVABLE: readonly [ModelJob, HostUse][] = [
  ["level2", "chat"],
  ["level2b", "chat"],
  ["level3", "chat"],
  ["level4", "chat"],
  ["embed", "embed"],
  ["search", "search"],
];

/** A host that costs money per call: a cloud door, or any host with the owner's price. */
export function paid(host: ModelHost): boolean {
  return host.kind === "anthropic" || host.kind === "openai_cloud" || (host.price_in_usd ?? null) !== null;
}

/** Whether ``host`` may take ``job`` as far as money goes (the server decides again; slice 6). */
export function fitsJob(job: ModelJob, host: ModelHost): boolean {
  if (job === "level2" || job === "level2b") return !paid(host); // the caps do not count the dashboard chat
  if (job === "level3" || job === "level4") return (host.price_in_usd ?? null) !== null || host.data_allowed;
  return true;
}

/** The owner's price as the card shows it, or null when the host costs nothing per call. */
export function priceWords(host: ModelHost): string | null {
  const priceIn = host.price_in_usd ?? null;
  const priceOut = host.price_out_usd ?? null;
  if (priceIn === null || priceOut === null) return null;
  return `Costs USD ${priceIn} in and ${priceOut} out per million tokens.`;
}
const KIND: Record<ModelHost["kind"], string> = {
  openai_compatible: "OpenAI-compatible",
  anthropic: "Anthropic",
  openai_cloud: "OpenAI",
  searxng: "SearXNG",
};
const AUTH: Record<HostDraftInput["auth"], string> = {
  none: "No key",
  bearer: "Key",
  bearer_access: "Key + Cloudflare Access",
};
export const ATTESTATION = "I run or control this machine and its logs; customer data may be sent to it";

const WARNING: Record<string, string> = {
  "model_host.warn_context_small": "Its context is under 16,384 tokens: long questions may be cut.",
  "model_host.warn_context_not_measured": "Its context length could not be measured.",
  "model_host.warn_models_not_listed": "It does not list its models.",
  "model_host.warn_ollama_window": "Ollama's own default window can cut prompts: set OLLAMA_CONTEXT_LENGTH.",
  "model_host.warn_drifted": "It answered with a different model than last time.",
};
const VERDICT: Record<string, string> = {
  "model_host.passed": "passed",
  "model_host.refused_address": "its address is not allowed",
  "model_host.refused_redirect": "it tried to send us elsewhere",
  "model_host.refused_auth": "it refused the key",
  "model_host.refused_unavailable": "it could not be reached",
  "model_host.refused_status": "it answered with an error",
  "model_host.refused_bad_answer": "its answer was not in the expected shape",
  "model_host.refused_small_context": "its context is under 8,192 tokens",
  "model_host.refused_embed_size": "its meanings are longer than 2,000 numbers",
  "model_host.refused_kind": "this kind of host is not tested here",
};
const PROBLEM: Record<string, string> = {
  "model_hosts.not_allowed": "Your role can't make this change.",
  "model_hosts.passkey_failed": "Windows Hello did not confirm, so nothing changed.",
  "model_hosts.bad_label": "The label is lower-case letters, digits, dots and dashes, like office-gpu.",
  "model_hosts.bad_kind": "That kind of host can't be added here yet.",
  "model_hosts.bad_address": "The address is a scheme, a host and a port only, like http://ollama:11434.",
  "model_hosts.bad_model": "Give the model's name as the host knows it (1 to 200 characters).",
  "model_hosts.bad_uses": "Pick what the host is used for (a search engine only searches).",
  "model_hosts.bad_auth": "The key fields don't match the chosen key type.",
  "model_hosts.bad_key": "That key or token doesn't look right. Copy it again.",
  "model_hosts.no_vault": "Set up the vault's master key first, so the key can be locked away.",
  "model_hosts.label_taken": "Another host already has that label.",
  "model_hosts.needs_test": "Test it first (a test counts for 10 minutes, or an hour to mark it private).",
  "model_hosts.rate_limited": "Five tests in ten minutes is the most. Wait a few minutes and try again.",
  "model_hosts.unknown_host": "That host is no longer there. Reload the page.",
  "model_hosts.already_private": "That host is already private.",
  "model_hosts.not_private": "That host is not private.",
  "model_hosts.known_cloud": "That is a public cloud model API: it can never be marked private.",
  "model_hosts.needs_attestation": "Tick the box to say you run or control this machine.",
  "model_hosts.still_assigned": "Move its jobs to another host first.",
  "model_hosts.bad_job": "That job can't be moved here.",
  "model_hosts.wrong_use": "That host is not used for this job.",
  "model_hosts.already_assigned": "That host already does this job.",
  "model_hosts.bad_price": "Give both prices in USD per million tokens, each above 0 and at most 1,000.",
  "model_hosts.needs_price": "A cloud model needs its price per million tokens, so the spend caps can count it.",
  "model_hosts.paid_chat": "The chat and drafting models are not counted by the spend caps, so a paid host can't do them.",
  "model_hosts.store_unavailable": "The database did not answer. Try again in a moment.",
};

function explain(failure: unknown): string {
  if (failure instanceof PasskeyProblem) return PASSKEY_PROBLEM[failure.reason];
  const code = failure instanceof ApiError ? failure.code : null;
  const known = code !== null ? PROBLEM[code] : undefined;
  return known ?? notDone(code);
}

/** The meaning model changed (ADR-046 slice 5): how far the documents are read again. */
export function rereadingWords(done: number, total: number): string {
  return (
    `Re-reading ${done.toLocaleString("en")} of ${total.toLocaleString("en")} passages for the new meaning ` +
    "model. Until it is done, search uses words plus the passages already read again."
  );
}

function verdictWords(verdict: string | null): string {
  return verdict === null ? "not tested" : (VERDICT[verdict] ?? "did not pass");
}

function lastTest(host: ModelHost): string {
  if (host.tested_at === null) return "Not tested yet.";
  const found = [
    host.context_tokens === null ? null : `${host.context_tokens.toLocaleString("en")} tokens of context`,
    host.embed_dims === null ? null : `meanings of ${host.embed_dims} numbers`,
  ].filter((part) => part !== null);
  const passed = host.verdict === "model_host.passed" ? "passed" : "did not pass";
  return `Last tested ${ago(host.tested_at)}: ${passed}${found.length > 0 ? `, ${found.join(", ")}` : ""}.`;
}

interface CardProps {
  host: ModelHost;
  canSign: boolean;
  busy: boolean;
  onRetest: () => void;
  onTrust: (attested: boolean) => void;
  onDistrust: () => void;
  onRemove: () => void;
}

function HostCard({ host, canSign, busy, onRetest, onTrust, onDistrust, onRemove }: CardProps) {
  const [trusting, setTrusting] = useState(false);
  const [attested, setAttested] = useState(false);
  const boxId = useId();
  const canTrust = host.trust === "cloud" && !host.known_cloud && host.kind !== "searxng";
  return (
    <li className="flex flex-col gap-1.5 px-4 py-3">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-mono text-[13px] font-medium text-ink">{host.label}</span>
        <span className="ml-auto">
          {host.trust === "private" ? (
            <StateTag tone="ok" icon={Lock}>
              Your model host (private)
            </StateTag>
          ) : (
            <StateTag tone="plain" icon={Globe}>
              Cloud: no customer data
            </StateTag>
          )}
        </span>
      </div>
      <div className="flex flex-wrap items-center gap-1.5">
        {host.uses.map((use) => (
          <span key={use} className={BADGE}>
            {USE[use]}
          </span>
        ))}
      </div>
      <p className="text-[13px] text-body">
        {host.jobs.length > 0 ? `Does: ${host.jobs.map((job) => JOB[job]).join(", ")}.` : "Does no job yet."}{" "}
        <span className="text-muted">{lastTest(host)}</span>
      </p>
      {priceWords(host) !== null && <p className="text-[12.5px] text-muted">{priceWords(host)}</p>}
      {host.warnings.map((warning) => (
        <p key={warning} className="inline-flex items-start gap-1.5 text-[12.5px] text-body">
          <TriangleAlert className="mt-0.5 size-3.5 shrink-0 text-warn" aria-hidden="true" />
          {WARNING[warning] ?? "Its last test gave a warning."}
        </p>
      ))}
      {host.trust === "private" && !host.data_allowed && (
        <p className="text-[12.5px] text-muted">
          No customer data goes to it until it passes a test again (a passed test counts for 7 days).
        </p>
      )}
      <div className="mt-1 flex flex-wrap items-center gap-2">
        {host.kind !== "anthropic" && (
          <button type="button" className={BUTTON_GHOST} disabled={busy} onClick={onRetest}>
            <FlaskConical className="size-3.5" aria-hidden="true" />
            Test again
          </button>
        )}
        {canTrust && canSign && !trusting && (
          <button
            type="button"
            className={BUTTON_GHOST}
            disabled={busy}
            onClick={() => {
              setTrusting(true);
            }}
          >
            <Lock className="size-3.5" aria-hidden="true" />
            Mark private
          </button>
        )}
        {host.trust === "private" && (
          <button type="button" className={BUTTON_GHOST} disabled={busy} onClick={onDistrust}>
            <ShieldOff className="size-3.5" aria-hidden="true" />
            Stop trusting
          </button>
        )}
        <button
          type="button"
          className={BUTTON_GHOST}
          disabled={busy || host.jobs.length > 0}
          title={host.jobs.length > 0 ? "Move its jobs to another host first" : undefined}
          onClick={onRemove}
        >
          <Trash2 className="size-3.5" aria-hidden="true" />
          Remove
        </button>
      </div>
      <TechDetails>
        <p>Kind: {KIND[host.kind]}</p>
        <p>Host: {host.host}</p>
        {host.jobs.length > 0 && <p>Jobs: {host.jobs.map((job) => JOB_TECH[job]).join(", ")}</p>}
        {host.verdict !== null && <p>Last test: {host.verdict}</p>}
      </TechDetails>
      {trusting && (
        <div className={`${NOTE_PLAIN} mt-1 flex flex-col gap-2`}>
          <p>
            Only the owner can mark a host private. Customer data (short passages from folders set to "Your model
            host (private)", and emails) may then be sent to it.
          </p>
          <label htmlFor={boxId} className="inline-flex items-start gap-2">
            <input
              id={boxId}
              type="checkbox"
              checked={attested}
              onChange={(event) => {
                setAttested(event.target.checked);
              }}
              className="mt-0.5"
            />
            <span>{ATTESTATION}</span>
          </label>
          <div className="flex gap-2">
            <button
              type="button"
              className={BUTTON_PRIMARY}
              disabled={busy || !attested}
              onClick={() => {
                onTrust(attested);
              }}
            >
              <ScanFace className="size-4" aria-hidden="true" />
              Mark private with Windows Hello
            </button>
            <button
              type="button"
              className={BUTTON}
              onClick={() => {
                setTrusting(false);
                setAttested(false);
              }}
            >
              Cancel
            </button>
          </div>
        </div>
      )}
    </li>
  );
}

interface JobsProps {
  hosts: ModelHost[];
  busy: boolean;
  onMove: (job: ModelJob, label: string) => void;
}

function AssignJobs({ hosts, busy, onMove }: JobsProps) {
  const id = useId();
  return (
    <div className="flex flex-col gap-2 border-t border-line px-4 py-3">
      <p className="text-[13px] font-medium text-ink">Which host does each job</p>
      <div className="grid grid-cols-[repeat(auto-fill,minmax(13rem,1fr))] gap-3">
        {MOVABLE.map(([job, use]) => {
          const current = hosts.find((host) => host.jobs.includes(job));
          const fit = hosts.filter(
            (host) => host.uses.includes(use) && host.verdict === "model_host.passed" && fitsJob(job, host),
          );
          return (
            <label key={job} htmlFor={`${id}-${job}`} className="flex flex-col">
              <span className={LABEL}>{JOB[job]}</span>
              <select
                id={`${id}-${job}`}
                className={FIELD}
                value={current?.label ?? ""}
                disabled={busy}
                onChange={(event) => {
                  if (event.target.value !== "") onMove(job, event.target.value);
                }}
              >
                {current === undefined && <option value="">No host</option>}
                {current !== undefined && !fit.includes(current) && (
                  <option value={current.label}>{current.label}</option>
                )}
                {fit.map((host) => (
                  <option key={host.label} value={host.label}>
                    {host.label}
                  </option>
                ))}
              </select>
            </label>
          );
        })}
      </div>
      <p className="text-[12.5px] text-muted">
        Only a host used for the job whose last test passed is offered. Moving a job is confirmed with Windows
        Hello; the chat uses the new host after the dashboard restarts. The deep thinking and hardest jobs models
        use the new host at once; with no host, a run that asks for them does not run (nothing answers in its
        place). A cloud host there needs a price, and the chat and drafting models take no paid host.
      </p>
    </div>
  );
}

const EMPTY: HostDraftInput = {
  label: "",
  kind: "openai_compatible",
  base_url: "",
  upstream_model: "",
  uses: ["chat"],
  auth: "none",
};

const KIND_CHIP: Record<HostDraftInput["kind"], string> = {
  openai_compatible: "Model (llama.cpp, vLLM, Ollama, LM Studio)",
  openai_cloud: "OpenAI (paid, cloud)",
  searxng: "Search (SearXNG)",
};

/** What the Add form sends: the OpenAI door has a fixed address, chat only and a key; a search engine searches. */
export function cleanDraft(draft: HostDraftInput): HostDraftInput {
  const door = draft.kind === "openai_cloud";
  const auth = door ? "bearer" : draft.auth;
  const keep: HostDraftInput = {
    label: draft.label.trim(),
    kind: draft.kind,
    base_url: door ? "" : draft.base_url.trim(),
    upstream_model: draft.kind === "searxng" ? "" : draft.upstream_model.trim(),
    uses: draft.kind === "searxng" ? ["search"] : door ? ["chat"] : draft.uses,
    auth,
  };
  if (auth !== "none") keep.api_key = (draft.api_key ?? "").trim();
  if (auth === "bearer_access") {
    keep.access_id = (draft.access_id ?? "").trim();
    keep.access_secret = (draft.access_secret ?? "").trim();
  }
  const priceIn = (draft.price_in ?? "").trim();
  const priceOut = (draft.price_out ?? "").trim();
  if (draft.kind !== "searxng" && (priceIn !== "" || priceOut !== "")) {
    keep.price_in = priceIn;
    keep.price_out = priceOut;
  }
  return keep;
}

interface AddProps {
  busy: boolean;
  canSign: boolean;
  onTest: (draft: HostDraftInput) => Promise<HostTest | null>;
  onAdd: (draft: HostDraftInput) => Promise<boolean>;
  onClose: () => void;
}

function AddHost({ busy, canSign, onTest, onAdd, onClose }: AddProps) {
  const [draft, setDraft] = useState<HostDraftInput>(EMPTY);
  const [tested, setTested] = useState<{ values: string; result: HostTest } | null>(null);
  const id = useId();
  const values = JSON.stringify(cleanDraft(draft));
  const result = tested !== null && tested.values === values ? tested.result : null;
  const auth = cleanDraft(draft).auth; // the OpenAI door always carries a key
  const set = (change: Partial<HostDraftInput>) => {
    setDraft({ ...draft, ...change });
  };
  const toggleUse = (use: HostUse) => {
    set({ uses: draft.uses.includes(use) ? draft.uses.filter((u) => u !== use) : [...draft.uses, use] });
  };
  return (
    <div className="flex flex-col gap-3 border-t border-line px-4 py-3">
      <p className="text-[13px] font-medium text-ink">Add a model host</p>
      <div className="flex flex-wrap gap-2" role="group" aria-label="Kind">
        {(["openai_compatible", "openai_cloud", "searxng"] as const).map((kind) => (
          <button
            key={kind}
            type="button"
            className={MODE_CHIP}
            aria-pressed={draft.kind === kind}
            onClick={() => {
              set({ kind });
            }}
          >
            {KIND_CHIP[kind]}
          </button>
        ))}
      </div>
      <div className="grid grid-cols-[repeat(auto-fill,minmax(15rem,1fr))] gap-3">
        <label htmlFor={`${id}-label`} className="flex flex-col">
          <span className={LABEL}>Label</span>
          <input
            id={`${id}-label`}
            className={FIELD_MONO}
            value={draft.label}
            placeholder="office-gpu"
            onChange={(event) => {
              set({ label: event.target.value });
            }}
          />
        </label>
        {draft.kind !== "openai_cloud" && (
          <label htmlFor={`${id}-url`} className="flex flex-col">
            <span className={LABEL}>Address (scheme, host and port)</span>
            <input
              id={`${id}-url`}
              className={FIELD_MONO}
              value={draft.base_url}
              placeholder="http://ollama:11434"
              onChange={(event) => {
                set({ base_url: event.target.value });
              }}
            />
          </label>
        )}
        {draft.kind !== "searxng" && (
          <label htmlFor={`${id}-model`} className="flex flex-col">
            <span className={LABEL}>Model name, as the host knows it</span>
            <input
              id={`${id}-model`}
              className={FIELD_MONO}
              value={draft.upstream_model}
              placeholder={draft.kind === "openai_cloud" ? "gpt-4o-mini" : "qwen3:8b"}
              list={`${id}-models`}
              onChange={(event) => {
                set({ upstream_model: event.target.value });
              }}
            />
            <datalist id={`${id}-models`}>
              {(tested?.result.models ?? []).map((name) => (
                <option key={name} value={name} />
              ))}
            </datalist>
          </label>
        )}
        {draft.kind !== "searxng" && (
          <>
            <label htmlFor={`${id}-price-in`} className="flex flex-col">
              <span className={LABEL}>Price in, USD per million tokens</span>
              <input
                id={`${id}-price-in`}
                inputMode="decimal"
                className={FIELD_MONO}
                value={draft.price_in ?? ""}
                placeholder={draft.kind === "openai_cloud" ? "needed" : "none: it costs nothing"}
                onChange={(event) => {
                  set({ price_in: event.target.value });
                }}
              />
            </label>
            <label htmlFor={`${id}-price-out`} className="flex flex-col">
              <span className={LABEL}>Price out, USD per million tokens</span>
              <input
                id={`${id}-price-out`}
                inputMode="decimal"
                className={FIELD_MONO}
                value={draft.price_out ?? ""}
                placeholder={draft.kind === "openai_cloud" ? "needed" : "none: it costs nothing"}
                onChange={(event) => {
                  set({ price_out: event.target.value });
                }}
              />
            </label>
          </>
        )}
      </div>
      {draft.kind === "openai_compatible" && (
        <div className="flex flex-wrap gap-2" role="group" aria-label="Used for">
          {(["chat", "embed", "search"] as const).map((use) => (
            <button
              key={use}
              type="button"
              className={MODE_CHIP}
              aria-pressed={draft.uses.includes(use)}
              onClick={() => {
                toggleUse(use);
              }}
            >
              {USE[use]}
            </button>
          ))}
        </div>
      )}
      {draft.kind !== "openai_cloud" && (
        <div className="flex flex-wrap gap-2" role="group" aria-label="Key type">
          {(["none", "bearer", "bearer_access"] as const).map((choice) => (
            <button
              key={choice}
              type="button"
              className={MODE_CHIP}
              aria-pressed={draft.auth === choice}
              onClick={() => {
                set({ auth: choice });
              }}
            >
              {AUTH[choice]}
            </button>
          ))}
        </div>
      )}
      {auth !== "none" && (
        <div className="grid grid-cols-[repeat(auto-fill,minmax(15rem,1fr))] gap-3">
          <label htmlFor={`${id}-key`} className="flex flex-col">
            <span className={LABEL}>Key</span>
            <input
              id={`${id}-key`}
              type="password"
              autoComplete="off"
              spellCheck={false}
              className={FIELD_MONO}
              value={draft.api_key ?? ""}
              onChange={(event) => {
                set({ api_key: event.target.value });
              }}
            />
          </label>
          {auth === "bearer_access" && (
            <>
              <label htmlFor={`${id}-access-id`} className="flex flex-col">
                <span className={LABEL}>Cloudflare Access Client ID</span>
                <input
                  id={`${id}-access-id`}
                  type="password"
                  autoComplete="off"
                  spellCheck={false}
                  className={FIELD_MONO}
                  value={draft.access_id ?? ""}
                  onChange={(event) => {
                    set({ access_id: event.target.value });
                  }}
                />
              </label>
              <label htmlFor={`${id}-access-secret`} className="flex flex-col">
                <span className={LABEL}>Cloudflare Access Client Secret</span>
                <input
                  id={`${id}-access-secret`}
                  type="password"
                  autoComplete="off"
                  spellCheck={false}
                  className={FIELD_MONO}
                  value={draft.access_secret ?? ""}
                  onChange={(event) => {
                    set({ access_secret: event.target.value });
                  }}
                />
              </label>
            </>
          )}
        </div>
      )}
      {result !== null && (
        <div className={result.passed ? NOTE_PLAIN : NOTE_ALERT} role="status">
          <p>
            Test: {verdictWords(result.verdict)}
            {result.passed ? "" : ` (at the ${result.stage} step${result.code === null ? "" : `, ${result.code}`})`}.
            {result.context_tokens !== null && ` ${result.context_tokens.toLocaleString("en")} tokens of context.`}
            {result.models.length > 0 && ` It lists ${result.models.length} model(s).`}
          </p>
          {result.warnings.map((warning) => (
            <p key={warning}>{WARNING[warning] ?? "The test gave a warning."}</p>
          ))}
        </div>
      )}
      <div className="flex flex-wrap gap-2">
        <button
          type="button"
          className={BUTTON}
          disabled={busy}
          onClick={() => {
            const clean = cleanDraft(draft);
            void onTest(clean).then((found) => {
              if (found !== null) setTested({ values: JSON.stringify(clean), result: found });
            });
          }}
        >
          <FlaskConical className="size-4" aria-hidden="true" />
          Test
        </button>
        <button
          type="button"
          className={BUTTON_PRIMARY}
          disabled={busy || !canSign || result === null || !result.passed}
          onClick={() => {
            void onAdd(cleanDraft(draft)).then((done) => {
              if (done) {
                setDraft(EMPTY); // the key never stays on the page
                setTested(null);
                onClose();
              }
            });
          }}
        >
          <ScanFace className="size-4" aria-hidden="true" />
          Add host
        </button>
        <button type="button" className={BUTTON} onClick={onClose}>
          Cancel
        </button>
      </div>
      <p className="text-[12.5px] text-muted">
        The test sends only fixed words, never customer data. A new host is "Cloud: no customer data" until the owner
        marks it private. A paid cloud model (OpenAI, or any public model API) needs its price, so the monthly spend
        caps can count it.
        {canSign ? "" : " Set up your passkey first: adding a host is confirmed with Windows Hello."}
      </p>
    </div>
  );
}

export function ModelHostsPanel({ canSign = false }: { canSign?: boolean }) {
  const [found, setFound] = useState<ModelHosts | null | "failed">(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);

  useEffect(() => {
    let live = true;
    api.modelHosts().then(
      (answer) => {
        if (live) setFound(answer);
      },
      () => {
        if (live) setFound("failed");
      },
    );
    return () => {
      live = false;
    };
  }, []);

  async function change(call: () => Promise<ModelHosts>): Promise<boolean> {
    setBusy(true);
    setProblem(null);
    try {
      setFound(await call());
      return true;
    } catch (failure) {
      setProblem(explain(failure));
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function test(call: () => Promise<HostTest>): Promise<HostTest | null> {
    setBusy(true);
    setProblem(null);
    try {
      return await call();
    } catch (failure) {
      setProblem(explain(failure));
      return null;
    } finally {
      setBusy(false);
    }
  }

  const hosts = typeof found === "object" && found !== null ? found.hosts : [];
  return (
    <Panel
      title={
        <span className="inline-flex items-center gap-2">
          <Cpu className="size-4 text-muted" aria-hidden="true" />
          Models
        </span>
      }
      actions={
        typeof found === "object" && found !== null && found.switches && !adding ? (
          <button
            type="button"
            className={`${BUTTON_GHOST} ml-auto`}
            onClick={() => {
              setAdding(true);
            }}
          >
            <Plus className="size-3.5" aria-hidden="true" />
            Add host
          </button>
        ) : undefined
      }
      bodyClassName=""
    >
      {problem !== null && (
        <p className={`${NOTE_ALERT} mx-4 mt-3`} role="alert">
          {problem}
        </p>
      )}
      {found === null ? (
        <p className="px-4 py-3 text-[13px] text-muted">Loading the model hosts…</p>
      ) : found === "failed" ? (
        <p className="px-4 py-3 text-[13px] text-muted">The model hosts could not be loaded. Reload the page to try again.</p>
      ) : !found.switches ? (
        <p className="px-4 py-3 text-[13px] text-muted">
          Model hosts are kept in the database: start the dashboard with --switches to see them.
        </p>
      ) : (
        <>
          {found.rereading != null && (
            <p className={`${NOTE_PLAIN} mx-4 mt-3`} role="status">
              {rereadingWords(found.rereading.done, found.rereading.total)}
            </p>
          )}
          {hosts.length === 0 ? (
            <p className="px-4 py-3 text-[13px] text-muted">No model connected: answers by search only.</p>
          ) : (
            <ul className="divide-y divide-line">
              {hosts.map((host) => (
                <HostCard
                  key={host.label}
                  host={host}
                  canSign={canSign}
                  busy={busy}
                  onRetest={() => {
                    void test(() => api.retestModelHost(host.label)).then((result) => {
                      if (result !== null) void change(() => api.modelHosts());
                    });
                  }}
                  onTrust={(attested) => {
                    void change(() =>
                      withPasskeyIfNeeded(
                        () => api.trustModelHost(host.label, attested),
                        () => api.trustModelHostOptions(host.label, attested),
                        (credential) => api.trustModelHost(host.label, attested, credential),
                      ),
                    );
                  }}
                  onDistrust={() => {
                    void change(() => api.distrustModelHost(host.label));
                  }}
                  onRemove={() => {
                    void change(() => api.removeModelHost(host.label));
                  }}
                />
              ))}
            </ul>
          )}
          {hosts.length > 0 && (
            <AssignJobs
              hosts={hosts}
              busy={busy || !canSign}
              onMove={(job, label) => {
                void change(() =>
                  withPasskeyIfNeeded(
                    () => api.moveModelJob(job, label),
                    () => api.moveModelJobOptions(job, label),
                    (credential) => api.moveModelJob(job, label, credential),
                  ),
                );
              }}
            />
          )}
          {adding && (
            <AddHost
              busy={busy}
              canSign={canSign}
              onTest={(draft) => test(() => api.testModelHost(draft))}
              onAdd={(draft) =>
                change(() =>
                  withPasskeyIfNeeded(
                    () => api.addModelHost(draft),
                    () => api.addModelHostOptions(draft),
                    (credential) => api.addModelHost(draft, credential),
                  ),
                )
              }
              onClose={() => {
                setAdding(false);
              }}
            />
          )}
        </>
      )}
    </Panel>
  );
}
