// The API contract, checked on arrival (Rulebook §4: zod at the API boundary).
// Mirrors src/agentzaaheen/core/api/views.py. Anything that does not match is refused.
import { z } from "zod";

import { OUTER_SIGN_IN_ENDED } from "./outerSignIn";

const code = z.string().regex(/^[a-z0-9_]+(\.[a-z0-9_]+)*$/);
const slug = z.string().regex(/^[a-z0-9][a-z0-9-]{0,39}$/);
const time = z.iso.datetime({ offset: true });

export const Value = z.discriminatedUnion("kind", [
  z.strictObject({ kind: z.literal("money"), minor: z.int(), currency: z.string().regex(/^[A-Z]{3}$/) }),
  z.strictObject({ kind: z.literal("count"), value: z.int().nonnegative() }),
  z.strictObject({ kind: z.literal("percent"), basis_points: z.int().min(0).max(10_000) }),
  z.strictObject({ kind: z.literal("unknown"), reason: code }),
]);
export type Value = z.infer<typeof Value>;

export const Freshness = z.enum(["fresh", "stale", "alert", "never"]);
export type Freshness = z.infer<typeof Freshness>;

export const Tone = z.enum(["ok", "info", "warn", "alert"]);
export type Tone = z.infer<typeof Tone>;

export const Metric = z.strictObject({ label: z.string(), value: Value, detail: z.string().nullable() });
export type Metric = z.infer<typeof Metric>;

// colours: sent only when false: a line to look at that is no open alert and never turns the project's colour.
export const Entry = z.strictObject({ text: z.string(), tone: Tone, at: time.nullable(), colours: z.boolean().optional() });
export type Entry = z.infer<typeof Entry>;

// The UI enforces the same two card rules as the API (PRD F1.7), so a stale
// number can never be shown even if a future server forgets to check.
export const Card = z
  .strictObject({
    id: slug,
    title: z.string(),
    source: z.string(),
    freshness: Freshness,
    last_success_at: time.nullable(),
    sample: z.boolean(),
    connected: z.boolean().default(true), // false: offered, never connected (F21)
    metrics: z.array(Metric),
    entries: z.array(Entry),
  })
  .superRefine((card, ctx) => {
    if (card.freshness !== "fresh" && card.metrics.some((m) => m.value.kind !== "unknown")) {
      ctx.addIssue({ code: "custom", message: `card ${card.id} is ${card.freshness}: numbers must be unknown` });
    }
    if (card.freshness === "never" && card.last_success_at !== null) {
      ctx.addIssue({ code: "custom", message: `card ${card.id} never synced but has a last success time` });
    }
  });
export type Card = z.infer<typeof Card>;

export const Health = z.enum(["ok", "warn", "alert", "unknown"]);
export type Health = z.infer<typeof Health>;

export const ProjectSummary = z.strictObject({
  id: slug,
  name: z.string(),
  summary: z.string(),
  health: Health,
  escalations: z.int().nonnegative(),
  sample: z.boolean(),
  // True only while one of its cards is real (not sample) and fresh right now (F21).
  live: z.boolean(),
});
export type ProjectSummary = z.infer<typeof ProjectSummary>;

export const ProjectDetail = z.strictObject({ project: ProjectSummary, cards: z.array(Card) });
export type ProjectDetail = z.infer<typeof ProjectDetail>;

export const ModelChoice = z.strictObject({
  id: slug,
  label: z.string(),
  where: z.enum(["local", "cloud"]),
  available: z.boolean(),
  default: z.boolean(),
  note: z.string(),
  // A cloud model the chat can set up (V1-REVIEW item 7): whose it is, and what it still needs before it
  // answers (its key in the vault, the notice that questions and facts go to that company accepted).
  provider: z.enum(["anthropic", "openai"]).nullable(),
  needs_key: z.boolean(),
  needs_notice: z.boolean(),
});
export type ModelChoice = z.infer<typeof ModelChoice>;

// Exactly one default model, and it is local (ADR-023).
export const ModelList = z.strictObject({ models: z.array(ModelChoice) }).refine(
  ({ models }) => {
    const defaults = models.filter((m) => m.default);
    return defaults.length === 1 && defaults[0]?.where === "local";
  },
  { error: "there must be exactly one default model, and it must be local" },
);

// A question the chat asks before it acts (ADR-SEC-019): what would happen, in the server's own words. Only the
// person's own click answers it (Deny / Allow once / Always allow); nothing the model writes can.
export const ChatAsk = z.strictObject({
  ask_id: z.uuid(),
  kind: z.string().min(1).max(64),
  says: z.string().min(1).max(600),
  may_always: z.boolean(),
  once_needs_passkey: z.boolean(),
  expires_at: time,
  // The exact text the action would keep, shown word for word before Allow (the chat's email reply draft, ADR-SEC-002
  // amendment e). Plain text only, never markup; null: none.
  quote: z.string().max(8000).nullish(),
});
export type ChatAsk = z.infer<typeof ChatAsk>;

// An action that ran at once under a standing "Always allow", and what it said.
export const ChatDone = z.strictObject({
  kind: z.string().min(1).max(64),
  says: z.string().min(1).max(300),
  result: z.string().min(1).max(300),
});
export type ChatDone = z.infer<typeof ChatDone>;

// A card that opens one of our screens (ADR-SEC-021): the Connect screen for one service in one project. It changes
// nothing, so nothing is asked; the key or sign-in is entered on that screen, never in the chat.
export const ChatOpen = z.strictObject({
  kind: z.string().min(1).max(64),
  says: z.string().min(1).max(600),
  screen: z.literal("connect"),
  project: slug,
  connector: z.string().regex(/^[a-z][a-z0-9_-]{0,63}$/),
});
export type ChatOpen = z.infer<typeof ChatOpen>;

export const ChatAnswer = z.strictObject({
  model_id: slug,
  answer: z.string().min(1).max(4000),
  from_sample: z.boolean(),
  used: z.array(z.string().min(1).max(120)).max(8),
  asks: z.array(ChatAsk).max(3).default([]),
  done: z.array(ChatDone).max(3).default([]),
  opens: z.array(ChatOpen).max(3).default([]),
});
export type ChatAnswer = z.infer<typeof ChatAnswer>;

// The conversation a chat shows when opened (F19 slice 3). Mirrors ChatThreadOut in api/views.py.
export const ChatTurn = z.strictObject({
  question: z.string().min(1).max(2000),
  answer: z.string().min(1).max(4000),
  model_id: z.string().min(1).max(64),
  from_sample: z.boolean(),
  at: time,
});
export type ChatTurn = z.infer<typeof ChatTurn>;
export const ChatThread = z.strictObject({ kept: z.boolean(), turns: z.array(ChatTurn).max(50) });
export type ChatThread = z.infer<typeof ChatThread>;
const ChatEnded = z.strictObject({ ended: z.boolean() });
const ChatStopped = z.strictObject({ stopped: z.int().nonnegative() });

// The Customize page (F06). Mirrors src/agentzaaheen/core/api/registry.py.
const item = z.string().regex(/^[a-z0-9]+(-[a-z0-9]+)*$/);
const fingerprint = z.string().regex(/^[0-9a-f]{64}$/);

export const Level = z.enum(["read", "draft", "act", "forbidden"]);
export type Level = z.infer<typeof Level>;

export const Use = z.enum(["live", "failed", "needs_key"]);
export type Use = z.infer<typeof Use>;

// How an item stands (ADR-030): on, switched off, changed since approved (so off), or view only (outside bundle).
export const ItemState = z.enum(["on", "off", "changed", "view_only"]);
export type ItemState = z.infer<typeof ItemState>;

export const ConnectorItem = z.strictObject({
  id: item,
  name: z.string(),
  category: z.string(),
  description: z.string(),
  version: z.string(),
  level: Level,
  hosts: z.array(z.string()),
  endpoints: z.array(z.string()),
  key_slots: z.array(z.string()),
  fingerprint,
  uses: z.array(z.strictObject({ project_id: slug, status: Use })),
  state: ItemState,
});
export type ConnectorItem = z.infer<typeof ConnectorItem>;

export const SkillItem = z.strictObject({
  id: item,
  // Its name in plain words from its SKILL.md; null: the page makes one from the id.
  title: z.string().nullable(),
  description: z.string(),
  invocation: z.enum(["auto", "manual"]),
  requires: z.array(item),
  missing: z.array(item),
  fingerprint,
  state: ItemState,
});
export type SkillItem = z.infer<typeof SkillItem>;

export const PluginItem = z.strictObject({
  id: item,
  description: z.string(),
  version: z.string().nullable(),
  layout: z.enum(["claude", "codex", "cursor"]),
  skills: z.int().nonnegative(),
  connectors: z.int().nonnegative(),
  commands: z.int().nonnegative(),
  agents: z.int().nonnegative(),
  hooks: z.boolean(),
  fingerprint,
  state: ItemState,
});
export type PluginItem = z.infer<typeof PluginItem>;

export const Kind = z.enum(["connector", "skill", "plugin"]);
export type Kind = z.infer<typeof Kind>;

export const SwitchRequest = z.strictObject({
  id: z.uuid(),
  kind: Kind,
  item_id: item,
  requested_at: time,
  stale: z.boolean(),
});
export type SwitchRequest = z.infer<typeof SwitchRequest>;

// ``switches``: the server has a database, so on/off can be changed (otherwise the page is read-only).
export const RegistryPage = z.strictObject({
  connectors: z.array(ConnectorItem),
  skills: z.array(SkillItem),
  plugins: z.array(PluginItem),
  problems: z.array(z.strictObject({ kind: Kind, path: z.string(), message: z.string() })),
  switches: z.boolean(),
  requests: z.array(SwitchRequest),
});
export type RegistryPage = z.infer<typeof RegistryPage>;

// The Agents tab (ADR-039, F17 slice 3). Mirrors src/agentzaaheen/core/api/agents.py. Money is in US cents.
export const RoleChoice = z.strictObject({
  id: item,
  title: z.string(),
  mission: z.string(),
  permission: z.enum(["read", "draft", "act"]),
  tools: z.array(z.string()).max(20), // what its job card names (F15); only these can ever be used
  // When it usually works, from its job card ("last": after the others; "asked": only when asked).
  starts: z.enum(["daily", "last", "asked"]).optional(),
});
export type RoleChoice = z.infer<typeof RoleChoice>;

// A custom MCP tool given to an agent (F20 slice 3b-1b). `live`: its server is still approved as when it was
// given; otherwise it no longer counts and must be given again. Tool names are the server's own words.
export const GivenTool = z.strictObject({
  server_id: z.uuid(),
  server: z.string().nullable(),
  tool: z.string(),
  level: z.enum(["read", "act"]),
  live: z.boolean(),
});
export type GivenTool = z.infer<typeof GivenTool>;

export const ToolChoice = z.strictObject({
  server_id: z.uuid(),
  server: z.string(),
  tool: z.string(),
  description: z.string(),
  level: z.enum(["read", "act"]),
  fingerprint: z.string().regex(/^[0-9a-f]{64}$/),
  gate_name: z.string().nullable(),
});
export type ToolChoice = z.infer<typeof ToolChoice>;
export interface Giving {
  server_id: string;
  tool: string;
  fingerprint: string;
}

// A newer copy of an agent's role, and what taking it changes (always the person's passkey).
export const RoleUpdate = z.strictObject({
  version: z.string().regex(/^[0-9a-f]{64}$/),
  adds: z.array(z.string()),
  drops: z.array(z.string()),
  permission: z.enum(["read", "draft", "act"]),
  permission_before: z.enum(["read", "draft", "act"]),
});
export type RoleUpdate = z.infer<typeof RoleUpdate>;

export const AgentOut = z.strictObject({
  id: z.uuid(),
  role_id: item,
  title: z.string(),
  enabled: z.boolean(),
  model: z.string(),
  cap_minor: z.int().nonnegative().nullable(),
  spent_minor: z.int().nonnegative(),
  newer_version: z.boolean(),
  role_update: RoleUpdate.nullable().optional(),
  tools: z.array(GivenTool),
  // The job card asks for a stronger model than the one the agent runs on (said by the server).
  model_warning: z.string().nullable().optional(),
});
export type AgentOut = z.infer<typeof AgentOut>;

export const WorkspaceAgents = z.strictObject({
  enabled: z.boolean(),
  cap_minor: z.int().nonnegative().nullable(),
  spent_minor: z.int().nonnegative(),
  agents: z.array(AgentOut),
  switches: z.boolean(),
});
export type WorkspaceAgents = z.infer<typeof WorkspaceAgents>;

// Asking an agent (F20 3b-2b/3c): its newest runs, each with its answers. Every answer was written by a
// model from outside text: shown as plain text, its sources as plain links, marked untrusted.
export const AgentAnswer = z.strictObject({
  title: z.string(),
  body: z.string(),
  sources: z.array(z.string()),
  untrusted: z.boolean(),
});
export type AgentAnswer = z.infer<typeof AgentAnswer>;
export const AgentRun = z.strictObject({
  run_id: z.uuid(),
  started_at: time,
  outcome: z.string(),
  code: z.string().nullable(),
  answers: z.array(AgentAnswer),
});
export type AgentRun = z.infer<typeof AgentRun>;
export const AgentAnswers = z.strictObject({ working: z.boolean(), runs: z.array(AgentRun) });
export type AgentAnswers = z.infer<typeof AgentAnswers>;
const Asked = z.strictObject({ verdict: z.literal("ask.started"), task_id: z.uuid().nullable() });

// Tasks given to an agent (Agents tab revamp, 12 Dec): kept, then worked in the background one at a time.
// A task's words are the person's own; its answers were written by a model (plain text, untrusted).
export const TaskState = z.enum(["queued", "running", "finished", "failed"]);
export type TaskState = z.infer<typeof TaskState>;
export const AgentTask = z.strictObject({
  task_id: z.uuid(),
  task: z.string(),
  state: TaskState,
  asked_at: time,
  started_at: time.nullable(),
  finished_at: time.nullable(),
  outcome: z.string().nullable(),
  code: z.string().nullable(),
  seen: z.boolean(),
  answers: z.array(AgentAnswer),
});
export type AgentTask = z.infer<typeof AgentTask>;
export const AgentTasks = z.strictObject({ connected: z.boolean(), tasks: z.array(AgentTask) });
export type AgentTasks = z.infer<typeof AgentTasks>;
// Each agent's newest task, for its card's small status (an agent with none is idle and left out).
export const AgentStatus = z.strictObject({
  agent_id: z.uuid(),
  state: TaskState,
  finished_at: time.nullable(),
  seen: z.boolean(),
});
export type AgentStatus = z.infer<typeof AgentStatus>;
const AgentStatuses = z.strictObject({ agents: z.array(AgentStatus) });
// Agent chains (ADR-049 slice b, F22): an ordered list of 2-5 agents of one project and a standing task for
// step 1; when a step's task finishes, the next agent's task is queued. Names and tasks are the person's own
// words: shown as plain text only. Mirrors the chains routes in src/agentzaaheen/core/api/.
export const ChainStep = z.strictObject({ agent_id: z.uuid(), title: z.string() });
export type ChainStep = z.infer<typeof ChainStep>;
export const ChainRun = z.strictObject({
  state: z.enum(["running", "finished", "stopped"]),
  step: z.int().positive(),
  at: time,
});
export type ChainRun = z.infer<typeof ChainRun>;
// A chain's own schedule (ADR-049 slice c): a local time "HH:MM" and its weekdays (as the settings name them),
// Monday first, in the tenant's time zone (`zone` on the list, the settings' zone).
const ChainDay = z.enum(["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]);
export const ChainSchedule = z.strictObject({ time: z.string(), days: z.array(ChainDay) });
export type ChainSchedule = z.infer<typeof ChainSchedule>;
// When a single agent starts by itself (migration 0077): at most one per agent, with its standing task in the owner's
// words (plain text only). Off, it is kept but does not start. Mirrors core/api/agent_schedules.py.
export const AgentSchedule = z.strictObject({
  agent_id: z.uuid(),
  time: z.string(),
  days: z.array(ChainDay),
  task: z.string(),
  on: z.boolean(),
});
export type AgentSchedule = z.infer<typeof AgentSchedule>;
export type AgentScheduleIn = Omit<AgentSchedule, "agent_id">;
export const AgentSchedulesOut = z.strictObject({
  connected: z.boolean(),
  schedules: z.array(AgentSchedule),
  zone: z.string().nullable(),
  may_change: z.boolean(), // an admin's or the owner's
});
export type AgentSchedulesOut = z.infer<typeof AgentSchedulesOut>;
// A project set up with one approval (migration 0078): the brief and documents a person approved, or null, and what
// the person asking may do. Mirrors core/api/project_setup.py.
export const SetupOut = z.strictObject({
  connected: z.boolean(),
  approved: z
    .strictObject({
      brief: z.string(),
      documents: z.array(z.string()),
      planned: z.array(z.string()).optional(),
      unclear: z.array(z.string()).optional(),
      set_at: time,
    })
    .nullable(),
  may_approve: z.boolean(),
  may_board: z.boolean(), // the owner's alone
  claude_key: z.boolean(), // the Board works with one
  zone: z.string().nullable(),
  // When something already starts by itself on this install (times only; empty for someone who may not see every
  // project), this project's own latest start, the free times to suggest (use from the front), and the roles with
  // nothing connected here for them to work on.
  taken: z.array(ChainSchedule),
  latest_here: z.string().nullable(),
  free: z.array(z.string()),
  unserved: z.array(z.strictObject({ role_id: item, needs: z.enum(["mailbox", "payments"]) })),
});
export type SetupOut = z.infer<typeof SetupOut>;
export interface ProjectSetupIn {
  brief: string;
  documents: string[];
  // What may not work, one thing each; left out when there is none. Agents read them marked untrusted.
  planned?: string[];
  unclear?: string[];
  agents: { role_id: string; schedule: AgentScheduleIn | null }[];
  cap_minor: number;
  board: boolean;
}
// The Board reviewer's note on a chain run's last step (ADR-049 slice d). It advises only: the owner or an admin
// accepts the result or sets it aside. `summary` and `points` are a model's words: plain text only. `reason` is
// our own plain words for `skipped` (a "review.*" code), set exactly when there is no verdict.
export const ReviewOut = z.strictObject({
  verdict: z.enum(["ready", "needs_changes", "do_not_use"]).nullable(),
  summary: z.string().nullable(),
  points: z.array(z.string()).max(5),
  skipped: z.string().nullable(),
  reason: z.string().nullable(),
  model: z.string().nullable(),
  cost_usd: z.string(),
  at: time,
  // "sent_back": the Board sent it back for fixes (ADR-051 slice 2). Only the Board does that, never a person.
  // "fixed": after both fixes the Board wrote the final version of a single agent's result itself.
  decision: z.enum(["accepted", "set_aside", "sent_back", "fixed"]).nullable(),
  decided_by: z.string().nullable(),
  decided_at: time.nullable(),
  // ADR-051: the Board (Claude, on the owner's key) accepted it or sent it back by itself, and why. Older servers leave both out.
  decided_by_board: z.boolean().default(false),
  board_reason: z.string().nullable().default(null),
});
export type ReviewOut = z.infer<typeof ReviewOut>;
export type ChainDecision = Exclude<NonNullable<ReviewOut["decision"]>, "sent_back" | "fixed">; // what a person may decide
export const ChainOut = z.strictObject({
  id: z.uuid(),
  name: z.string(),
  task: z.string(),
  steps: z.array(ChainStep),
  state: z.enum(["on", "paused"]),
  last_run: ChainRun.nullable(),
  schedule: ChainSchedule.nullable(),
  // The review of its last finished run, or null before one.
  last_review: ReviewOut.nullable(),
});
export type ChainOut = z.infer<typeof ChainOut>;
export const ChainsOut = z.strictObject({
  connected: z.boolean(),
  chains: z.array(ChainOut),
  zone: z.string().nullable(),
  // What the person may do here, by their role: Run now, Pause, and every signed change (New chain, Edit,
  // Resume, Remove, the schedule). The page shows only those buttons; the server checks each again.
  may_run: z.boolean(),
  may_pause: z.boolean(),
  may_change: z.boolean(),
});
export type ChainsOut = z.infer<typeof ChainsOut>;
// A chain as the person writes it: `steps` are agent ids in order (2-5, each once).
export interface ChainIn {
  name: string;
  task: string;
  steps: string[];
}
export type ChainChange = "create" | "edit" | "resume" | "remove" | "schedule";
const ChainStarted = z.strictObject({ verdict: z.literal("chain.started"), task_id: z.uuid().nullable() });
// The Proposals tab's "Chain results" (ADR-049 slice d): finished chain runs, newest first (at most 20), each with
// its last step's answers (a model's words: plain text only), its review and the decision on it. `undecided` is
// how many wait for an owner's or admin's decision (Home's Action required counts it).
const ChainAnswers = z.array(z.strictObject({ title: z.string(), body: z.string() }));
// A result of the same run the Board sent back: its answers, and the review saying what to change.
export const EarlierRound = z.strictObject({ round: z.int().positive(), answers: ChainAnswers, review: ReviewOut });
export type EarlierRound = z.infer<typeof EarlierRound>;
// The Board's own version of a single agent's result (model words: plain text only). `finished` false: it was cut
// off and is never tried again; `reason`: why a person decides, if one does; `is_final`: accepting means this one.
export const OwnVersion = z.strictObject({
  title: z.string().nullable(),
  body: z.string().nullable(),
  finished: z.boolean(),
  refused: z.string().nullable(),
  reason: z.string().nullable(),
  is_final: z.boolean(),
  read_outside: z.boolean(), // made from outside text (web pages, tools): untrusted when reused
});
export type OwnVersion = z.infer<typeof OwnVersion>;
export const ChainResult = z.strictObject({
  id: z.uuid(), // the review's id: what a decision names
  // "agent": a single agent's scheduled result (no chain; `chain_name` is the agent's name, `task` the owner's words).
  kind: z.enum(["chain", "agent"]).default("chain"),
  chain_id: z.uuid().nullable(),
  agent_id: z.uuid().nullable().default(null),
  task: z.string().nullable().default(null),
  own_version: OwnVersion.nullable().default(null),
  chain_name: z.string(),
  chain_run: z.uuid(),
  answers: ChainAnswers,
  tainted: z.boolean(), // it may hold customer words
  // A step read outside text (the web): reuse it with care. Null for results from before this was kept.
  untrusted: z.boolean().nullable().default(null),
  review: ReviewOut,
  // One run is one result: this is its newest round (2 or 3 once the Board sent it back), with the rounds
  // before it, newest first. Older servers leave both out.
  round: z.int().positive().default(1),
  earlier: z.array(EarlierRound).default([]),
});
export type ChainResult = z.infer<typeof ChainResult>;
export const ChainResults = z.strictObject({
  connected: z.boolean(),
  undecided: z.int().nonnegative(),
  results: z.array(ChainResult),
});
export type ChainResults = z.infer<typeof ChainResults>;
// Publishing an accepted result as a GitHub pull request (ADR-SEC-024): the project's publisher (never its key), what
// this person may do, and the newest publications. `protection` "unknown" means it could not be checked, never "yes".
export const Protection = z.enum(["pull_request", "some_rules", "none", "unknown"]);
export type Protection = z.infer<typeof Protection>;
export const Publisher = z.strictObject({
  connected: z.boolean(), // false: disconnected, its key deleted
  repo: z.string(),
  folder: z.string(),
  public: z.boolean(),
  base: z.string(),
  protection: Protection,
  checked_at: time,
  connected_at: time,
  key_ends: time.nullable(),
});
export type Publisher = z.infer<typeof Publisher>;
export const Publication = z.strictObject({
  id: z.uuid(),
  review_id: z.uuid(),
  state: z.enum(["approved", "sending", "opened", "failed", "maybe"]),
  code: code.nullable(),
  says: z.string(),
  repo: z.string(),
  public: z.boolean(),
  path: z.string(),
  // Built by the server from its own row; the page follows a link to GitHub and nowhere else.
  pull_url: z.string().regex(/^https:\/\/github\.com\/[A-Za-z0-9-]+\/[A-Za-z0-9_.-]+\/pull\/\d+$/).nullable(),
  approved_at: time,
  finished_at: time.nullable(),
  branch: z.string(), // our own branch: what to look for on GitHub
  may_close: z.boolean(), // not clear for long enough that an owner or admin may close it
});
export type Publication = z.infer<typeof Publication>;
export const PublishingPage = z.strictObject({
  available: z.boolean(),
  publisher: Publisher.nullable(),
  may_connect: z.boolean(),
  may_disconnect: z.boolean(),
  may_publish: z.boolean(),
  publications: z.array(Publication),
});
export type PublishingPage = z.infer<typeof PublishingPage>;
// Exactly the file one result would become, where it would go and every link in it. Its text is a model's: plain
// text only. `digest` names all of it: the passkey signs exactly that, and the server refuses if anything changed.
export const PublishFile = z.strictObject({
  title: z.string(),
  text: z.string(),
  path: z.string(),
  repo: z.string(),
  public: z.boolean(),
  base: z.string(),
  protection: Protection,
  links: z.array(z.string()), // every https link
  names: z.array(z.string()), // bare names some sites link by themselves: a help, not a complete list
  outside_text: z.boolean(),
  left_out: z.array(z.string()), // what of the accepted result is not in the file, in the server's own words
  still_in: z.array(z.string()), // source numbers still in the file, with the words around each: a model's text
  digest: z.string(),
});
export type PublishFile = z.infer<typeof PublishFile>;
const PublishPreview = z.strictObject({
  ready: z.boolean(),
  file: PublishFile.nullable(),
  code: code.nullable(),
  says: z.string().nullable(),
});
export type PublishPreview = z.infer<typeof PublishPreview>;
const PublishOptions = z.strictObject({
  ready: z.boolean(),
  options: z.record(z.string(), z.unknown()).nullable(),
  code: code.nullable(),
  says: z.string().nullable(),
});
export const Published = z.strictObject({
  code,
  says: z.string(),
  pull_url: z.string().nullable(),
  publishing: PublishingPage,
});
export type Published = z.infer<typeof Published>;
const PublicationsChecked = z.strictObject({ says: z.string(), publishing: PublishingPage });
export interface PublisherInput {
  repo: string;
  folder: string;
  key: string;
}
// A project's "Board approvals" switch (ADR-051 slice 1): when on, the Board accepts a chain result by itself
// only when code says it may (reviewer Ready with no points, no customer data, every check passed), or sends one
// that needs changes back to its agent (twice at most), at most `daily_cap` decisions a day (`accepted_today`
// counts both). `kinds`: each kind of work the Board can decide, and whether it may here. Switching on, a higher
// limit or a kind put back is the owner's, with a passkey; an owner or admin does the opposite with one click.
// `week` is this week's measure: who closed what, and what still waits.
export const BoardApprovals = z.strictObject({
  on: z.boolean(),
  daily_cap: z.int().nonnegative(),
  accepted_today: z.int().nonnegative(),
  claude_key: z.boolean(),
  may_switch_on: z.boolean(),
  may_switch_off: z.boolean(),
  may_raise_cap: z.boolean(),
  may_lower_cap: z.boolean(),
  kinds: z.array(z.strictObject({ kind: z.string(), on: z.boolean() })),
  may_put_kind_back: z.boolean(),
  may_take_kind_off: z.boolean(),
  changed_at: time.nullable(),
  week: z.strictObject({
    since: z.string(),
    by_board: z.int().nonnegative(),
    by_people: z.int().nonnegative(),
    waiting: z.int().nonnegative(),
    share_without_person: z.number().min(0).max(1).nullable(),
    email_replies_by_people: z.int().nonnegative(),
  }),
});
export type BoardApprovals = z.infer<typeof BoardApprovals>;
// What a person changes; anything left out stays as it is.
export interface BoardSwitch {
  on?: boolean;
  daily_cap?: number;
  kinds?: Record<string, boolean>;
}

// The bell: ended tasks not seen yet, in every workspace this person may see. `task` is its first words.
export const Notification = z.strictObject({
  workspace: slug,
  workspace_name: z.string(),
  agent_id: z.uuid(),
  agent_title: z.string(),
  task_id: z.uuid(),
  task: z.string(),
  state: z.enum(["finished", "failed"]),
  finished_at: time,
});
export type Notification = z.infer<typeof Notification>;
export const Notifications = z.strictObject({ connected: z.boolean(), items: z.array(Notification) });
export type Notifications = z.infer<typeof Notifications>;
const Seen = z.strictObject({ marked: z.int().nonnegative() });

// What agents proposed (F20 3b-2a/3c). `arguments` were written by an agent: shown as plain text only.
// `reached` (sent or failed): "yes" it reached the server, "maybe" it went out then failed, "no" it never left.
export const Proposal = z.strictObject({
  id: z.uuid(),
  run_id: z.uuid(),
  tool: z.string(),
  server: z.string().nullable(),
  server_tool: z.string().nullable(),
  arguments: z.record(z.string(), z.unknown()),
  status: z.enum(["proposed", "approved", "sent", "failed", "rejected", "expired"]),
  held: z.boolean(),
  tainted: z.boolean(),
  approved_at: time.nullable(),
  finished_at: time.nullable(),
  outcome: z.string().nullable(),
  created_at: time.nullable(),
  reached: z.enum(["yes", "maybe", "no"]).nullable(),
  // Who made it (Proposals tab): the run's agent, its id or a built-in job's name; null if the run is gone.
  agent: z.string().nullish(),
});
export type Proposal = z.infer<typeof Proposal>;
export const Proposals = z.strictObject({ proposals: z.array(Proposal) });
export const Decided = z.strictObject({
  verdict: z.string(),
  outcome: z.string().nullable(),
  proposals: z.array(Proposal),
});
export type Decided = z.infer<typeof Decided>;

// Email drafts (ADR-045 E4): replies agents drafted or a person wrote, for an owner or admin to approve and send
// (ADR-SEC-002). Everyone gets the count; owners and admins also get each draft with the email it answers. The
// email is an outsider's words and the draft a model's: both shown as plain text only (no markup, no links, no
// images). Reading sends nothing.
export const EmailShown = z.strictObject({
  id: z.uuid(),
  received_at: time,
  sender: z.string(),
  subject: z.string(),
  body: z.string().nullable(),
  attachments: z.number().int().nonnegative(),
  mail_class: z.string().nullable(),
  category: z.string().nullable(),
  rule_ids: z.array(z.string()),
  // Its mailbox: a reply can be sent only from a mailbox with a live sender (ADR-SEC-002).
  connector: z.string(),
  // It came to a shared mailbox (ADR-SEC-020): a reply would go from that one (ADR-SEC-002 amendment b).
  shared: z.boolean(),
});
export const EmailDraft = z.strictObject({
  id: z.uuid(),
  created_at: time.nullable(),
  to: z.string(),
  body: z.string(),
  edited_by: z.string().nullable(),
  // A person wrote it themselves on the Email tab (ADR-SEC-002 amendment d): their actor ref; null: an agent drafted it.
  written_by: z.string().nullable(),
  // "chat": the chat wrote it for that person, after their own Allow once (ADR-SEC-002 amendment e); writer_name is
  // that person's display name, for the "Written by the chat for <person>" badge.
  via: z.literal("chat").nullish(),
  writer_name: z.string().nullish(),
  tainted: z.boolean(),
  held: z.boolean(),
  leak_hits: z.array(z.string()),
  email: EmailShown.nullable(),
});
export type EmailDraft = z.infer<typeof EmailDraft>;
// Home's Action required (V1 review, item 2): how many emails wait for a person in a workspace. One definition,
// the morning report's: L3 or L4, no reply approved or sent, not marked dealt with or not important. Only those
// received in the last 7 days (the server's HOME_WAITING_WINDOW, the Email tab's window too). Counts only.
export const EmailsWaiting = z.strictObject({
  waiting: z.number().int().nonnegative(),
  severe: z.number().int().nonnegative(),
});
export type EmailsWaiting = z.infer<typeof EmailsWaiting>;
// The Email tab's "Needs you" list (12 Dec): the emails of the last 7 days still waiting for a person, one row per
// repeat group, severe first. Sender and subject are a customer's words: shown as plain text only. ``why`` is our
// own plain words for why it was flagged; ``open_url`` (built by the server from the stored message id, never a
// stored link) opens it in Gmail or Outlook (outlook.live.com for a personal Microsoft account); ``mailbox`` is the
// connected mailbox's address it opens in. Owners and admins read the rows; everyone gets today's counts. An email
// of a shared mailbox (ADR-SEC-020) has ``shared`` true and ``mailbox`` that shared address; ``shared_reply`` is true
// when a reply can go from that shared mailbox now (ADR-SEC-002 amendment b), else reply from Outlook. ``reply_ready``
// is true when a reply to it could be sent now (its mailbox has a live sender; a shared one's: ``shared_reply``), so
// "Write a reply" is offered (ADR-SEC-002 amendment d).
export const NeedsYouRow = z.strictObject({
  id: z.uuid(),
  mail_class: z.enum(["L3", "L4"]),
  received_at: time,
  sender: z.string(),
  subject: z.string(),
  why: z.array(z.string()),
  repeats: z.int().positive(),
  provider: z.string().nullable(),
  open_url: z
    .string()
    .regex(/^https:\/\/(mail\.google\.com|outlook\.office365\.com|outlook\.live\.com)\//)
    .nullable(),
  mailbox: z.string().nullable(),
  shared: z.boolean(),
  shared_reply: z.boolean(),
  reply_ready: z.boolean(),
  // ADR-050 slice 1: an active lesson of this project matches this email, so it is *likely* not important; ``count``
  // is how many emails like it were marked. Only a hint: the class never changes and nothing is marked by itself.
  suggestion: z
    .strictObject({ lesson_id: z.uuid(), count: z.int().nonnegative() })
    .nullable()
    .default(null),
});
export type NeedsYouRow = z.infer<typeof NeedsYouRow>;

// What the agents learned (ADR-050). Slice 1: a lesson is a pattern in the "Not important" marks, worded by a fixed
// template (never a model). A candidate waits in Proposals for an owner or admin; an active one only *suggests* on
// Needs you. Slice 2: lessons for agents and for the chat's email replies, from edited or turned-down drafts, the
// Board reviewer's points on chain results, or a person's own words ("Teach your agents"); an active one is read by
// the agent it is for before it works. Sender domain, list id, draft text and reviewer points are someone else's
// words: shown as plain text, apart from the sentence.
// Read with z.object (not strict) so a field the server adds later does not blank the list; slice 2's fields have
// defaults so a server still on slice 1 keeps working.
export const LessonStatus = z.enum(["candidate", "active", "set_aside", "off"]);
export type LessonStatus = z.infer<typeof LessonStatus>;
// "email.not_important" (slice 1), "draft.edited", "draft.rejected", "chain.review", "person.taught" (slice 2).
export const EMAIL_LESSON = "email.not_important";
export const Lesson = z.object({
  id: z.uuid(),
  kind: z.string(),
  text: z.string(),
  status: LessonStatus,
  trust: z.enum(["trusted", "untrusted"]),
  evidence: z.int().nonnegative(), // clicks (a group mark or a Mark all is one click), or corrections for work
  days: z.int().nonnegative(),
  emails: z.int().nonnegative(),
  used: z.int().nonnegative(),
  helped: z.int().nonnegative(),
  contradicted: z.int().nonnegative(),
  retire_suggested: z.boolean(),
  category: z.string().nullable(), // email lessons only
  rule_ids: z.array(z.string()).nullable(), // email lessons only
  sender_domain: z.string().nullable(),
  list_id: z.string().nullable(),
  proposed_at: time,
  decided_by: z.string().nullable(),
  decided_at: time.nullable(),
  // Who it is for: "role:<role id>" or "task:email_reply"; null for email lessons. The label is the plain name.
  applies_to: z.string().nullable().default(null),
  applies_label: z.string().nullable().default(null),
  runs: z.int().nonnegative().default(0), // how many runs were given it
});
export type Lesson = z.infer<typeof Lesson>;
// One "who" a lesson can be for: this project's agent roles, and "Email replies (chat)".
export const LessonRole = z.object({ applies_to: z.string(), label: z.string() });
export type LessonRole = z.infer<typeof LessonRole>;
export const Lessons = z.object({
  may_decide: z.boolean(),
  may_teach: z.boolean().default(false), // owners and admins: "Teach your agents"
  roles: z.array(LessonRole).default([]),
  lessons: z.array(Lesson),
});
export type Lessons = z.infer<typeof Lessons>;
// One correction behind a work lesson: an edited draft (before → after), a turned-down draft (in ``before``), or a
// Board reviewer's points and verdict. Every text is someone else's words, capped at 1,000 characters: plain text.
export const LessonWork = z.object({
  kind: z.enum(["edit", "reject", "review"]),
  at: time,
  by: z.string().nullable(),
  before: z.string().nullable(),
  after: z.string().nullable(),
  points: z.array(z.string()).default([]),
  verdict: z.string().nullable(),
});
export type LessonWork = z.infer<typeof LessonWork>;
// One item behind a lesson: a marked email (``body_gone``: its text was blanked after 30 days; sender and subject
// stay), or a work item (``work`` set, the email fields null).
export const LessonEvidenceItem = z.object({
  message_id: z.string().nullable(),
  received_at: time.nullable(),
  sender: z.string().nullable(),
  subject: z.string().nullable(),
  marked_at: time.nullable(),
  body_gone: z.boolean().default(false),
  work: LessonWork.nullable().default(null),
});
export type LessonEvidenceItem = z.infer<typeof LessonEvidenceItem>;
const LessonEvidence = z.object({ items: z.array(LessonEvidenceItem) });
const LessonDeleted = z.object({ deleted: z.literal(true) });
const LessonDismissed = z.object({ dismissed: z.literal(true) });
// A downloaded file: its bytes and the name the server gave it.
export interface Download {
  blob: Blob;
  filename: string;
}
// An Outlook connection's shared mailboxes (ADR-SEC-020): the team's own addresses, each with when it was last
// checked or, in plain words, what went wrong. Owners and admins read them; only the owner adds or removes one,
// with Windows Hello. ``opted_in`` is false until Outlook was connected with "Also read shared mailboxes".
export const SharedMailbox = z.strictObject({
  address: z.string(),
  // Its own display name from Microsoft (e.g. "Help Desk"), or null when not known: someone else's words, shown
  // as plain text only.
  display_name: z.string().nullable(),
  added_at: time,
  last_checked_at: time.nullable(),
  problem: z.string().nullable(),
});
export type SharedMailbox = z.infer<typeof SharedMailbox>;
export const SharedConnection = z.strictObject({
  connector: z.string(),
  address: z.string().nullable(),
  opted_in: z.boolean(),
  live: z.boolean(),
  mailboxes: z.array(SharedMailbox),
  // Replies can go from these shared mailboxes (ADR-SEC-002 amendment b): a live sender added with "Also reply
  // from shared mailboxes".
  replies: z.boolean(),
});
export type SharedConnection = z.infer<typeof SharedConnection>;
export const SharedMailboxes = z.strictObject({
  may_read: z.boolean(),
  may_change: z.boolean(),
  limit: z.int().positive(),
  connections: z.array(SharedConnection),
});
export type SharedMailboxes = z.infer<typeof SharedMailboxes>;
export const SharedResult = z.strictObject({
  done: z.boolean(),
  code: z.string(),
  says: z.string(),
  page: SharedMailboxes,
});
export type SharedResult = z.infer<typeof SharedResult>;
export interface SharedChange {
  connector: string;
  address: string;
}
// Mark all as Not important (19 Dec): what a press would take off the list now, for the confirm words. Emails, repeats
// each counted; `as_of` is the moment the list was read: send it back as `before`, so later emails are never swept.
export const AllWaiting = z.strictObject({
  as_of: time,
  total: z.int().nonnegative(),
  recent: z.int().nonnegative(), // within the list's window
  older: z.int().nonnegative(),
  severe: z.int().nonnegative(),
  limit: z.int().positive(), // at most this many a press, the oldest first
});
export type AllWaiting = z.infer<typeof AllWaiting>;
export const NeedsYou = z.strictObject({
  may_read: z.boolean(),
  may_mark: z.boolean(),
  may_write: z.boolean(), // owners and admins: write a reply themselves (ADR-SEC-002 amendment d)
  window_days: z.int().positive(),
  waiting_today: z.int().nonnegative(),
  severe_today: z.int().nonnegative(),
  total: z.int().nonnegative(),
  rows: z.array(NeedsYouRow),
  marked: z.int().nonnegative(),
  unmarked: z.int().nonnegative(),
  // The moment of this mark (after a mark that took something): Undo names it to take back only this click.
  marked_at: time.nullable(),
  may_mark_all: z.boolean(), // owners and admins, with their passkey
  all_waiting: AllWaiting.nullable(),
});
export type NeedsYou = z.infer<typeof NeedsYou>;
// What a Mark all press did: how many, its moment (Undo names it), and how many still wait up to it (over the cap).
export const MarkedAll = z.strictObject({
  page: NeedsYou,
  marked: z.int().nonnegative(),
  marked_at: time.nullable(),
  remaining: z.int().nonnegative(),
});
export type MarkedAll = z.infer<typeof MarkedAll>;
export type EmailMark = "dealt_with" | "not_important";
// The "Marked" list (Undo, 13 Dec): the emails of the same window a person marked, one row per repeat group, the
// latest marked first. Unmarking a row takes back the whole group's marks: it waits for a person again.
export const MarkedRow = z.strictObject({
  id: z.uuid(),
  mail_class: z.enum(["L3", "L4"]),
  received_at: time,
  sender: z.string(),
  subject: z.string(),
  mark: z.enum(["dealt_with", "not_important"]),
  marked_by: z.string(),
  marked_at: time,
  repeats: z.int().positive(),
  // A reply can be written to a marked email too (ADR-SEC-002 amendment d, 19 Dec): ``mailbox`` is the shared
  // mailbox it came to (``shared``), and ``reply_ready`` says a reply to it could be sent now.
  mailbox: z.string().nullable(),
  shared: z.boolean(),
  reply_ready: z.boolean(),
});
export type MarkedRow = z.infer<typeof MarkedRow>;
export const Marked = z.strictObject({
  may_read: z.boolean(),
  may_mark: z.boolean(),
  may_write: z.boolean(),
  window_days: z.int().positive(),
  total: z.int().nonnegative(),
  rows: z.array(MarkedRow),
});
export type Marked = z.infer<typeof Marked>;
// "Recent emails" (19 Dec): every stored email of the last days, one row each, the newest first, waiting or not,
// so an owner or admin can write a reply to any of them. ``mail_class`` is null when not classified yet; ``mark``
// when someone marked it. Senders and subjects are a customer's words: plain text only.
export const RecentRow = z.strictObject({
  id: z.uuid(),
  mail_class: z.enum(["L0", "L1", "L2", "L3", "L4"]).nullable(),
  received_at: time,
  sender: z.string(),
  subject: z.string(),
  mark: z.enum(["dealt_with", "not_important"]).nullable(),
  provider: z.string().nullable(),
  open_url: z
    .string()
    .regex(/^https:\/\/(mail\.google\.com|outlook\.office365\.com|outlook\.live\.com)\//)
    .nullable(),
  mailbox: z.string().nullable(),
  shared: z.boolean(),
  shared_reply: z.boolean(),
  reply_ready: z.boolean(),
});
export type RecentRow = z.infer<typeof RecentRow>;
export const Recent = z.strictObject({
  may_read: z.boolean(),
  may_write: z.boolean(),
  window_days: z.int().positive(),
  total: z.int().nonnegative(),
  rows: z.array(RecentRow),
});
export type Recent = z.infer<typeof Recent>;
export const EmailDrafts = z.strictObject({
  waiting: z.number().int().nonnegative(),
  may_read: z.boolean(),
  sending: z.string(),
  drafts: z.array(EmailDraft),
  // Whether the customer-name check is set up (white label G24); null when only the count is told.
  name_check: z.boolean().nullish(),
  // Where the name list stands for replies (8 Dec 2026): "ready", "confirmed_none" (since no_names_at), or held:
  // "off", "empty" (no names and the owner has not confirmed there are none), "unreadable".
  names: z.string().nullish(),
  no_names_at: time.nullish(),
});
export type EmailDrafts = z.infer<typeof EmailDrafts>;
const DraftStepped = z.strictObject({ verdict: z.string(), detail: z.string().nullable(), page: EmailDrafts });
// Approve and send (ADR-SEC-002, E5): which mailboxes can send (a live sender), and the newest sends with their
// state and plain words. References and codes only: never an address or a word of the reply.
export const EmailSend = z.strictObject({
  action_id: z.uuid(),
  connector: z.string(),
  email_id: z.uuid(),
  state: z.string(),
  reached: z.string().nullable(),
  code: z.string().nullable(),
  says: z.string(),
  approved_at: time,
  finished_at: time.nullable(),
});
export type EmailSend = z.infer<typeof EmailSend>;
export const EmailSends = z.strictObject({
  may_read: z.boolean(),
  senders: z.record(z.string(), z.boolean()),
  sends: z.array(EmailSend),
  // Which live senders may reply from shared mailboxes (ADR-SEC-002 amendment b).
  shared_senders: z.record(z.string(), z.boolean()),
});
export type EmailSends = z.infer<typeof EmailSends>;
// Either Windows Hello options for exactly this reply, or why it cannot be sent now (plain words).
const SendOptions = z.strictObject({
  ready: z.boolean(),
  options: z.record(z.string(), z.unknown()).nullable(),
  code: z.string().nullable(),
  says: z.string().nullable(),
});
export type SendOptions = z.infer<typeof SendOptions>;
export const SendResult = z.strictObject({
  sent: z.boolean(),
  code: z.string(),
  says: z.string(),
  reached: z.string().nullable(),
  sends: EmailSends,
});
export type SendResult = z.infer<typeof SendResult>;
export type DraftStepped = z.infer<typeof DraftStepped>;
const DraftGrants = z.strictObject({ agents: z.array(z.uuid()) });
// A project's email triage lists (ADR-045 E3): VIP senders (addresses), the categories the model may call
// routine, and the languages handled. A viewer gets may_read false and empty lists.
export const EmailSettings = z.strictObject({
  may_read: z.boolean(),
  may_change: z.boolean(),
  vip_senders: z.array(z.string()),
  routine_categories: z.array(z.string()),
  languages: z.array(z.string()),
  routine_choices: z.array(z.string()),
  changed_at: time.nullable(),
});
export type EmailSettings = z.infer<typeof EmailSettings>;
// Another look by the private model at emails it never classified (failed, or sorted by rules only): how many
// are not asked about yet (unread) and how many wait for the mailbox reader (asked); an ask says how many it marked.
export const EmailRetriage = z.strictObject({
  may_read: z.boolean(),
  may_ask: z.boolean(),
  unread: z.number().int().nonnegative(),
  asked: z.number().int().nonnegative(),
  marked: z.number().int().nonnegative(),
});
export type EmailRetriage = z.infer<typeof EmailRetriage>;
export interface TriageLists {
  vip_senders: string[];
  routine_categories: string[];
  languages: string[];
}

// The message board (ADR-038, F14): every channel of a project, newest first. Written by agents (after
// the leak check) or the Chairman: shown as plain text, never as markup. A message starts a conversation
// (thread) or answers one; a conversation closes to agents after 10 messages or 24 hours (slice 2a).
export const BoardChannel = z.enum([
  "project",
  "help",
  "board",
  "team-engineering",
  "team-product",
  "team-growth",
  "team-customers",
  "team-finance",
  "team-audit",
  "team-office",
]);
export type BoardChannel = z.infer<typeof BoardChannel>;
// Folders on this laptop (F18 slice 1b, ADR-SEC-012). Mirrors src/agentzaaheen/core/api/folders.py.
const FolderCounts = z.strictObject({
  state: z.enum(["off", "ready", "not_ready", "waiting_for_laptop"]),
  setting: z.enum(["off", "local_only", "our_server", "cloud"]),
  indexed: z.int().nonnegative(),
  blocked: z.int().nonnegative(),
  too_big: z.int().nonnegative(),
  binary: z.int().nonnegative(),
  online_only: z.int().nonnegative(),
  unreadable: z.int().nonnegative(),
  links_not_followed: z.int().nonnegative(),
  too_deep: z.int().nonnegative(),
  cut: z.boolean(),
});
export type FolderCounts = z.infer<typeof FolderCounts>;
export const Folder = z.strictObject({
  id: z.uuid(),
  short_id: z.string().regex(/^[0-9a-f]{8}$/),
  path: z.string(),
  setting: z.enum(["off", "local_only", "our_server"]),
  added_at: time,
  status: FolderCounts.nullable(),
  indexed_at: time.nullable(),
  // Your model host (private), but approved for another host than the chat's now (ADR-046 slice 4):
  // nothing is sent until it is approved again.
  paused: z.boolean().default(false),
});
export type Folder = z.infer<typeof Folder>;
export const Folders = z.strictObject({ here: z.boolean(), folders: z.array(Folder) });
export type Folders = z.infer<typeof Folders>;
export type FolderSetting = "off" | "local_only" | "our_server" | "cloud";
export const FolderEntry = z.strictObject({
  name: z.string(),
  kind: z.enum(["file", "folder", "link_not_followed", "other"]),
  size: z.int().nonnegative().nullable(),
  refused: z.string().nullable(),
  why: z.string().nullable(),
});
export type FolderEntry = z.infer<typeof FolderEntry>;
export const FolderListing = z.strictObject({ folder: z.string(), entries: z.array(FolderEntry), cut: z.boolean() });
export type FolderListing = z.infer<typeof FolderListing>;
export const FolderText = z.strictObject({ name: z.string(), text: z.string(), cut: z.boolean() });
export type FolderText = z.infer<typeof FolderText>;
export const FolderSearch = z.strictObject({
  hits: z.array(z.strictObject({ name: z.string(), line: z.int().positive(), text: z.string() })),
  cut: z.boolean(),
});
export type FolderSearch = z.infer<typeof FolderSearch>;
export const LeftLaptop = z.strictObject({
  here: z.boolean(),
  records: z.array(
    z.strictObject({
      folder_short_id: z.string(),
      kind: z.string(),
      destination: z.string(),
      why: z.string(),
      approved_by: z.string(),
      scan: z.string(),
      at: time,
    }),
  ),
});
export type LeftLaptop = z.infer<typeof LeftLaptop>;

// "email-report": the morning email report, written by code. The board's GET gives everyone its counts only
// (detail_hidden: the emails waiting for a person were left out); owners and admins read them in full.
export const BoardMessage = z.strictObject({
  id: z.uuid(),
  author: z.enum(["agent", "chairman", "secretary", "email-report"]),
  role: z.string().nullable(),
  kind: z.enum(["request", "discussion"]),
  body: z.string(),
  posted_at: time,
  channel: BoardChannel,
  thread_id: z.uuid(),
  answers: z.boolean(),
  thread_closed: z.boolean(),
  customer_side: z.boolean(),
  // The task whose run wrote it (ADR-049: an agent's started / finished / blocked note), when there is one.
  task: z.strictObject({ task_id: z.uuid(), agent_id: z.uuid() }).nullable().optional(),
  detail_hidden: z.boolean().optional(),
});
export type BoardMessage = z.infer<typeof BoardMessage>;
export const Board = z.strictObject({ messages: z.array(BoardMessage) });
export const BoardPosted = z.strictObject({ message: BoardMessage });
export interface BoardPost {
  channel: BoardChannel;
  kind: "request" | "discussion";
  body: string;
  reply_to: string | null;
}

// What a switch should become. No cap (null) means nothing may be spent.
export interface SwitchChange {
  enabled: boolean;
  cap_minor: number | null;
}

// Removing a project (ADR-039): what archiving switched off, and the archived projects.
export const ArchiveResult = z.strictObject({
  agents_stopped: z.int().nonnegative(),
  keys_deleted: z.int().nonnegative(),
  connections_disconnected: z.int().nonnegative(),
});
export type ArchiveResult = z.infer<typeof ArchiveResult>;

export const ArchivedList = z.strictObject({
  workspaces: z.array(z.strictObject({ slug: item, name: z.string() })),
  switches: z.boolean(),
});
export type ArchivedList = z.infer<typeof ArchivedList>;

// Adding a project (F17 slice 5a): the repositories the read-only GitHub token covers, and who reads each.
const repoName = z.string().regex(/^[A-Za-z0-9][A-Za-z0-9-]{0,38}\/[A-Za-z0-9_.-]{1,100}$/);
export const RepoList = z.strictObject({
  repos: z.array(z.strictObject({ repo: repoName, used_by: item.nullable() })),
  connected: z.boolean(),
});
export type RepoList = z.infer<typeof RepoList>;
export const AddedProject = z.strictObject({ slug: item, name: z.string() });

// What a workspace is built with (F17 slice 5b-1). Mirrors src/agentzaaheen/core/api/profile.py.
export const ProviderCategory = z.enum([
  "code",
  "hosting",
  "stores",
  "payments",
  "data",
  "monitoring",
  "messages",
  "ai",
  "sign_in",
]);
export type ProviderCategory = z.infer<typeof ProviderCategory>;
export const Profile = z
  .strictObject({
    state: z.enum(["ready", "no_repo", "not_connected", "failed"]),
    repo: repoName.nullable(),
    branch: z.string().nullable(),
    languages: z.array(
      z.strictObject({
        name: z.string().max(60),
        bytes: z.int().nonnegative(),
        share_bp: z.int().min(0).max(10_000),
      }),
    ),
    providers: z.array(
      z.strictObject({
        id: item,
        name: z.string().max(60),
        category: ProviderCategory,
        evidence: z.array(z.string()).min(1).max(3),
      }),
    ),
    changed_at: time.nullable(),
    checked_at: time.nullable(),
    reason: z.string().nullable(),
  })
  .refine(
    ({ languages }) => languages.length === 0 || languages.reduce((sum, l) => sum + l.share_bp, 0) === 10_000,
    { error: "language shares must add up to 100%" },
  );
export type Profile = z.infer<typeof Profile>;

// The scout's newest run and its advice, checked by code (F17 slice 5b-2). Mirrors src/agentzaaheen/core/api/scout.py.
const repoPath = z.string().min(1).max(400);
export const RoleAdvice = z.strictObject({
  role_id: item,
  title: z.string(),
  recommend: z.boolean(),
  reason: z.string().max(400),
  files: z.array(repoPath).max(5),
  removed_files: z.int().nonnegative(),
  downgraded: z.boolean(),
});
export type RoleAdvice = z.infer<typeof RoleAdvice>;
// One thing the scout's brief says and the words it was read from; `check` says why a person should look at it.
// The limits are double the server's: an emoji is one character there and two here.
export const BriefClaim = z.strictObject({
  part: z.enum(["what", "problem", "who", "does", "planned", "unclear"]),
  text: z.string().max(340),
  file: repoPath,
  quote: z.string().max(200),
  check: z.string().max(600),
});
export type BriefClaim = z.infer<typeof BriefClaim>;
export const ScoutReport = z.strictObject({
  summary: z.string().max(600),
  roles: z.array(RoleAdvice),
  not_reviewed: z.array(item),
  suggested_providers: z
    .array(z.strictObject({ name: z.string().max(60), files: z.array(repoPath).min(1).max(5) }))
    .max(5),
  notes: z.array(z.string()),
  // The draft brief and the product documents code picked; empty in advice saved before 23 Dec 2026.
  brief: z.string().max(2500),
  // What each claim in the brief was read from; none in advice saved before January 2027.
  claims: z.array(BriefClaim).max(27).optional(),
  // Apart from the brief: what is planned, and what is not clear to work yet (the repository's words).
  planned: z.array(z.string().max(400)).max(9).optional(),
  unclear: z.array(z.string().max(400)).max(9).optional(),
  documents: z.array(repoPath).max(12),
});
export type ScoutReport = z.infer<typeof ScoutReport>;
export const ScoutView = z
  .strictObject({
    connected: z.boolean(),
    state: z.enum(["none", "running", "done", "failed"]),
    stage: z.enum(["reading", "thinking", "checking", "finished"]).nullable(),
    repo: repoName.nullable(),
    branch: z.string().nullable(),
    started_at: time.nullable(),
    finished_at: time.nullable(),
    reason: code.nullable(),
    report: ScoutReport.nullable(),
    // Which try the model is on while it thinks.
    attempt: z.number().int().positive().nullable().optional(),
  })
  // Advice is shown only from a finished run; a run that is not done never carries any.
  .refine(({ state, report }) => (state === "done") === (report !== null), {
    error: "only a finished run carries advice",
  });
export type ScoutView = z.infer<typeof ScoutView>;

// The daily summaries and the Board's briefings, written by code (F17 slice 6). Mirrors
// src/agentzaaheen/core/api/summary.py and summaries.py.
const day = z.iso.date();
export const Unread = z.strictObject({ title: z.string(), reason: code });
export const SourceFact = z.strictObject({
  card: z.string(),
  title: z.string(),
  metrics: z.array(Metric),
  flagged: z.array(Entry),
});
export const Change = z.strictObject({ title: z.string(), label: z.string(), before: Value, after: Value });
export const DailySummary = z.strictObject({
  version: z.literal(1),
  workspace: z.string(),
  name: z.string(),
  day,
  made_at: time,
  window_start: time,
  health: Health,
  unread: z.array(Unread),
  sources: z.array(SourceFact),
  sample_left_out: z.array(z.string()),
  changes: z.array(Change),
  compared_with: day.nullable(),
  alerts: z
    .strictObject({ opened: z.int().nonnegative(), closed: z.int().nonnegative(), counted_since: time })
    .nullable(),
  agents: z
    .strictObject({
      agents: z.int().nonnegative(),
      on: z.int().nonnegative(),
      workspace_on: z.boolean(),
      spent_minor: z.int().nonnegative(),
      cap_minor: z.int().nonnegative().nullable(),
      // Runs that did not run, and runs skipped as not meant to run (F11; older summaries have none).
      missed: z.array(z.strictObject({ role: item, reason: code })).default([]),
      missed_count: z.int().nonnegative().default(0),
      skipped: z
        .array(z.strictObject({ role: item.nullable(), reason: code, count: z.int().positive() }))
        .default([]),
      skipped_count: z.int().nonnegative().default(0),
    })
    .nullable(),
  scout: z
    .strictObject({
      state: z.enum(["running", "done", "failed"]),
      at: time,
      recommended: z.array(z.string()),
      reason: code.nullable(),
    })
    .nullable(),
  // Mondays only: the message board's week in counts, and whether the minutes are written (F14 slice 3).
  board: z
    .strictObject({
      since: time,
      messages: z.int().nonnegative(),
      conversations: z.int().nonnegative(),
      started: z.int().nonnegative(),
      waiting: z.int().nonnegative(),
      full: z.int().nonnegative(),
      customer_side: z.int().nonnegative(),
      chairman: z.int().nonnegative(),
      heads: z.array(z.strictObject({ role: item, notes: z.int().positive() })),
      minutes: z.boolean(),
    })
    .nullable()
    .default(null),
  // A connected mailbox's emails in the window by class (ADR-045 E3): severe L4, high L3, other L0-L2; drafts
  // waiting (E4); and from the morning email report: emails read, L3/L4 waiting for a person, mailboxes to
  // reconnect, replies held (older summaries have none of these).
  inbox: z
    .strictObject({
      severe: z.int().nonnegative(),
      high: z.int().nonnegative(),
      other: z.int().nonnegative(),
      drafts: z.int().nonnegative().default(0),
      new: z.int().nonnegative().nullable().default(null),
      waiting: z.int().nonnegative().default(0),
      reconnect: z.int().nonnegative().default(0),
      held: z.boolean().default(false),
    })
    .nullable()
    .default(null),
});
export type DailySummary = z.infer<typeof DailySummary>;
export const SummaryLine = z.strictObject({ day, made_at: time, health: Health, line: z.string().nullable() });
export type SummaryLine = z.infer<typeof SummaryLine>;
export const BoardSummaries = z.strictObject({
  connected: z.boolean(),
  workspaces: z.record(z.string(), SummaryLine),
});
export type BoardSummaries = z.infer<typeof BoardSummaries>;
export const SummaryDay = z.strictObject({
  day,
  made_at: time,
  line: z.string().nullable(),
  summary: DailySummary.nullable(),
});
export type SummaryDay = z.infer<typeof SummaryDay>;
export const WorkspaceSummaries = z.strictObject({ connected: z.boolean(), days: z.array(SummaryDay) });
export type WorkspaceSummaries = z.infer<typeof WorkspaceSummaries>;
export const Briefing = z.strictObject({
  day,
  made_at: time,
  title: z.string(),
  message: z.string(),
  state: z.enum(["waiting", "sent", "not_sent"]),
  sent_at: time.nullable(),
  reason: code.nullable(),
});
export type Briefing = z.infer<typeof Briefing>;
export const Briefings = z.strictObject({ connected: z.boolean(), briefings: z.array(Briefing) });
export type Briefings = z.infer<typeof Briefings>;
const Made = z.strictObject({ made: z.int().nonnegative(), failed: z.int().nonnegative() });
// The date picker (V1 review 4): every day that has one, newest first, and today (the owner's date).
export const DaysWithData = z.strictObject({ connected: z.boolean(), today: day.nullable(), days: z.array(day) });
export type DaysWithData = z.infer<typeof DaysWithData>;
export const WorkspaceSummaryOn = z.strictObject({
  connected: z.boolean(),
  day,
  summary: SummaryDay.nullable(),
});
export type WorkspaceSummaryOn = z.infer<typeof WorkspaceSummaryOn>;
export const BriefingOn = z.strictObject({ connected: z.boolean(), day, briefing: Briefing.nullable() });
export type BriefingOn = z.infer<typeof BriefingOn>;

// The timeline: what changed and when, kept for good (V1 review 5). Mirrors core/api/timeline.py.
export const TimelineChange = z.strictObject({
  at: time,
  kind: z.string(),
  from_state: z.string().nullable(),
  to_state: z.string(),
  line: z.string(),
});
export type TimelineChange = z.infer<typeof TimelineChange>;
export const WorkspaceActivity = z.strictObject({
  connected: z.boolean(),
  day: day.nullable(),
  changes: z.array(TimelineChange),
});
export type WorkspaceActivity = z.infer<typeof WorkspaceActivity>;
export const BoardActivity = z.strictObject({
  connected: z.boolean(),
  day: day.nullable(),
  workspaces: z.record(z.string(), z.array(TimelineChange)),
});
export type BoardActivity = z.infer<typeof BoardActivity>;

// The kept log lines (ADR-034 slice 3). Mirrors src/agentzaaheen/core/api/logs.py. Only our own
// sentences and plain values arrive: codes, names, counts and durations.
export const LogLevel = z.enum(["info", "warning", "error"]);
export type LogLevel = z.infer<typeof LogLevel>;
export const LogLine = z.strictObject({
  timestamp: z.string().nullable(),
  level: LogLevel,
  event: z.string().regex(/^[a-z][a-z0-9_]{0,63}$/),
  component: z.string().nullable(),
  what: z.string().nullable(),
  why: z.string().nullable(),
  next: z.string().nullable(),
  trace_id: z.string().regex(/^[0-9a-f]{32}$/).nullable(),
  fields: z.record(z.string(), z.union([z.string(), z.number(), z.boolean(), z.null()])),
});
export type LogLine = z.infer<typeof LogLine>;
export const LogsPage = z.strictObject({ kept: z.boolean(), lines: z.array(LogLine), more: z.boolean(), cut: z.boolean() });
export type LogsPage = z.infer<typeof LogsPage>;
export type LogFilters = { level: LogLevel; days: number; project?: string | undefined; trace?: string | undefined };

function logsPath(filters: LogFilters): string {
  const query = new URLSearchParams({ level: filters.level, days: String(filters.days) });
  if (filters.project) query.set("project", filters.project);
  if (filters.trace) query.set("trace", filters.trace);
  return `/api/logs?${query.toString()}`;
}

// The Chairman's passkey (ADR-SEC-007): whether it exists (and since when), and which set-up is open on
// this run: with the start-up code (`enrolment_open`), or the first one with no code while none exists
// (`first_run_open`, ADR-SEC-015).
export const PasskeyStatus = z.strictObject({
  enrolled: z.boolean(),
  enrolment_open: z.boolean(),
  first_run_open: z.boolean().optional(),
  set_up_at: z.string().nullable().optional(),
  // Recovery with the code adds a passkey and keeps the owner's others (--keep-other-passkeys).
  keeps_others: z.boolean().optional(),
});
export type PasskeyStatus = z.infer<typeof PasskeyStatus>;

// "Your passkeys" (ADR-042): the signed-in person's own passkeys, one per device. `ref` is a passkey's
// public credential id (base64url); `here`: it was made for this address, so it works on this page;
// `site`: the host name it was made at (`localhost` or the site address's), the only one it works at.
const PasskeyRef = z.string().regex(/^[A-Za-z0-9_-]{1,1400}$/);
export const OwnPasskey = z.strictObject({
  ref: PasskeyRef,
  name: z.string().max(60),
  added_at: z.string(),
  last_used_at: z.string().nullable(),
  here: z.boolean(),
  site: z.string().min(1).max(253),
});
export type OwnPasskey = z.infer<typeof OwnPasskey>;
export const PasskeysPage = z.strictObject({
  switches: z.boolean(),
  passkeys: z.array(OwnPasskey).max(10),
  add_a_second: z.boolean(), // a sole owner with only one passkey: losing that device would lock them out
  most: z.number().int().positive(),
});
export type PasskeysPage = z.infer<typeof PasskeysPage>;

// The Members page (ADR-042 slice 4): people with their role per scope (`workspace` null: the whole tenant),
// pending invites (never their token), and the signed-in person's own roles, so the page offers only what
// they may do. The server checks every change again.
const RoleName = z.enum(["owner", "admin", "member", "viewer"]);
export type RoleName = z.infer<typeof RoleName>;
const Uuid = z.string().regex(/^[0-9a-f-]{36}$/);
export const MemberRoleOut = z.strictObject({
  workspace: z.string().nullable(),
  workspace_name: z.string().nullable(),
  role: RoleName,
});
export type MemberRoleOut = z.infer<typeof MemberRoleOut>;
export const MemberPerson = z.strictObject({
  ref: Uuid,
  name: z.string().max(60),
  disabled: z.boolean(),
  you: z.boolean(),
  roles: z.array(MemberRoleOut),
});
export type MemberPerson = z.infer<typeof MemberPerson>;
export const MemberInvite = z.strictObject({
  ref: Uuid,
  role: z.enum(["admin", "member", "viewer"]),
  workspace: z.string().nullable(),
  workspace_name: z.string().nullable(),
  created_by_name: z.string().max(60),
  created_at: z.string(),
  expires_at: z.string(),
});
export type MemberInvite = z.infer<typeof MemberInvite>;
export const MembersPage = z.strictObject({
  switches: z.boolean(),
  tenant_role: RoleName.nullable(),
  workspaces: z.array(z.strictObject({ slug: z.string(), name: z.string(), role: RoleName })),
  people: z.array(MemberPerson),
  invites: z.array(MemberInvite),
});
export type MembersPage = z.infer<typeof MembersPage>;
// A new invite's link, shown once: its token sits after the hash mark, so it never reaches a server or a Referer.
const InviteLink = z.strictObject({ link: z.string().max(400), expires_at: z.string(), page: MembersPage });
export type InviteLink = z.infer<typeof InviteLink>;
const Accepted = z.strictObject({ signed_in: z.boolean() });

// The Claude API key (ADR-033): only whether it is saved and when, never the key itself.
export const ClaudeKeyStatus = z.strictObject({
  switches: z.boolean(),
  vault: z.boolean(),
  saved: z.boolean(),
  saved_at: z.string().nullable(),
});
export type ClaudeKeyStatus = z.infer<typeof ClaudeKeyStatus>;

// The laptop's Cloudflare service token for our server: the same shape, never either part itself.
export const ServerTokenStatus = ClaudeKeyStatus;
export type ServerTokenStatus = ClaudeKeyStatus;

// Our server model's own key: the same shape again, never the key itself.
export const ModelKeyStatus = ClaudeKeyStatus;
export type ModelKeyStatus = ClaudeKeyStatus;

// The tenant's own settings (white label A3): the time zone of the clock and the briefing, the briefing's two
// times, the weekly meeting's day, what the page calls the owner and the product. ``switches``: they can be
// changed here (there is a database); without one the defaults are shown read-only.
export const Weekday = z.enum(["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]);
export type Weekday = z.infer<typeof Weekday>;
const hhmm = z.string().regex(/^([01][0-9]|2[0-3]):[0-5][0-9]$/);
export const SettingsValues = z.strictObject({
  time_zone: z.string().min(1).max(64),
  briefing_gather_time: hhmm,
  briefing_send_time: hhmm,
  weekly_meeting_day: Weekday,
  owner_display_name: z.string().min(1).max(60),
  product_name: z.string().min(1).max(40),
});
export type SettingsValues = z.infer<typeof SettingsValues>;
export const TenantSettings = SettingsValues.extend({ switches: z.boolean(), changed_at: time.nullable() });
export type TenantSettings = z.infer<typeof TenantSettings>;

// The owner's site address (ADR-042 §8): one https address the dashboard is also reached at, through the
// owner's own tunnel or proxy (`null`: this computer's localhost only). `opened_at`: the address this page
// is open at, as the server sees it. `switches`: it can be changed here (a database, and sign-in on).
export const SiteAddress = z.strictObject({
  switches: z.boolean(),
  address: z.string().max(300).nullable(),
  opened_at: z.string().max(300),
  changed_at: time.nullable(),
});
export type SiteAddress = z.infer<typeof SiteAddress>;

// The alert keys (ADR-047 slice 2): the ntfy topic, the Healthchecks briefing ping and the checker's D1 key
// with its id, sealed in the vault. Never a value: at most its last four characters. `from_credential`: a
// server credential was used at start instead; `changed`: saved or removed since this start (used after a
// restart). `switches`: they can be changed here (a database); `vault`: the vault's key was found.
export const AlertSetting = z.enum(["ntfy", "healthchecks", "checker"]);
export type AlertSetting = z.infer<typeof AlertSetting>;
export const AlertKey = z.strictObject({
  setting: AlertSetting,
  saved: z.boolean(),
  ends_with: z.string().max(4).nullable(),
  saved_at: time.nullable(),
  from_credential: z.boolean(),
  changed: z.boolean(),
});
export type AlertKey = z.infer<typeof AlertKey>;
export const AlertKeys = z.strictObject({
  switches: z.boolean(),
  vault: z.boolean(),
  settings: z.array(AlertKey).max(3),
});
export type AlertKeys = z.infer<typeof AlertKeys>;
export const AlertTest = z.strictObject({ passed: z.boolean(), verdict: code });
export type AlertTest = z.infer<typeof AlertTest>;

// The service keys (ADR-047 slice 5b-1): the Exa and Tavily web search keys, the Healthchecks read key and
// the Grafana traces token, sealed in the vault like the alert keys. Never a value: at most its last four
// characters (to the owner). `testable`: a free, harmless test exists (only the Healthchecks read key).
export const ServiceSetting = z.enum(["exa", "tavily", "healthchecks", "traces"]);
export type ServiceSetting = z.infer<typeof ServiceSetting>;
export const ServiceKey = z.strictObject({
  setting: ServiceSetting,
  saved: z.boolean(),
  ends_with: z.string().max(4).nullable(),
  saved_at: time.nullable(),
  from_credential: z.boolean(),
  changed: z.boolean(),
  testable: z.boolean(),
});
export type ServiceKey = z.infer<typeof ServiceKey>;
export const ServiceKeys = z.strictObject({
  switches: z.boolean(),
  vault: z.boolean(),
  settings: z.array(ServiceKey).max(4),
});
export type ServiceKeys = z.infer<typeof ServiceKeys>;
export const ServiceTest = z.strictObject({ passed: z.boolean(), verdict: code });
export type ServiceTest = z.infer<typeof ServiceTest>;

// Standby (ADR-047): a restored or practice copy that reads no mailbox, sends nothing and runs no timed job
// until the owner goes live with their passkey. `may_go_live`: the person looking may press Go live.
export const Standby = z.strictObject({
  standby: z.boolean(),
  may_go_live: z.boolean(),
});
export type Standby = z.infer<typeof Standby>;

// The tenant's model hosts (ADR-046 slices 1 and 4): mirrors core/api/model_hosts.py. Only the host's name,
// never its full address, a key or which vault slot holds it. ``switches``: there is a database.
export const HostUse = z.enum(["chat", "embed", "search"]);
export type HostUse = z.infer<typeof HostUse>;
export const ModelJob = z.enum(["level2", "level2b", "embed", "search", "level3", "level4"]);
export type ModelJob = z.infer<typeof ModelJob>;
export const ModelHost = z.strictObject({
  label: z.string(),
  kind: z.enum(["openai_compatible", "anthropic", "openai_cloud", "searxng"]),
  host: z.string(),
  trust: z.enum(["private", "cloud"]),
  uses: z.array(HostUse),
  jobs: z.array(ModelJob),
  context_tokens: z.number().int().nullable(),
  embed_dims: z.number().int().nullable(),
  verdict: z.string().nullable(),
  tested_at: time.nullable(),
  warnings: z.array(z.string()),
  data_allowed: z.boolean(), // customer data may go to it right now
  known_cloud: z.boolean(), // a public model API: never marked private
  imported: z.boolean(), // written once from --model-url
  // The owner's price in USD per million tokens (ADR-046 slice 6), as kept; none for a host that costs nothing.
  price_in_usd: z.string().nullable().optional(),
  price_out_usd: z.string().nullable().optional(),
});
export type ModelHost = z.infer<typeof ModelHost>;
// Documents being read again for a new meaning model (ADR-046 slice 5): passages done of how many.
export const Rereading = z.strictObject({ done: z.number().int().nonnegative(), total: z.number().int().nonnegative() });
export const ModelHosts = z.strictObject({
  switches: z.boolean(),
  hosts: z.array(ModelHost),
  rereading: Rereading.nullable().optional(),
});
// Customize -> Customer names (white label G24): counts, sources and times only, never a name.
const count = z.number().int().nonnegative();
export const NameSource = z.strictObject({
  source: z.string(),
  label: z.string(),
  ok: z.boolean(),
  outcome: z.string(),
  said: z.string(),
  names: count,
  new: count,
});
export type NameSource = z.infer<typeof NameSource>;
export const NameProject = z.strictObject({
  slug: z.string(),
  name: z.string(),
  prints: count,
  refreshed_at: time.nullable(),
  sources: z.array(NameSource),
  email_at: time.nullable(),
  typed_at: time.nullable(),
});
export type NameProject = z.infer<typeof NameProject>;
export const NameCheck = z.strictObject({
  switches: z.boolean(),
  on: z.boolean(),
  explains: z.string(),
  projects: z.array(NameProject),
  // The codes email replies are checked against; with none, every reply is held unless the owner confirmed
  // there are no customer names (no_names_at, Chairman 8 Dec 2026).
  codes: count.default(0),
  replies_held: z.boolean().default(false),
  no_names_at: time.nullable().default(null),
});
export type NameCheck = z.infer<typeof NameCheck>;
const TypedNames = z.strictObject({ names: count, prints: count, new: count, page: NameCheck });
export type TypedNames = z.infer<typeof TypedNames>;
// What taking names off the list gave (15 Dec 2026): counts only, and the panel after it.
const RemovedNames = z.strictObject({ names: count, removed: count, page: NameCheck });
export type RemovedNames = z.infer<typeof RemovedNames>;
export type ModelHosts = z.infer<typeof ModelHosts>;
// What one Test found: our own codes and counts, and the names the host lists (never an answer or a body).
export const HostTest = z.strictObject({
  passed: z.boolean(),
  verdict: z.string().nullable(),
  stage: z.string(),
  code: z.string().nullable(),
  status: z.number().int().nullable(),
  models: z.array(z.string()),
  context_tokens: z.number().int().nullable(),
  embed_dims: z.number().int().nullable(),
  search_results: z.number().int().nullable(),
  warnings: z.array(z.string()),
});
export type HostTest = z.infer<typeof HostTest>;
// A host as the Add form gives it. The key and token go to the server once and are never kept on the page.
// The OpenAI door (slice 6) has a fixed address, so its base_url is sent empty; a price is USD per million tokens.
export interface HostDraftInput {
  label: string;
  kind: "openai_compatible" | "searxng" | "openai_cloud";
  base_url: string;
  upstream_model: string;
  uses: HostUse[];
  auth: "none" | "bearer" | "bearer_access";
  api_key?: string;
  access_id?: string;
  access_secret?: string;
  price_in?: string;
  price_out?: string;
}

// Custom MCP servers (ADR-041 slice 1): added as requests, tested by listing their tools; nothing can use them.
// Tool names and descriptions are the server's own words: shown as plain text, marked as not checked.
// Connecting a service to a project (F21): mirrors core/api/connections.py. Never a key, in or out of the grid.
const connectorId = z.string().regex(/^[a-z][a-z0-9_-]{0,63}$/);
const settingValue = z.union([z.string(), z.array(z.string())]);
// "unavailable": the vendor gives no way to prove a key read-only, so the owner says so before connecting.
// "none": the service needs no key at all (uptime), so there is nothing to prove.
// "scopes": the customer signs in with their own OAuth app (Gmail); the grant's scopes are proven exactly read-only.
export const WriteProof = z.enum(["probe", "unavailable", "none", "scopes"]);
export type WriteProof = z.infer<typeof WriteProof>;
export const ConnectionStatus = z.enum(["not_connected", "live", "failing", "refused_now_writes", "disconnected"]);
export type ConnectionStatus = z.infer<typeof ConnectionStatus>;
// The email escalation ladder (ADR-045): L0 no reply, L1 routine, L2 normal, L3 high priority, L4 severe.
export const MailClass = z.enum(["L0", "L1", "L2", "L3", "L4"]);
export type MailClass = z.infer<typeof MailClass>;
// A connected mailbox on its card (ADR-045): its address and counts only, never an email's words.
export const MailboxView = z.strictObject({
  address: z.string().nullable(),
  read_today: z.int().nonnegative(),
  last_poll_at: time.nullable(),
  last_poll_code: z.string().nullable(),
  needs_reconnecting: z.boolean(),
  // Today's emails by class on the escalation ladder (ADR-045 E3): counts only, every class named.
  classes: z.record(MailClass, z.int().nonnegative()).nullable().optional(),
  // Its sender beside the reader (ADR-SEC-002): live, failing, refused_now_writes or disconnected; null: none.
  sender: z.string().nullable().optional(),
  sender_check_code: z.string().nullable().optional(),
  // The reader reads shared mailboxes (ADR-SEC-020); its sender may reply from them (ADR-SEC-002 amendment b).
  shared_read: z.boolean().optional(),
  sender_shared: z.boolean().optional(),
});
export type MailboxView = z.infer<typeof MailboxView>;
// The sign-in part of a guide: the provider, the exact scopes to allow, the redirect path to register.
export const OAuthGuide = z.strictObject({
  provider: z.string(),
  scopes: z.array(z.string()),
  callback_path: z.string().startsWith("/"),
});
export type OAuthGuide = z.infer<typeof OAuthGuide>;
export const ConnectService = z.strictObject({
  connector: connectorId,
  display_name: z.string(),
  status: ConnectionStatus,
  connected_at: time.nullable(),
  rotated_at: time.nullable(),
  status_at: time.nullable(),
  last_read_at: time.nullable(),
  last_read_code: z.string().nullable(),
  last_probe_at: time.nullable(),
  last_probe_codes: z.array(z.string()),
  key_expires_at: time.nullable(),
  settings: z.record(z.string(), settingValue),
  write_proof: WriteProof,
  // false: connected with settings alone (no key, so no "New key"). Absent means it needs a key.
  needs_key: z.boolean().optional(),
  // A connected mailbox's card facts (sign-in services only).
  mailbox: MailboxView.nullable().optional(),
  // Who a sign-in service signs in at ("google", "microsoft"), so the card names the right one.
  provider: z.string().nullable().optional(),
  // The registry's words for it, for the "Add a service" list: its category and a one-line description.
  category: z.string().nullable().optional(),
  description: z.string().nullable().optional(),
});
export type ConnectService = z.infer<typeof ConnectService>;
export const ProjectConnections = z.strictObject({ slug: item, name: z.string(), services: z.array(ConnectService) });
export type ProjectConnections = z.infer<typeof ProjectConnections>;
export const ConnectionsPage = z.strictObject({ available: z.boolean(), projects: z.array(ProjectConnections) });
export type ConnectionsPage = z.infer<typeof ConnectionsPage>;
const SenderResult = z.strictObject({ code: z.string(), says: z.string(), page: ConnectionsPage });
export const ConnectSetting = z.strictObject({
  name: z.string(),
  label: z.string(),
  kind: z.enum(["string", "url", "list"]),
  required: z.boolean(),
  pattern: z.string().nullable(),
  // true: each value is an address that must be public https (the server checks every one).
  public: z.boolean().optional(),
});
export type ConnectSetting = z.infer<typeof ConnectSetting>;
// A kind of key refused in its own words (Stripe's sk_ secret keys), so the page can say why at once.
export const KeyRefusal = z.strictObject({ pattern: z.string(), says: z.string() });
export type KeyRefusal = z.infer<typeof KeyRefusal>;
export const ConnectGuide = z.strictObject({
  connector: connectorId,
  display_name: z.string(),
  steps: z.array(z.string()),
  // null only for a service with no key: there is no vendor page to open.
  deep_link: z.string().startsWith("https://").nullable(),
  required_read_permissions: z.array(z.string()),
  settings: z.array(ConnectSetting),
  key_label: z.string().nullable(),
  key_format: z.string(),
  key_prefix: z.string().nullable(),
  expiry: z.enum(["header", "ask", "default", "none"]),
  default_days: z.int().positive().nullable(),
  write_proof: WriteProof,
  unverified_reason: z.string().nullable(),
  // false (key_format: none): no key, link, permissions or end date; Windows Hello confirms the settings.
  needs_key: z.boolean().optional(),
  key_refusals: z.array(KeyRefusal).optional(),
  // true: the probes run AND the owner confirms the key has no write permission anywhere (Stripe).
  attest_required: z.boolean().optional(),
  // Set for a service connected by signing in with the customer's own OAuth app: no key box at all.
  oauth: OAuthGuide.nullable().optional(),
  // true: a key for this service is already saved on this server (never the key); the owner may use it.
  saved_key: z.boolean().optional(),
});
export type ConnectGuide = z.infer<typeof ConnectGuide>;
export const ProbeLine = z.strictObject({
  kind: z.enum(["read", "write"]),
  good: z.boolean(),
  status: z.int().nullable(),
  says: z.string(),
});
export type ProbeLine = z.infer<typeof ProbeLine>;
export const ConnectResult = z.strictObject({
  accepted: z.boolean(),
  alarm: z.boolean(),
  code,
  says: z.string(),
  probes: z.array(ProbeLine),
  key_expires_at: time.nullable(),
  page: ConnectionsPage,
});
export type ConnectResult = z.infer<typeof ConnectResult>;
// A sign-in connection (ADR-045): where to send the browser, and what a finished sign-in came to.
export const OAuthStarted = z.strictObject({ url: z.string().startsWith("https://") });
export const OAuthResult = z.strictObject({
  accepted: z.boolean(),
  code,
  says: z.string(),
  page: ConnectionsPage,
});
export type OAuthResult = z.infer<typeof OAuthResult>;
// The customer's own OAuth client: its id (not secret) and its secret (sent once, never kept on the page).
export interface OAuthClientInput {
  client_id: string;
  client_secret: string;
  // A Microsoft app's directory (Outlook): common, organizations, consumers, its GUID or its domain.
  tenant?: string;
  // Outlook only (ADR-SEC-020): the owner's "Also read shared mailboxes", signed with the client.
  shared?: boolean;
}
// A mailbox's sender's own OAuth app (ADR-SEC-002 amendment c): never the reader's. Its client id (not secret),
// its secret (sent once, sealed in the vault), for Outlook its directory (left out: the reader's), and the owner's
// "Also reply from shared mailboxes" (amendment b). All signed with Windows Hello.
export interface SenderClientInput {
  client_id: string;
  client_secret: string;
  tenant?: string;
  shared: boolean;
}
// What came back from the provider, moved by the server from the address into the page's fragment.
export interface OAuthReturn {
  state: string;
  code: string | null;
  error: string | null;
  // Microsoft's AADSTS number when it refused the sign-in (the server keeps only that, never its text).
  reason: string | null;
}
// What the page sends: the settings, the key (sent once, never kept on the page) and maybe its end date.
export interface ConnectInput {
  settings: Record<string, string | string[]>;
  key: string;
  expires_at: string | null;
  attest_read_only: boolean;
  // Use the key already saved on this server (key sent empty): the server reads it itself, never the page.
  use_saved_key?: boolean;
}
// A new key: settings left out keep the ones saved.
export interface RotateInput {
  key: string;
  expires_at: string | null;
  attest_read_only: boolean;
}
// Importing the keys the dashboard's flags name into the vault (F21 slice 7): mirrors core/api/connection_import.py.
// Only the variable's name is ever shown; the server reads the key itself, never through the page.
export const ImportState = z.enum(["ready", "in_vault", "not_set", "not_usable"]);
export type ImportState = z.infer<typeof ImportState>;
export const ImportOffer = z.strictObject({
  id: z.string(),
  slug: item,
  name: z.string(),
  connector: connectorId,
  display_name: z.string(),
  source: z.string(),
  state: ImportState,
  write_proof: WriteProof,
  unverified_reason: z.string().nullable(),
  // true: its probes run, and the owner must also confirm the key can write nothing anywhere.
  attest_required: z.boolean().optional(),
});
export type ImportOffer = z.infer<typeof ImportOffer>;
export const ImportPage = z.strictObject({
  available: z.boolean(),
  ready: z.int().nonnegative(),
  offers: z.array(ImportOffer),
});
export type ImportPage = z.infer<typeof ImportPage>;
export const ImportLine = z.strictObject({
  slug: item,
  connector: connectorId,
  display_name: z.string(),
  source: z.string(),
  imported: z.boolean(),
  code,
  says: z.string(),
  probes: z.array(ProbeLine),
});
export type ImportLine = z.infer<typeof ImportLine>;
export const ImportResult = z.strictObject({
  imported: z.int().nonnegative(),
  refused: z.int().nonnegative(),
  lines: z.array(ImportLine),
  page: ConnectionsPage,
});
export type ImportResult = z.infer<typeof ImportResult>;

// A shared account's items that belong to no project (one Healthchecks project holding every product's checks):
// the app matches each check by itself (a tag, else a name); these it could not match. Names come from the vendor,
// shown as plain text only. `checked` false: nothing read yet, so "none" is not claimed.
export const UnownedItem = z.strictObject({
  key: z.string().regex(/^[A-Za-z0-9_-]{1,64}$/),
  name: z.string().nullable(),
  slug: z.string().nullable(),
  status: z.string(),
});
export type UnownedItem = z.infer<typeof UnownedItem>;
export const UnownedGroup = z.strictObject({
  connector: connectorId,
  display_name: z.string(),
  items: z.array(UnownedItem),
});
export type UnownedGroup = z.infer<typeof UnownedGroup>;
export const AssignmentsPage = z.strictObject({
  available: z.boolean(),
  checked: z.boolean(),
  count: z.int().nonnegative(),
  groups: z.array(UnownedGroup),
  projects: z.array(z.strictObject({ slug: item, name: z.string() })),
});
export type AssignmentsPage = z.infer<typeof AssignmentsPage>;
// "This item belongs to project X" (`project` null: no project by choice).
export interface AssignInput {
  connector: string;
  key: string;
  project: string | null;
}

export const McpTool = z.strictObject({ name: z.string(), description: z.string() });
export type McpTool = z.infer<typeof McpTool>;
export const McpTest = z.strictObject({
  at: time,
  outcome: code,
  server_name: z.string().nullable(),
  tools: z.array(McpTool).nullable(),
  skipped: z.number().int().nonnegative().nullable(),
  fingerprint: z.string().regex(/^[0-9a-f]{64}$/).nullable(),
});
export type McpTest = z.infer<typeof McpTest>;
// The Chairman's approval (ADR-041 slice 2): when, the list approved, and the tools ticked "only reads".
export const McpApproval = z.strictObject({
  at: time,
  fingerprint: z.string().regex(/^[0-9a-f]{64}$/),
  read_only: z.array(z.string()),
});
export type McpApproval = z.infer<typeof McpApproval>;
export const McpServer = z
  .strictObject({
    name: z.string().regex(/^[a-z][a-z0-9_-]{0,31}$/),
    url: z.string(),
    status: z.enum(["requested", "approved", "changed"]),
    added_at: time,
    test: McpTest.nullable(),
    approval: McpApproval.nullable(),
    key_saved_at: time.nullable(),
  })
  // Approved and changed servers carry their approval; a request never does.
  .refine((s) => (s.status === "requested") === (s.approval === null), { error: "approval does not match status" });
export type McpServer = z.infer<typeof McpServer>;
export const McpPage = z.strictObject({ available: z.boolean(), servers: z.array(McpServer) });
export type McpPage = z.infer<typeof McpPage>;

// Custom plugins (ADR-041 slice 4a): uploaded as a zip, kept for review only. Nothing in one runs or is
// used. Every text is the plugin's own words: shown as plain text, never as markup.
const Layout = z.enum(["claude", "codex", "cursor"]);
export const PluginSummary = z.strictObject({
  name: z.string(),
  description: z.string(),
  version: z.string().nullable(),
  layout: Layout,
  fingerprint: z.string(),
  size: z.number().int().nonnegative(),
  status: z.string(),
  added_at: z.string(),
  files: z.number().int().nonnegative(),
  skills: z.number().int().nonnegative(),
  mcp_web: z.number().int().nonnegative(),
  mcp_command: z.number().int().nonnegative(),
  hooks: z.boolean(),
  scripts: z.number().int().nonnegative(),
  approved_skills: z.array(z.string()),
  approved_at: z.string().nullable(),
});
export type PluginSummary = z.infer<typeof PluginSummary>;
export const CustomPluginsPage = z.strictObject({
  available: z.boolean(),
  max_bytes: z.number().int().positive(),
  plugins: z.array(PluginSummary),
});
export type CustomPluginsPage = z.infer<typeof CustomPluginsPage>;
export const FileKind = z.enum(["manifest", "skill", "command", "agent", "hook", "mcp", "script", "text", "binary"]);
export type FileKind = z.infer<typeof FileKind>;
export const UploadedFile = z.strictObject({
  path: z.string(),
  size: z.number().int().nonnegative(),
  sha256: z.string(),
  kind: FileKind,
  text: z.string().nullable(),
});
export type UploadedFile = z.infer<typeof UploadedFile>;
export const SkillFound = z.strictObject({
  folder: z.string(),
  id: z.string().nullable(),
  description: z.string().nullable(),
  invocation: z.enum(["auto", "manual"]).nullable(),
  requires: z.array(z.string()),
  fingerprint: z.string().nullable(),
  problem: z.string().nullable(),
});
export type SkillFound = z.infer<typeof SkillFound>;
export const McpFound = z.strictObject({
  name: z.string(),
  kind: z.enum(["web", "command", "unknown"]),
  url: z.string().nullable(),
  command: z.string().nullable(),
});
export type McpFound = z.infer<typeof McpFound>;
export const PluginReview = z.strictObject({
  name: z.string(),
  description: z.string(),
  version: z.string().nullable(),
  layout: Layout,
  fingerprint: z.string(),
  size: z.number().int().nonnegative(),
  files: z.array(UploadedFile),
  skills: z.array(SkillFound),
  mcp_servers: z.array(McpFound),
  hooks: z.boolean(),
  scripts: z.number().int().nonnegative(),
});
export type PluginReview = z.infer<typeof PluginReview>;

// Signing in (ADR-SEC-010): whether this dashboard asks for it, and whether this browser is signed in.
export const SessionStatus = z.strictObject({ required: z.boolean(), signed_in: z.boolean() });
export type SessionStatus = z.infer<typeof SessionStatus>;

// Told whenever the server answers "sign in first" (401), so the page can show the sign-in screen.
const signedOutListeners = new Set<() => void>();
export function onSignedOut(listener: () => void): () => void {
  signedOutListeners.add(listener);
  return () => {
    signedOutListeners.delete(listener);
  };
}
function checkSignedIn(response: Response): void {
  if (response.status === 401) for (const listener of signedOutListeners) listener();
}

// Told whenever an outer sign-in (a proxy in front of the dashboard) answers a call instead of our server, so
// the page can ask for a reload.
const outerSignInListeners = new Set<() => void>();
export function onOuterSignInEnded(listener: () => void): () => void {
  outerSignInListeners.add(listener);
  return () => {
    outerSignInListeners.delete(listener);
  };
}

// Every call to the server goes through here. Our API never redirects a call of the page, so a redirect means
// the outer sign-in has ended. It is not followed (the CSP would refuse it, and that looks like being offline).
// A real network failure still rejects as fetch does: that is never called a sign-in problem.
async function callServer(path: string, init: RequestInit): Promise<Response> {
  const response = await fetch(path, { ...init, redirect: "manual" });
  if (response.type === "opaqueredirect") {
    for (const listener of outerSignInListeners) listener();
    throw new ApiError(path, null, OUTER_SIGN_IN_ENDED);
  }
  checkSignedIn(response);
  return response;
}

// Marks a call as something the Chairman did, so it keeps the sign-in alive for 3 more hours.
// Every call the page makes today follows a click, a keystroke or opening the page; an automatic
// refresh added later must leave this header off, so an open page never keeps itself signed in.
const ACTIVE = { "X-AgentZaaheen-Active": "1" };

// WebAuthn options as JSON, handed straight to the browser's own parser (it checks them).
const PasskeyOptions = z.strictObject({ options: z.record(z.string(), z.unknown()) });

// The person's answer to one of the chat's questions (ADR-SEC-019), and the standing grants on Customize, Access.
export type AskAnswer = "deny" | "once" | "always";
export const AskAnswered = z.strictObject({
  verdict: z.string().min(1).max(64),
  result: z.string().max(300).nullable(),
});
export type AskAnswered = z.infer<typeof AskAnswered>;
export const ChatAllowGrant = z.strictObject({
  grant_id: z.uuid(),
  chat: z.string().min(1).max(64).nullable(),
  kind: z.string().min(1).max(64),
  says: z.string().min(1).max(300),
  granted_by: z.string().min(1).max(80),
  granted_at: time,
  expires_at: time,
  mine: z.boolean(),
  may_revoke: z.boolean(),
});
export type ChatAllowGrant = z.infer<typeof ChatAllowGrant>;
const ChatAllowGrants = z.strictObject({ grants: z.array(ChatAllowGrant) });
const Revoked = z.strictObject({ verdict: z.string().min(1).max(64) });

export class ApiError extends Error {
  constructor(
    readonly path: string,
    readonly status: number | null,
    readonly code: string | null = null,
    readonly why: string | null = null, // our own words for a broken rule, when the server sent them
  ) {
    super(
      code === OUTER_SIGN_IN_ENDED
        ? `${path}: the outer sign-in has ended`
        : status === null
          ? `${path}: the answer did not match the contract`
          : `${path}: HTTP ${status}`,
    );
  }
}

// The server's error code ("chat.busy", "net.timeout"), if it sent one, and why in plain words if it said.
const Detail = z.object({ detail: z.union([code, z.object({ code, why: z.string().max(200).nullable() })]) });
async function errorDetail(response: Response): Promise<[string | null, string | null]> {
  try {
    const parsed = Detail.safeParse(await response.json());
    if (!parsed.success) return [null, null];
    const { detail } = parsed.data;
    return typeof detail === "string" ? [detail, null] : [detail.code, detail.why];
  } catch {
    return [null, null];
  }
}

// Every POST: the custom header and JSON body mean the server only answers our
// own page (another site's request is refused).
async function postJson<T>(path: string, body: unknown, schema: z.ZodType<T>): Promise<T> {
  return sendJson("POST", path, body, schema);
}

// A POST, PATCH or PUT with a JSON body and the custom header, so only our own page can ask for it.
async function sendJson<T>(method: "POST" | "PATCH" | "PUT", path: string, body: unknown, schema: z.ZodType<T>): Promise<T> {
  const response = await callServer(path, {
    method,
    headers: {
      Accept: "application/json",
      "Content-Type": "application/json",
      "X-AgentZaaheen-Request": "1",
      ...ACTIVE,
    },
    body: JSON.stringify(body),
  });
  if (!response.ok) throw new ApiError(path, response.status, ...(await errorDetail(response)));
  const parsed = schema.safeParse(await response.json());
  if (!parsed.success) throw new ApiError(path, null);
  return parsed.data;
}

// A DELETE: the same custom header, so only our own page can ask for it.
async function deleteJson<T>(path: string, schema: z.ZodType<T>): Promise<T> {
  const response = await callServer(path, {
    method: "DELETE",
    headers: { Accept: "application/json", "X-AgentZaaheen-Request": "1", ...ACTIVE },
  });
  if (!response.ok) throw new ApiError(path, response.status, ...(await errorDetail(response)));
  const parsed = schema.safeParse(await response.json());
  if (!parsed.success) throw new ApiError(path, null);
  return parsed.data;
}

// A POST that answers a file (an export): its bytes and the name from Content-Disposition, else ``fallback``.
async function postDownload(path: string, fallback: string): Promise<Download> {
  const response = await callServer(path, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-AgentZaaheen-Request": "1", ...ACTIVE },
    body: "{}",
  });
  if (!response.ok) throw new ApiError(path, response.status, ...(await errorDetail(response)));
  const named = /filename="?([A-Za-z0-9._-]+)"?/.exec(response.headers.get("Content-Disposition") ?? "");
  return { blob: await response.blob(), filename: named?.[1] ?? fallback };
}

// The chat's own address: the workspace's, or the Board's when none is open.
const chatPath = (workspace: string | null) =>
  workspace === null ? "/api/chat" : `/api/workspaces/${encodeURIComponent(workspace)}/chat`;

// A question for the chat. The address chooses the workspace (ADR-039); with none, it is the Board's chat.
function askChat(workspace: string | null, modelId: string, question: string): Promise<ChatAnswer> {
  return postJson(chatPath(workspace), { model_id: modelId, question }, ChatAnswer);
}

// The streamed answer's events (Server-Sent Events, core/api/chat_stream.py): start, the answer's pieces as the
// model writes them, reset (the pieces so far were not the answer), then done (the whole answer, exactly as the
// plain route returns it) or error (the same codes as the plain route's HTTP errors).
const STREAM_TYPE = "text/event-stream";
const StreamDelta = z.strictObject({ text: z.string().min(1).max(4000) });
const StreamError = z.strictObject({ code: code.nullable(), status: z.int() });

// One event of the stream: its name and its JSON, or null for a heartbeat (a ":" comment line) or a broken one.
function streamEvent(block: string): { event: string; data: unknown } | null {
  let event = "message";
  const data: string[] = [];
  for (const line of block.split("\n")) {
    if (line.startsWith("event:")) event = line.slice(6).trim();
    else if (line.startsWith("data:")) data.push(line.slice(5).trimStart());
  }
  if (data.length === 0) return null;
  try {
    return { event, data: JSON.parse(data.join("\n")) as unknown };
  } catch {
    return null;
  }
}

// The same question, its answer shown as it is written: `onText` gets the whole text so far after each piece
// ("" when it was taken back). The answer that counts is the last one (done), checked by the server; the page
// shows that one. A server that answers in one JSON (an older one, or tests) is read the plain way.
async function askChatStreamed(
  workspace: string | null,
  modelId: string,
  question: string,
  onText: (text: string) => void,
): Promise<ChatAnswer> {
  const path = chatPath(workspace);
  const response = await callServer(path, {
    method: "POST",
    headers: {
      Accept: `${STREAM_TYPE}, application/json`,
      "Content-Type": "application/json",
      "X-AgentZaaheen-Request": "1",
      ...ACTIVE,
    },
    body: JSON.stringify({ model_id: modelId, question }),
  });
  if (!response.ok) throw new ApiError(path, response.status, ...(await errorDetail(response)));
  if (!(response.headers.get("Content-Type") ?? "").startsWith(STREAM_TYPE) || response.body === null) {
    const parsed = ChatAnswer.safeParse(await response.json());
    if (!parsed.success) throw new ApiError(path, null);
    return parsed.data;
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let text = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true }).replaceAll("\r\n", "\n");
    let end = buffer.indexOf("\n\n");
    while (end !== -1) {
      const found = streamEvent(buffer.slice(0, end));
      buffer = buffer.slice(end + 2);
      end = buffer.indexOf("\n\n");
      if (found === null) continue;
      if (found.event === "delta") {
        const delta = StreamDelta.safeParse(found.data);
        if (delta.success) {
          text += delta.data.text;
          onText(text);
        }
      } else if (found.event === "reset") {
        text = "";
        onText(text);
      } else if (found.event === "done") {
        void reader.cancel();
        const parsed = ChatAnswer.safeParse(found.data);
        if (!parsed.success) throw new ApiError(path, null);
        return parsed.data;
      } else if (found.event === "error") {
        void reader.cancel();
        const failed = StreamError.safeParse(found.data);
        throw new ApiError(path, failed.success ? failed.data.status : null, failed.success ? failed.data.code : null);
      }
    }
  }
  throw new ApiError(path, null); // the stream ended with no answer (the connection dropped)
}

async function getJson<T>(path: string, schema: z.ZodType<T>): Promise<T> {
  const response = await callServer(path, { headers: { Accept: "application/json", ...ACTIVE } });
  if (!response.ok) throw new ApiError(path, response.status, ...(await errorDetail(response)));
  const parsed = schema.safeParse(await response.json());
  if (!parsed.success) throw new ApiError(path, null);
  return parsed.data;
}

const workspacePath = (slug: string) => `/api/workspaces/${encodeURIComponent(slug)}`;
const alertKeyPath = (setting: AlertSetting) => `/api/alert-keys/${encodeURIComponent(setting)}`;
const serviceKeyPath = (setting: ServiceSetting) => `/api/service-keys/${encodeURIComponent(setting)}`;
const proposalPath = (slug: string, id: string) => `${workspacePath(slug)}/proposals/${encodeURIComponent(id)}`;
const lessonPath = (slug: string, id: string) => `${workspacePath(slug)}/lessons/${encodeURIComponent(id)}`;
const publishingPath = (slug: string) => `${workspacePath(slug)}/publishing`;
const draftPath = (slug: string, id: string) => `${workspacePath(slug)}/email-drafts/${encodeURIComponent(id)}`;
const agentPath = (slug: string, agentId: string) => `${workspacePath(slug)}/agents/${encodeURIComponent(agentId)}`;
const agentSchedulePath = (slug: string, id: string) =>
  `${workspacePath(slug)}/agents/${encodeURIComponent(id)}/schedule`;
const chainPath = (slug: string, id?: string) =>
  `${workspacePath(slug)}/chains${id === undefined ? "" : `/${encodeURIComponent(id)}`}`;
const folderPath = (slug: string, id?: string) =>
  `${workspacePath(slug)}/folders${id === undefined ? "" : `/${encodeURIComponent(id)}`}`;
const connectionPath = (slug: string, connector: string) =>
  `/api/connections/${encodeURIComponent(slug)}/${encodeURIComponent(connector)}`;
const archivedPath = (slug: string) => `/api/archived/${encodeURIComponent(slug)}`;
const modelHostPath = (label: string) => `/api/model-hosts/${encodeURIComponent(label)}`;

export const api = {
  projects: () => getJson("/api/workspaces", z.array(ProjectSummary)),
  project: (id: string) => getJson(`/api/workspaces/${encodeURIComponent(id)}`, ProjectDetail),
  models: async () => (await getJson("/api/models", ModelList)).models,
  registry: () => getJson("/api/registry", RegistryPage),
  // The registry switches (ADR-030): each answers with the page as it now stands. Nothing here switches on.
  switchOff: (kind: Kind, id: string) => postJson("/api/registry/switch-off", { kind, id }, RegistryPage),
  requestOn: (kind: Kind, id: string) => postJson("/api/registry/requests", { kind, id }, RegistryPage),
  withdraw: (requestId: string) =>
    postJson(`/api/registry/requests/${encodeURIComponent(requestId)}/withdraw`, {}, RegistryPage),
  refuse: (requestId: string) =>
    postJson(`/api/registry/requests/${encodeURIComponent(requestId)}/refuse`, {}, RegistryPage),
  // Approving: options for one request, Windows Hello signs, the server checks the signature.
  approveOptions: async (requestId: string) =>
    (await postJson(`/api/registry/requests/${encodeURIComponent(requestId)}/approve/options`, {}, PasskeyOptions))
      .options,
  approve: (requestId: string, credential: unknown) =>
    postJson(`/api/registry/requests/${encodeURIComponent(requestId)}/approve`, { credential }, RegistryPage),
  passkey: () => getJson("/api/passkey", PasskeyStatus),
  roles: () => getJson("/api/roles", z.array(RoleChoice)),
  agents: (slug: string) => getJson(`${workspacePath(slug)}/agents`, WorkspaceAgents),
  giveAgent: (slug: string, roleId: string) =>
    postJson(`${workspacePath(slug)}/agents`, { role_id: roleId }, WorkspaceAgents),
  setAgent: (slug: string, agentId: string, change: SwitchChange, credential?: unknown) =>
    postJson(agentPath(slug, agentId), { ...change, credential }, WorkspaceAgents),
  agentOptions: async (slug: string, agentId: string, change: SwitchChange) =>
    (await postJson(`${agentPath(slug, agentId)}/options`, change, PasskeyOptions)).options,
  setWorkspace: (slug: string, change: SwitchChange, credential?: unknown) =>
    postJson(`${workspacePath(slug)}/settings`, { ...change, credential }, WorkspaceAgents),
  workspaceOptions: async (slug: string, change: SwitchChange) =>
    (await postJson(`${workspacePath(slug)}/settings/options`, change, PasskeyOptions)).options,
  // A newer copy of its role: answers `agents.needs_passkey` until Windows Hello signs exactly that copy.
  updateAgentRole: (slug: string, agentId: string, version: string, credential?: unknown) =>
    postJson(`${agentPath(slug, agentId)}/role`, { version, credential }, WorkspaceAgents),
  agentRoleOptions: async (slug: string, agentId: string, version: string) =>
    (await postJson(`${agentPath(slug, agentId)}/role/options`, { version }, PasskeyOptions)).options,
  // Custom MCP tools: giving one answers `agent_tools.needs_passkey` until Windows Hello signs exactly it.
  agentTools: (slug: string) => getJson(`${workspacePath(slug)}/agent-tools`, z.array(ToolChoice)),
  giveTool: (slug: string, agentId: string, giving: Giving, credential?: unknown) =>
    postJson(`${agentPath(slug, agentId)}/tools`, { ...giving, credential }, WorkspaceAgents),
  toolOptions: async (slug: string, agentId: string, giving: Giving) =>
    (await postJson(`${agentPath(slug, agentId)}/tools/options`, giving, PasskeyOptions)).options,
  takeTool: (slug: string, agentId: string, tool: { server_id: string; tool: string }) =>
    postJson(`${agentPath(slug, agentId)}/tools/remove`, tool, WorkspaceAgents),
  // Giving an agent a task: kept and worked in the background; its tasks with their answers.
  askAgent: async (slug: string, agentId: string, task: string) =>
    (await postJson(`${agentPath(slug, agentId)}/ask`, { task }, Asked)).verdict,
  agentTasks: (slug: string, agentId: string) => getJson(`${agentPath(slug, agentId)}/tasks`, AgentTasks),
  agentStatus: async (slug: string) => (await getJson(`${workspacePath(slug)}/agent-status`, AgentStatuses)).agents,
  // Agent chains: create, edit, resume and remove answer `chain.needs_passkey` until Windows Hello signs exactly
  // that change (the options are made for the same name, task and steps); pausing and running never ask.
  chains: (slug: string) => getJson(chainPath(slug), ChainsOut),
  createChain: (slug: string, chain: ChainIn, credential?: unknown) =>
    postJson(chainPath(slug), { ...chain, credential }, ChainsOut),
  editChain: (slug: string, id: string, chain: ChainIn, credential?: unknown) =>
    sendJson("PATCH", chainPath(slug, id), { ...chain, credential }, ChainsOut),
  pauseChain: (slug: string, id: string) => postJson(`${chainPath(slug, id)}/pause`, {}, ChainsOut),
  resumeChain: (slug: string, id: string, credential?: unknown) =>
    postJson(`${chainPath(slug, id)}/resume`, { credential }, ChainsOut),
  removeChain: (slug: string, id: string, credential?: unknown) =>
    postJson(`${chainPath(slug, id)}/remove`, { credential }, ChainsOut),
  runChain: async (slug: string, id: string) => (await postJson(`${chainPath(slug, id)}/run`, {}, ChainStarted)).verdict,
  chainOptions: async (slug: string, change: ChainChange, chainId?: string, chain?: ChainIn) =>
    (await postJson(`${chainPath(slug)}/options`, { change, chain_id: chainId, chain }, PasskeyOptions)).options,
  // A single agent's schedule: signed like a chain's, for exactly that time, those days, on or off, and the task.
  agentSchedules: (slug: string) => getJson(`${workspacePath(slug)}/agent-schedules`, AgentSchedulesOut),
  setAgentSchedule: (slug: string, id: string, schedule: AgentScheduleIn, credential?: unknown) =>
    sendJson("PUT", agentSchedulePath(slug, id), { schedule, credential }, AgentSchedulesOut),
  agentScheduleOptions: async (slug: string, id: string, schedule: AgentScheduleIn) =>
    (await postJson(`${agentSchedulePath(slug, id)}/options`, { schedule }, PasskeyOptions)).options,
  // A project's whole setup, signed once: exactly this brief, these documents, agents, schedules, cap and the Board.
  projectSetup: (slug: string) => getJson(`${workspacePath(slug)}/setup`, SetupOut),
  approveSetup: (slug: string, setup: ProjectSetupIn, credential?: unknown) =>
    sendJson("PUT", `${workspacePath(slug)}/setup`, { setup, credential }, SetupOut),
  setupOptions: async (slug: string, setup: ProjectSetupIn) =>
    (await postJson(`${workspacePath(slug)}/setup/options`, { setup }, PasskeyOptions)).options,
  // A chain's schedule (null clears it): signed like an edit, for exactly that time and those days.
  setChainSchedule: (slug: string, id: string, schedule: ChainSchedule | null, credential?: unknown) =>
    sendJson("PUT", `${chainPath(slug, id)}/schedule`, { schedule, credential }, ChainsOut),
  chainScheduleOptions: async (slug: string, id: string, schedule: ChainSchedule | null) =>
    (await postJson(`${chainPath(slug)}/options`, { change: "schedule", chain_id: id, schedule }, PasskeyOptions))
      .options,
  // Chain results (ADR-049 slice d): an owner or admin accepts one or sets it aside, once; no passkey (nothing
  // leaves). Answers the fresh list.
  chainResults: (slug: string) => getJson(`${workspacePath(slug)}/chain-results`, ChainResults),
  decideChainResult: (slug: string, id: string, decision: ChainDecision) =>
    postJson(`${workspacePath(slug)}/chain-results/${encodeURIComponent(id)}/decide`, { decision }, ChainResults),
  // Publishing (ADR-SEC-024): the set-up is the owner's with their passkey (`publisher.needs_passkey` until it is
  // signed); a preview says why not, or gives the exact file whose digest the passkey then signs.
  publishing: (slug: string) => postJson(`${publishingPath(slug)}/read`, {}, PublishingPage),
  connectPublisher: (slug: string, input: PublisherInput, credential?: unknown) =>
    postJson(`${publishingPath(slug)}/connect`, { ...input, credential }, PublishingPage),
  connectPublisherOptions: async (slug: string, input: PublisherInput) =>
    (await postJson(`${publishingPath(slug)}/connect/options`, input, PasskeyOptions)).options,
  setPublisherFolder: (slug: string, folder: string, credential?: unknown) =>
    postJson(`${publishingPath(slug)}/folder`, { folder, credential }, PublishingPage),
  publisherFolderOptions: async (slug: string, folder: string) =>
    (await postJson(`${publishingPath(slug)}/folder/options`, { folder }, PasskeyOptions)).options,
  disconnectPublisher: (slug: string) => postJson(`${publishingPath(slug)}/disconnect`, {}, PublishingPage),
  publishPreview: (slug: string, id: string) =>
    postJson(`${publishingPath(slug)}/results/${encodeURIComponent(id)}/preview`, {}, PublishPreview),
  publishOptions: (slug: string, id: string, digest: string) =>
    postJson(`${publishingPath(slug)}/results/${encodeURIComponent(id)}/options`, { digest }, PublishOptions),
  publishResult: (slug: string, id: string, digest: string, credential: unknown) =>
    postJson(`${publishingPath(slug)}/results/${encodeURIComponent(id)}/publish`, { digest, credential }, Published),
  // Look on GitHub now for unclear ones: `says` is always what came of it, even "too early to tell".
  checkPublications: (slug: string) => postJson(`${publishingPath(slug)}/check`, {}, PublicationsChecked),
  closePublicationOptions: (slug: string, id: string) =>
    postJson(`${publishingPath(slug)}/publications/${encodeURIComponent(id)}/close/options`, {}, PublishOptions),
  closePublication: (slug: string, id: string, credential: unknown) =>
    postJson(`${publishingPath(slug)}/publications/${encodeURIComponent(id)}/close`, { credential }, Published),
  notifications: () => getJson("/api/notifications", Notifications),
  // Marks ended tasks seen: these, or every one of the workspace (no ids).
  tasksSeen: async (slug: string, taskIds?: string[]) =>
    (await postJson(`${workspacePath(slug)}/tasks/seen`, taskIds === undefined ? {} : { task_ids: taskIds }, Seen))
      .marked,
  agentAnswers: (slug: string, agentId: string) => getJson(`${agentPath(slug, agentId)}/answers`, AgentAnswers),
  // Proposals: approving needs Windows Hello for that one proposal; rejecting and proposing again do not.
  proposals: async (slug: string) => (await getJson(`${workspacePath(slug)}/proposals`, Proposals)).proposals,
  // The project's message board, every channel.
  board: async (slug: string) => (await getJson(`${workspacePath(slug)}/board`, Board)).messages,
  // The Chairman's own message (F14 slice 2b): in a channel, or answering a conversation (which reopens it).
  postToBoard: async (slug: string, message: BoardPost) =>
    (await postJson(`${workspacePath(slug)}/board`, message, BoardPosted)).message,
  // The morning email reports in full (a POST: the waiting emails' senders and subjects are a customer's
  // words), for owners and admins only; everyone else gets 403 and keeps the counts.
  readEmailReports: async (slug: string) =>
    (await postJson(`${workspacePath(slug)}/board/email-reports/read`, {}, Board)).messages,
  // The same reports for anyone in the workspace: their counts only (the waiting emails are cut).
  emailReportCounts: async (slug: string) => (await getJson(`${workspacePath(slug)}/board/email-reports`, Board)).messages,
  proposalOptions: async (slug: string, id: string) =>
    (await postJson(`${proposalPath(slug, id)}/options`, {}, PasskeyOptions)).options,
  approveProposal: (slug: string, id: string, credential: unknown) =>
    postJson(`${proposalPath(slug, id)}/approve`, { credential }, Decided),
  rejectProposal: (slug: string, id: string) => postJson(`${proposalPath(slug, id)}/reject`, {}, Decided),
  proposeAgain: (slug: string, id: string) => postJson(`${proposalPath(slug, id)}/again`, {}, Decided),
  // Email drafts (ADR-045 E4): the count for all; the drafts (a POST: they hold a customer's words) for owners
  // and admins. Edit makes a new proposal; reject and copy are at once. Nothing is ever sent from here.
  emailsWaiting: (slug: string) => getJson(`${workspacePath(slug)}/emails-waiting`, EmailsWaiting),
  // The Email tab's list (a POST: it names the senders) and a mark: Dealt with or Not important takes the email and
  // its repeats off the list and Home's Action required; the email's class never changes.
  emailsNeedsYou: (slug: string) => postJson(`${workspacePath(slug)}/emails/needs-you/read`, {}, NeedsYou),
  // An Outlook connection's shared mailboxes (ADR-SEC-020): add and remove answer `email_shared.needs_passkey`
  // until Windows Hello signs exactly that change; any other answer is a result with plain words.
  emailsShared: (slug: string) => postJson(`${workspacePath(slug)}/emails/shared/read`, {}, SharedMailboxes),
  sharedOptions: async (slug: string, change: SharedChange, kind: "add" | "remove") =>
    (await postJson(`${workspacePath(slug)}/emails/shared/options`, { ...change, change: kind }, PasskeyOptions))
      .options,
  addShared: (slug: string, change: SharedChange, credential?: unknown) =>
    postJson(`${workspacePath(slug)}/emails/shared/add`, { ...change, credential }, SharedResult),
  removeShared: (slug: string, change: SharedChange, credential?: unknown) =>
    postJson(`${workspacePath(slug)}/emails/shared/remove`, { ...change, credential }, SharedResult),
  // ``lessonId``: the mark follows a lesson's suggestion ("Mark it"), so the lesson counts it as used and helpful.
  markEmail: (slug: string, id: string, mark: EmailMark, lessonId?: string) =>
    postJson(
      `${workspacePath(slug)}/emails/${encodeURIComponent(id)}/mark`,
      lessonId === undefined ? { mark } : { mark, lesson_id: lessonId },
      NeedsYou,
    ),
  // What the agents learned (ADR-050 slice 1): owners and admins only (members get 403). No passkey: slice 1 makes
  // only trusted lessons, and a lesson only suggests. Accept and switch on answer 409 `lesson.evidence_gone` when the
  // marks behind it were taken back; accept with edited words answers 422 `lesson.text_refused` when refused.
  lessons: (slug: string) => postJson(`${workspacePath(slug)}/lessons/read`, {}, Lessons),
  lessonEvidence: async (slug: string, id: string) =>
    (await postJson(`${lessonPath(slug, id)}/evidence/read`, {}, LessonEvidence)).items,
  acceptLesson: (slug: string, id: string, text: string | null = null, credential?: unknown) =>
    postJson(`${lessonPath(slug, id)}/accept`, credential === undefined ? { text } : { text, credential }, Lesson),
  // An untrusted lesson (the Board reviewer's words): only the owner accepts it, with their passkey (403
  // `lesson.owner_passkey` otherwise). Windows Hello signs exactly this lesson and these words.
  acceptLessonOptions: async (slug: string, id: string, text: string | null = null) =>
    (await postJson(`${lessonPath(slug, id)}/accept/options`, { text }, PasskeyOptions)).options,
  // "Teach your agents": an owner's or admin's own sentence for one role (or the chat's email replies); it is on at
  // once. 422 `lesson.text_refused` or `lesson.unknown_role`.
  teachLesson: (slug: string, appliesTo: string, text: string) =>
    postJson(`${workspacePath(slug)}/lessons/teach`, { applies_to: appliesTo, text }, Lesson),
  setLessonAside: (slug: string, id: string) => postJson(`${lessonPath(slug, id)}/set-aside`, {}, Lesson),
  switchLessonOff: (slug: string, id: string) => postJson(`${lessonPath(slug, id)}/switch-off`, {}, Lesson),
  switchLessonOn: (slug: string, id: string) => postJson(`${lessonPath(slug, id)}/switch-on`, {}, Lesson),
  deleteLesson: async (slug: string, id: string) => {
    await postJson(`${lessonPath(slug, id)}/delete`, {}, LessonDeleted);
  },
  exportLessons: (slug: string) =>
    postDownload(
      `${workspacePath(slug)}/lessons/export`,
      `lessons-${slug}-${new Date().toISOString().slice(0, 10)}.json`,
    ),
  // "Not this one": this email is not like the lesson says; the lesson counts it against itself.
  dismissLesson: async (slug: string, id: string, messageId: string) => {
    await postJson(`${lessonPath(slug, id)}/dismiss`, { message_id: messageId }, LessonDismissed);
  },
  // Undo (``markedAt``: the click's moment) takes back only that click's marks; Unmark on the "Marked" list (no
  // moment) takes back the group's marks on the emails that list shows. They wait for a person again.
  unmarkEmail: (slug: string, id: string, markedAt: string | null = null) =>
    postJson(
      `${workspacePath(slug)}/emails/${encodeURIComponent(id)}/unmark`,
      markedAt === null ? {} : { marked_at: markedAt },
      NeedsYou,
    ),
  emailsMarked: (slug: string) => postJson(`${workspacePath(slug)}/emails/marked/read`, {}, Marked),
  // Mark all as Not important (19 Dec): signed with the person's own passkey for exactly this project, this mark and
  // `before` (the list's `as_of`, sent back as the server wrote it). Undo names the press's moment.
  markAllOptions: async (slug: string, before: string) =>
    (
      await postJson(
        `${workspacePath(slug)}/emails/mark-all/options`,
        { mark: "not_important", before },
        PasskeyOptions,
      )
    ).options,
  markAll: (slug: string, before: string, credential: unknown) =>
    postJson(`${workspacePath(slug)}/emails/mark-all`, { mark: "not_important", before, credential }, MarkedAll),
  undoMarkAll: (slug: string, markedAt: string) =>
    postJson(`${workspacePath(slug)}/emails/mark-all/undo`, { marked_at: markedAt }, NeedsYou),
  emailsRecent: (slug: string) => postJson(`${workspacePath(slug)}/emails/recent/read`, {}, Recent),
  emailDraftCount: async (slug: string) => (await getJson(`${workspacePath(slug)}/email-drafts`, EmailDrafts)).waiting,
  emailDrafts: (slug: string) => postJson(`${workspacePath(slug)}/email-drafts/read`, {}, EmailDrafts),
  editEmailDraft: (slug: string, id: string, body: string) =>
    postJson(`${draftPath(slug, id)}/edit`, { body }, DraftStepped),
  // A person's own reply to one email (ADR-SEC-002 amendment d): the words only. Who it goes to, the thread and the
  // mailbox it goes from are the stored email's; it waits under Email reply drafts for approve and send (a passkey).
  writeEmailReply: (slug: string, emailId: string, body: string) =>
    postJson(`${workspacePath(slug)}/emails/${encodeURIComponent(emailId)}/reply-draft`, { body }, DraftStepped),
  rejectEmailDraft: (slug: string, id: string) => postJson(`${draftPath(slug, id)}/reject`, {}, DraftStepped),
  emailDraftCopied: (slug: string, id: string) => postJson(`${draftPath(slug, id)}/copied`, {}, DraftStepped),
  // Approve and send (ADR-SEC-002): options say why not, or sign exactly that reply; send runs every rule again.
  emailSends: (slug: string) => postJson(`${workspacePath(slug)}/email-sends/read`, {}, EmailSends),
  sendOptions: (slug: string, id: string) => postJson(`${draftPath(slug, id)}/send/options`, {}, SendOptions),
  sendDraft: (slug: string, id: string, credential: unknown) =>
    postJson(`${draftPath(slug, id)}/send`, { credential }, SendResult),
  // Letting an agent draft email replies: answers `tool_grant.needs_passkey` until Windows Hello signs exactly it.
  emailDraftGrants: async (slug: string) =>
    (await getJson(`${workspacePath(slug)}/email-draft-grants`, DraftGrants)).agents,
  emailDraftGrantOptions: async (slug: string, agentId: string) =>
    (await postJson(`${agentPath(slug, agentId)}/email-draft/options`, {}, PasskeyOptions)).options,
  giveEmailDraft: async (slug: string, agentId: string, credential: unknown) =>
    (await postJson(`${agentPath(slug, agentId)}/email-draft`, { credential }, DraftGrants)).agents,
  takeEmailDraft: async (slug: string, agentId: string) =>
    (await postJson(`${agentPath(slug, agentId)}/email-draft/remove`, {}, DraftGrants)).agents,
  // A project's email triage lists (POSTs: they name the person, and VIP senders are addresses). A change that
  // lowers the ladder answers `email_settings.needs_passkey` until Windows Hello signs exactly those lists.
  emailSettings: (slug: string) => postJson(`${workspacePath(slug)}/email-settings/read`, {}, EmailSettings),
  emailSettingsOptions: async (slug: string, lists: TriageLists) =>
    (await postJson(`${workspacePath(slug)}/email-settings/options`, lists, PasskeyOptions)).options,
  saveEmailSettings: (slug: string, lists: TriageLists, credential?: unknown) =>
    postJson(`${workspacePath(slug)}/email-settings`, { ...lists, credential }, EmailSettings),
  // A project's Board approvals (POSTs: they name the person). Switching on, a higher limit or a kind put back
  // answers `board.needs_passkey` until Windows Hello signs exactly that change; the opposite needs none.
  boardApprovals: (slug: string) => postJson(`${workspacePath(slug)}/board-approvals/read`, {}, BoardApprovals),
  boardApprovalsOptions: async (slug: string, change: BoardSwitch) =>
    (await postJson(`${workspacePath(slug)}/board-approvals/options`, change, PasskeyOptions)).options,
  setBoardApprovals: (slug: string, change: BoardSwitch, credential?: unknown) =>
    postJson(`${workspacePath(slug)}/board-approvals`, { ...change, credential }, BoardApprovals),
  // Another look at emails the model never classified (POSTs: they name the person). Asking is an admin's.
  emailRetriage: (slug: string) => postJson(`${workspacePath(slug)}/email-retriage/read`, {}, EmailRetriage),
  askEmailRetriage: (slug: string) => postJson(`${workspacePath(slug)}/email-retriage`, {}, EmailRetriage),
  // Removing a project: each answers `workspaces.needs_passkey` until Windows Hello signs that exact change.
  archive: (slug: string, credential?: unknown) =>
    postJson(`${workspacePath(slug)}/archive`, { credential }, ArchiveResult),
  archiveOptions: async (slug: string) =>
    (await postJson(`${workspacePath(slug)}/archive/options`, {}, PasskeyOptions)).options,
  archived: () => getJson("/api/archived", ArchivedList),
  restore: (slug: string, credential?: unknown) =>
    postJson(`${archivedPath(slug)}/restore`, { credential }, ArchivedList),
  restoreOptions: async (slug: string) =>
    (await postJson(`${archivedPath(slug)}/restore/options`, {}, PasskeyOptions)).options,
  erase: (slug: string, credential?: unknown) => postJson(`${archivedPath(slug)}/erase`, { credential }, ArchivedList),
  eraseOptions: async (slug: string) =>
    (await postJson(`${archivedPath(slug)}/erase/options`, {}, PasskeyOptions)).options,
  // Folders on this laptop (F18): picking, Local only and unblocking each answer `folders.needs_passkey`
  // until Windows Hello signs that exact change; Off and disconnecting need no signature.
  folders: (slug: string) => getJson(folderPath(slug), Folders),
  pickFolder: (slug: string, path: string, setting: FolderSetting, credential?: unknown) =>
    postJson(folderPath(slug), { path, setting, credential }, Folder),
  pickFolderOptions: async (slug: string, path: string, setting: FolderSetting) =>
    (await postJson(`${folderPath(slug)}/options`, { path, setting }, PasskeyOptions)).options,
  folderSetting: (slug: string, id: string, setting: FolderSetting, credential?: unknown) =>
    postJson(`${folderPath(slug, id)}/setting`, { setting, credential }, Folders),
  folderSettingOptions: async (slug: string, id: string, setting: FolderSetting) =>
    (await postJson(`${folderPath(slug, id)}/setting/options`, { setting }, PasskeyOptions)).options,
  unblockFile: (slug: string, id: string, name: string, credential?: unknown) =>
    postJson(`${folderPath(slug, id)}/unblock`, { name, credential }, Folders),
  unblockFileOptions: async (slug: string, id: string, name: string) =>
    (await postJson(`${folderPath(slug, id)}/unblock/options`, { name }, PasskeyOptions)).options,
  removeFolder: (slug: string, id: string) => deleteJson(folderPath(slug, id), Folders),
  browseFolder: (slug: string, id: string, path: string) =>
    getJson(`${folderPath(slug, id)}/list?path=${encodeURIComponent(path)}`, FolderListing),
  readFile: (slug: string, id: string, path: string) =>
    getJson(`${folderPath(slug, id)}/read?path=${encodeURIComponent(path)}`, FolderText),
  searchFolder: (slug: string, id: string, q: string) =>
    getJson(`${folderPath(slug, id)}/search?q=${encodeURIComponent(q)}`, FolderSearch),
  leftLaptop: (slug: string) => getJson(`${workspacePath(slug)}/left-laptop`, LeftLaptop),
  // Adding a project: no Windows Hello (nothing in a new project runs or spends).
  repos: () => getJson("/api/github/repos", RepoList),
  addProject: (name: string, repo: string | null) => postJson("/api/workspaces", { name, repo }, AddedProject),
  profile: (slug: string) => getJson(`${workspacePath(slug)}/profile`, Profile),
  // The scout only reads and advises, so asking needs no Windows Hello.
  scout: (slug: string) => getJson(`${workspacePath(slug)}/scout`, ScoutView),
  askScout: (slug: string) => postJson(`${workspacePath(slug)}/scout`, {}, ScoutView),
  // Daily summaries: read-only, and "make now" only reads and saves (nothing is sent).
  summaries: () => getJson("/api/summaries", BoardSummaries),
  workspaceSummaries: (slug: string) => getJson(`${workspacePath(slug)}/summaries`, WorkspaceSummaries),
  briefings: () => getJson("/api/briefings", Briefings),
  makeSummaries: () => postJson("/api/summaries/make", {}, Made),
  // The date picker (V1 review 4): the days that have one, and exactly one chosen day.
  summaryDays: () => getJson("/api/summaries/days", DaysWithData),
  summariesOn: (day: string) => getJson(`/api/summaries/day/${encodeURIComponent(day)}`, BoardSummaries),
  workspaceSummaryDays: (slug: string) => getJson(`${workspacePath(slug)}/summaries/days`, DaysWithData),
  workspaceSummaryOn: (slug: string, day: string) =>
    getJson(`${workspacePath(slug)}/summaries/day/${encodeURIComponent(day)}`, WorkspaceSummaryOn),
  briefingDays: () => getJson("/api/briefings/days", DaysWithData),
  briefingOn: (day: string) => getJson(`/api/briefings/day/${encodeURIComponent(day)}`, BriefingOn),
  // The timeline (V1 review 5): one day's changes; without a day, today.
  activity: (day?: string) =>
    getJson(day === undefined ? "/api/activity" : `/api/activity?day=${encodeURIComponent(day)}`, BoardActivity),
  workspaceActivity: (slug: string, day?: string) =>
    getJson(
      day === undefined
        ? `${workspacePath(slug)}/activity`
        : `${workspacePath(slug)}/activity?day=${encodeURIComponent(day)}`,
      WorkspaceActivity,
    ),
  // The Logs page: read-only.
  logs: (filters: LogFilters) => getJson(logsPath(filters), LogsPage),
  // The Claude key: saving answers `claude_key.needs_passkey` until Windows Hello signs that exact save.
  claudeKey: () => getJson("/api/claude-key", ClaudeKeyStatus),
  saveClaudeKey: (key: string, credential?: unknown) =>
    postJson("/api/claude-key", { key, credential }, ClaudeKeyStatus),
  claudeKeyOptions: async (key: string) =>
    (await postJson("/api/claude-key/options", { key }, PasskeyOptions)).options,
  // The OpenAI key (the chat's GPT, V1-REVIEW item 7): saved the same way as the Claude key.
  openaiKey: () => getJson("/api/openai-key", ClaudeKeyStatus),
  saveOpenAIKey: (key: string, credential?: unknown) =>
    postJson("/api/openai-key", { key, credential }, ClaudeKeyStatus),
  openaiKeyOptions: async (key: string) =>
    (await postJson("/api/openai-key/options", { key }, PasskeyOptions)).options,
  // The one-time notice that a cloud model's questions and facts go to Anthropic or OpenAI: the menu after.
  acceptCloudNotice: async (modelId: string) =>
    (await postJson(`/api/chat/cloud/${encodeURIComponent(modelId)}/accept`, {}, ModelList)).models,
  // The server access token: two parts, saved the same way as the Claude key.
  serverToken: () => getJson("/api/server-token", ServerTokenStatus),
  saveServerToken: (client_id: string, client_secret: string, credential?: unknown) =>
    postJson("/api/server-token", { client_id, client_secret, credential }, ServerTokenStatus),
  serverTokenOptions: async (client_id: string, client_secret: string) =>
    (await postJson("/api/server-token/options", { client_id, client_secret }, PasskeyOptions)).options,
  // Our server model's own key: one part, saved the same way as the Claude key.
  modelKey: () => getJson("/api/model-key", ModelKeyStatus),
  saveModelKey: (key: string, credential?: unknown) =>
    postJson("/api/model-key", { key, credential }, ModelKeyStatus),
  modelKeyOptions: async (key: string) =>
    (await postJson("/api/model-key/options", { key }, PasskeyOptions)).options,
  // The tenant's settings: changing them answers `settings.needs_passkey` until Windows Hello signs exactly them.
  settings: () => getJson("/api/settings", TenantSettings),
  // The tenant's model hosts (ADR-046 slice 4): test, add (signed), mark private (the owner, signed),
  // take the trust away, move a job (signed), remove. Each answers with the list as it now stands.
  modelHosts: () => getJson("/api/model-hosts", ModelHosts),
  testModelHost: (draft: HostDraftInput) => postJson("/api/model-hosts/test", draft, HostTest),
  retestModelHost: (label: string) => postJson(`${modelHostPath(label)}/test`, {}, HostTest),
  addModelHost: (draft: HostDraftInput, credential?: unknown) =>
    postJson("/api/model-hosts", { ...draft, credential }, ModelHosts),
  addModelHostOptions: async (draft: HostDraftInput) =>
    (await postJson("/api/model-hosts/options", draft, PasskeyOptions)).options,
  trustModelHost: (label: string, attested: boolean, credential?: unknown) =>
    postJson(`${modelHostPath(label)}/trust`, { attested, credential }, ModelHosts),
  trustModelHostOptions: async (label: string, attested: boolean) =>
    (await postJson(`${modelHostPath(label)}/trust/options`, { attested }, PasskeyOptions)).options,
  distrustModelHost: (label: string) => postJson(`${modelHostPath(label)}/distrust`, {}, ModelHosts),
  removeModelHost: (label: string) => postJson(`${modelHostPath(label)}/remove`, {}, ModelHosts),
  moveModelJob: (job: ModelJob, label: string, credential?: unknown) =>
    postJson(`/api/model-jobs/${encodeURIComponent(job)}`, { label, credential }, ModelHosts),
  moveModelJobOptions: async (job: ModelJob, label: string) =>
    (await postJson(`/api/model-jobs/${encodeURIComponent(job)}/options`, { label }, PasskeyOptions)).options,
  // The customer-name check (G24): turn it on (an admin, no passkey: more names only hold back more), read a
  // project's Paddle and Stripe again, or add names typed one per line (turned into codes at once, never kept).
  nameCheck: () => getJson("/api/name-check", NameCheck),
  turnOnNameCheck: () => postJson("/api/name-check/turn-on", {}, NameCheck),
  refreshNames: (slug: string) => postJson(`${workspacePath(slug)}/name-check/refresh`, {}, NameCheck),
  addNames: (slug: string, names: string) => postJson(`${workspacePath(slug)}/name-check/names`, { names }, TypedNames),
  // The owner's word that there are no customer names (owner only, their own passkey), and taking it back.
  confirmNoNamesOptions: async () => (await postJson("/api/name-check/no-names/options", {}, PasskeyOptions)).options,
  confirmNoNames: (credential?: unknown) => postJson("/api/name-check/no-names/confirm", { credential }, NameCheck),
  withdrawNoNames: () => postJson("/api/name-check/no-names/withdraw", {}, NameCheck),
  // Taking names that are not customers off every project's list (owner only, their own passkey signs exactly
  // those names): typed one per line, or the names automated and own-team mail gave. Answers counts only.
  removeNamesOptions: async (names: string) =>
    (await postJson("/api/name-check/remove/options", { names }, PasskeyOptions)).options,
  removeNames: (names: string, credential?: unknown) =>
    postJson("/api/name-check/remove", { names, credential }, RemovedNames),
  removeSendersOptions: async () => (await postJson("/api/name-check/remove-senders/options", {}, PasskeyOptions)).options,
  removeSenders: (credential?: unknown) => postJson("/api/name-check/remove-senders", { credential }, RemovedNames),
  saveSettings: (values: SettingsValues, credential?: unknown) =>
    postJson("/api/settings", { ...values, credential }, TenantSettings),
  // The site address: setting, changing or clearing it (empty) answers `site.needs_passkey` until the owner's
  // own passkey signs exactly that address.
  siteAddress: () => getJson("/api/settings/site", SiteAddress),
  saveSiteAddress: (address: string, credential?: unknown) =>
    postJson("/api/settings/site", { address, credential }, SiteAddress),
  siteAddressOptions: async (address: string) =>
    (await postJson("/api/settings/site/options", { address }, PasskeyOptions)).options,
  settingsOptions: async (values: SettingsValues) =>
    (await postJson("/api/settings/options", values, PasskeyOptions)).options,
  // The alert keys: saving and removing answer `alerts.needs_passkey` until the owner's own passkey signs
  // exactly that change; a test tries the saved value once (no passkey: nothing changes).
  alertKeys: () => getJson("/api/alert-keys", AlertKeys),
  saveAlertKey: (setting: AlertSetting, value: string, checkerDb: string | null, credential?: unknown) =>
    postJson(alertKeyPath(setting), { value, checker_db: checkerDb, credential }, AlertKeys),
  alertKeyOptions: async (setting: AlertSetting, value: string, checkerDb: string | null) =>
    (await postJson(`${alertKeyPath(setting)}/options`, { value, checker_db: checkerDb }, PasskeyOptions)).options,
  removeAlertKey: (setting: AlertSetting, credential?: unknown) =>
    postJson(`${alertKeyPath(setting)}/remove`, { credential }, AlertKeys),
  removeAlertKeyOptions: async (setting: AlertSetting) =>
    (await postJson(`${alertKeyPath(setting)}/remove/options`, {}, PasskeyOptions)).options,
  testAlertKey: (setting: AlertSetting) => postJson(`${alertKeyPath(setting)}/test`, {}, AlertTest),
  // The service keys, the same way: `services.needs_passkey` until the owner's passkey signs that change.
  serviceKeys: () => getJson("/api/service-keys", ServiceKeys),
  saveServiceKey: (setting: ServiceSetting, value: string, credential?: unknown) =>
    postJson(serviceKeyPath(setting), { value, credential }, ServiceKeys),
  serviceKeyOptions: async (setting: ServiceSetting, value: string) =>
    (await postJson(`${serviceKeyPath(setting)}/options`, { value }, PasskeyOptions)).options,
  removeServiceKey: (setting: ServiceSetting, credential?: unknown) =>
    postJson(`${serviceKeyPath(setting)}/remove`, { credential }, ServiceKeys),
  removeServiceKeyOptions: async (setting: ServiceSetting) =>
    (await postJson(`${serviceKeyPath(setting)}/remove/options`, {}, PasskeyOptions)).options,
  testServiceKey: (setting: ServiceSetting) => postJson(`${serviceKeyPath(setting)}/test`, {}, ServiceTest),
  // Standby (ADR-047): going live answers `standby.needs_passkey` until the owner's own passkey signs it.
  standby: () => getJson("/api/standby", Standby),
  goLive: (credential?: unknown) => postJson("/api/standby/live", { credential }, Standby),
  goLiveOptions: async () => (await postJson("/api/standby/options", {}, PasskeyOptions)).options,
  // Custom MCP servers: adding is a request and a test only lists tools, so neither needs Windows Hello;
  // saving a key and approving answer `mcp.needs_passkey` until Windows Hello signs that exact change.
  mcp: () => getJson("/api/mcp", McpPage),
  addMcp: (name: string, url: string) => postJson("/api/mcp", { name, url }, McpPage),
  testMcp: (name: string) => postJson(`/api/mcp/${encodeURIComponent(name)}/test`, {}, McpPage),
  removeMcp: (name: string) => postJson(`/api/mcp/${encodeURIComponent(name)}/remove`, {}, McpPage),
  saveMcpKey: (name: string, key: string, credential?: unknown) =>
    postJson(`/api/mcp/${encodeURIComponent(name)}/key`, { key, credential }, McpPage),
  mcpKeyOptions: async (name: string, key: string) =>
    (await postJson(`/api/mcp/${encodeURIComponent(name)}/key/options`, { key }, PasskeyOptions)).options,
  approveMcp: (name: string, fingerprint: string, read_only: string[], credential?: unknown) =>
    postJson(`/api/mcp/${encodeURIComponent(name)}/approve`, { fingerprint, read_only, credential }, McpPage),
  approveMcpOptions: async (name: string, fingerprint: string, read_only: string[]) =>
    (await postJson(`/api/mcp/${encodeURIComponent(name)}/approve/options`, { fingerprint, read_only }, PasskeyOptions))
      .options,
  switchOffMcp: (name: string) => postJson(`/api/mcp/${encodeURIComponent(name)}/off`, {}, McpPage),
  // Connecting a service (F21): connect and a new key answer `connect.needs_passkey` until Windows Hello signs
  // exactly that change; disconnect and remove need no passkey (they only take power away).
  connections: () => getJson("/api/connections", ConnectionsPage),
  connectGuide: (slug: string, connector: string) => getJson(`${connectionPath(slug, connector)}/guide`, ConnectGuide),
  connectOptions: async (slug: string, connector: string, input: ConnectInput) =>
    (await postJson(`${connectionPath(slug, connector)}/options`, input, PasskeyOptions)).options,
  connect: (slug: string, connector: string, input: ConnectInput, credential?: unknown) =>
    postJson(`${connectionPath(slug, connector)}/connect`, { ...input, credential }, ConnectResult),
  rotateOptions: async (slug: string, connector: string, input: RotateInput) =>
    (await postJson(`${connectionPath(slug, connector)}/rotate/options`, input, PasskeyOptions)).options,
  rotate: (slug: string, connector: string, input: RotateInput, credential?: unknown) =>
    postJson(`${connectionPath(slug, connector)}/rotate`, { ...input, credential }, ConnectResult),
  disconnect: (slug: string, connector: string) =>
    postJson(`${connectionPath(slug, connector)}/disconnect`, {}, ConnectionsPage),
  removeConnection: (slug: string, connector: string) =>
    postJson(`${connectionPath(slug, connector)}/remove`, {}, ConnectionsPage),
  // Signing in with the customer's own OAuth app (ADR-045): start answers `connect.needs_passkey` until Windows
  // Hello signs exactly this client; finish sends back what Google returned (from the page's fragment).
  oauthOptions: async (slug: string, connector: string, input: OAuthClientInput) =>
    (await postJson(`${connectionPath(slug, connector)}/oauth/options`, input, PasskeyOptions)).options,
  oauthStart: async (slug: string, connector: string, input: OAuthClientInput, credential?: unknown) =>
    (await postJson(`${connectionPath(slug, connector)}/oauth/start`, { ...input, credential }, OAuthStarted)).url,
  oauthFinish: (back: OAuthReturn) => postJson("/api/oauth/finish", back, OAuthResult),
  // A mailbox's sender beside its reader (ADR-SEC-002): start answers `connect.needs_passkey` until Windows Hello
  // signs it; the sign-in comes back through the same finish. Disconnecting needs no passkey.
  // `input`: the sender's own OAuth app (ADR-SEC-002 amendment c) and the owner's "Also reply from shared
  // mailboxes" (Outlook, amendment b), signed too.
  senderOptions: async (slug: string, connector: string, input: SenderClientInput) =>
    (await postJson(`${connectionPath(slug, connector)}/sender/options`, input, PasskeyOptions)).options,
  senderStart: async (slug: string, connector: string, input: SenderClientInput, credential?: unknown) =>
    (await postJson(`${connectionPath(slug, connector)}/sender/start`, { ...input, credential }, OAuthStarted)).url,
  senderDisconnect: (slug: string, connector: string) =>
    postJson(`${connectionPath(slug, connector)}/sender/disconnect`, {}, SenderResult),
  // The import banner (F21 slice 7): one Windows Hello touch signs the whole list; `attest` is the owner's word,
  // per "slug/connector", for each service that allows no write probe.
  importOffers: () => getJson("/api/connections/import", ImportPage),
  importOptions: async (attest: string[]) =>
    (await postJson("/api/connections/import/options", { attest }, PasskeyOptions)).options,
  importKeys: (attest: string[], credential?: unknown) =>
    postJson("/api/connections/import", { attest, credential }, ImportResult),
  // Which project a shared account's item belongs to: saving answers `assign.needs_passkey` until the owner's own
  // passkey signs exactly that choice.
  assignments: () => getJson("/api/assignments", AssignmentsPage),
  assignOptions: async (input: AssignInput) =>
    (await postJson("/api/assignments/options", input, PasskeyOptions)).options,
  assign: (input: AssignInput, credential?: unknown) =>
    postJson("/api/assignments", { ...input, credential }, AssignmentsPage),
  // Custom plugins (ADR-041 slice 4a): uploaded for review only; the zip goes as base64 inside JSON.
  customPlugins: () => getJson("/api/plugins/custom", CustomPluginsPage),
  pluginReview: (name: string) => getJson(`/api/plugins/custom/${encodeURIComponent(name)}`, PluginReview),
  uploadPlugin: (zipBase64: string) => postJson("/api/plugins/custom", { zip_base64: zipBase64 }, CustomPluginsPage),
  removePlugin: (name: string) =>
    postJson(`/api/plugins/custom/${encodeURIComponent(name)}/remove`, {}, CustomPluginsPage),
  // Slice 4b: approve the ticked skills (Windows Hello signs that upload with exactly them); switch off.
  approvePlugin: (name: string, fingerprint: string, skills: string[], credential?: unknown) =>
    postJson(
      `/api/plugins/custom/${encodeURIComponent(name)}/approve`,
      { fingerprint, skills, credential },
      CustomPluginsPage,
    ),
  approvePluginOptions: async (name: string, fingerprint: string, skills: string[]) =>
    (
      await postJson(
        `/api/plugins/custom/${encodeURIComponent(name)}/approve/options`,
        { fingerprint, skills },
        PasskeyOptions,
      )
    ).options,
  switchOffPlugin: (name: string) =>
    postJson(`/api/plugins/custom/${encodeURIComponent(name)}/off`, {}, CustomPluginsPage),
  enrolOptions: async (code: string) =>
    (await postJson("/api/passkey/enrol/options", { code }, PasskeyOptions)).options,
  enrol: (code: string, credential: unknown) => postJson("/api/passkey/enrol", { code, credential }, PasskeyStatus),
  // Your passkeys (ADR-042): adding is a step-up with an existing passkey, then the new one made here; removing
  // answers `passkeys.needs_passkey` until a *different* passkey signs for it; renaming needs no Windows Hello.
  passkeys: () => getJson("/api/passkeys", PasskeysPage),
  addPasskeyStepUp: async () =>
    (await postJson("/api/passkeys/add/step-up-options", {}, PasskeyOptions)).options,
  addPasskeyOptions: async (credential?: unknown) =>
    (await postJson("/api/passkeys/add/options", { credential }, PasskeyOptions)).options,
  addPasskey: (name: string, credential: unknown) =>
    postJson("/api/passkeys/add", { name, credential }, PasskeysPage),
  renamePasskey: (ref: string, name: string) =>
    postJson(`/api/passkeys/${encodeURIComponent(ref)}/rename`, { name }, PasskeysPage),
  removePasskeyOptions: async (ref: string) =>
    (await postJson(`/api/passkeys/${encodeURIComponent(ref)}/remove/options`, {}, PasskeyOptions)).options,
  removePasskey: (ref: string, credential?: unknown) =>
    postJson(`/api/passkeys/${encodeURIComponent(ref)}/remove`, { credential }, PasskeysPage),
  // Members (ADR-042 slice 4): inviting, raising a role and disabling answer `members.needs_passkey` until your
  // own passkey signs exactly that change; lowering a member's role and revoking an invite need none.
  members: () => getJson("/api/members", MembersPage),
  inviteOptions: async (role: string, workspace: string | null) =>
    (await postJson("/api/members/invites/options", { role, workspace }, PasskeyOptions)).options,
  invite: (role: string, workspace: string | null, credential?: unknown) =>
    postJson("/api/members/invites", { role, workspace, credential }, InviteLink),
  revokeInvite: (ref: string) => postJson(`/api/members/invites/${encodeURIComponent(ref)}/revoke`, {}, MembersPage),
  roleOptions: async (ref: string, workspace: string | null, role: string | null) =>
    (await postJson(`/api/members/${encodeURIComponent(ref)}/role/options`, { workspace, role }, PasskeyOptions))
      .options,
  changeRole: (ref: string, workspace: string | null, role: string | null, credential?: unknown) =>
    postJson(`/api/members/${encodeURIComponent(ref)}/role`, { workspace, role, credential }, MembersPage),
  disableOptions: async (ref: string) =>
    (await postJson(`/api/members/${encodeURIComponent(ref)}/disable/options`, {}, PasskeyOptions)).options,
  disableMember: (ref: string, credential?: unknown) =>
    postJson(`/api/members/${encodeURIComponent(ref)}/disable`, { credential }, MembersPage),
  // Joining with an invite's link: open (no account yet); the token goes in the body, never the address.
  acceptOptions: async (token: string, display_name: string) =>
    (await postJson("/api/invites/accept/options", { token, display_name }, PasskeyOptions)).options,
  accept: (token: string, credential: unknown) => postJson("/api/invites/accept", { token, credential }, Accepted),
  // The first passkey on a fresh install, with no code (ADR-SEC-015): only while none exists.
  firstRunOptions: async () => (await postJson("/api/passkey/first/options", {}, PasskeyOptions)).options,
  firstRun: (credential: unknown) => postJson("/api/passkey/first", { credential }, PasskeyStatus),
  ask: askChat,
  // The same question, its answer shown as it is written (streamed chat); the final answer is the same.
  askStream: askChatStreamed,
  // The chat asks before it acts (ADR-SEC-019): the person's own answer, and Windows Hello's options for it.
  answerAsk: (askId: string, answer: AskAnswer, credential?: unknown) =>
    postJson(`/api/chat/asks/${encodeURIComponent(askId)}`, { answer, credential }, AskAnswered),
  askOptions: async (askId: string, answer: "once" | "always") =>
    (await postJson(`/api/chat/asks/${encodeURIComponent(askId)}/options`, { answer }, PasskeyOptions)).options,
  // Customize, Access: the standing "Always allow" grants, and revoking one (a member's brake).
  chatAllowGrants: async () => (await postJson("/api/chat-allow/grants/read", {}, ChatAllowGrants)).grants,
  revokeChatAllow: async (grantId: string, chat: string | null) =>
    (await postJson("/api/chat-allow/grants/revoke", { grant_id: grantId, chat }, Revoked)).verdict,
  // A conversation per project (F19 slice 3): read back the one going on; New chat ends it.
  conversation: (workspace: string | null) => getJson(`${chatPath(workspace)}/conversation`, ChatThread),
  newChat: async (workspace: string | null) => (await postJson(`${chatPath(workspace)}/new`, {}, ChatEnded)).ended,
  // Stop: the question being answered (or waiting) in this chat is dropped on the server too; nothing is kept.
  stopChat: async (workspace: string | null) =>
    (await postJson(`${chatPath(workspace)}/stop`, {}, ChatStopped)).stopped,
  // Signing in with Windows Hello, and out again (ADR-SEC-010).
  session: () => getJson("/api/session", SessionStatus),
  signInOptions: async () => (await postJson("/api/session/options", {}, PasskeyOptions)).options,
  signIn: (credential: unknown) => postJson("/api/session", { credential }, SessionStatus),
  signOut: () => postJson("/api/session/sign-out", {}, SessionStatus),
};
