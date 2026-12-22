// The Customize page's MCP tab (ADR-041): add a custom MCP server by name and
// https address, test it, save its key, approve it, switch it off, remove it.
// Adding is only a request. A test connects, lists the server's tools and
// disconnects; it sends only that server's own key, if one is saved. The tool
// names and descriptions are the server's own words, shown as plain text and
// marked as not checked. Approving shows every tool with an "only reads" tick
// (all unticked: every tool counts as acting until you say it only reads), and
// Windows Hello signs exactly that list with those ticks. If the server's tools
// later change, it is switched off until approved again. An approved server is
// given to no agent yet: that is the next step. Each server is a card; its own page holds the rest.
import { KeyRound, Plug, Power, ScanFace, Search, ShieldCheck, Trash2, TriangleAlert } from "lucide-react";
import { useState } from "react";

import { ApiError, type McpPage, type McpServer } from "../api";
import { ago } from "../format";
import { notDone } from "../outerSignIn";
import {
  BUTTON,
  BUTTON_GHOST,
  BUTTON_PRIMARY,
  FIELD_BOX,
  FIELD_BOX_INPUT,
  FIELD_BOX_LABEL,
  NOTE_ALERT,
} from "./ui/controlStyles";
import { DetailBox, ReplaceOpens } from "./ui/KeyDetail";
import { KeyTitle } from "./ui/KeySaved";
import { Panel } from "./ui/Panel";
import { type CardTone, CardGrid, DetailPage, SlickCard } from "./ui/SlickCard";

const NAME = /^[a-z][a-z0-9_-]{0,31}$/;
const MIN_KEY = 8;
const MAX_KEY = 4096;

const OUTCOME: Record<string, string> = {
  "mcp.needs_key": "It wants a key. Save its key below, then test again.",
  "mcp.key_unopened": "Its saved key could not be opened (is the vault's key file missing?), so it was not tested.",
  "mcp.no_answer": "It did not answer within 8 seconds, or its name could not be found.",
  "mcp.blocked":
    "Refused before anything was sent: the address points inside a private network, or is not a plain public https address.",
  "mcp.busy": "It said it was busy. Try again later.",
  "mcp.server_error": "It had an error of its own.",
  "mcp.refused": "It refused the request. There may be no MCP server at that address, or the key is wrong.",
  "mcp.too_big": "Its answer was too big (over 500 tools, or over 2 MB).",
  "mcp.not_mcp": "It answered, but not as an MCP server.",
};

const REFUSED: Record<string, string> = {
  "mcp.bad_name": "Use lowercase letters, digits, - or _, starting with a letter (32 at most).",
  "mcp.reserved_name": "That name belongs to something Agent Zaaheen already has. Pick another.",
  "mcp.name_taken": "A server with that name is already added (or the list of 50 is full).",
  "mcp.bad_address": "That address can't be used.",
  "mcp.unknown_server": "That server is no longer on the list.",
  "mcp.not_available": "Custom servers need the database: start the dashboard with --switches.",
  "mcp.store_unavailable": "The database did not answer. Try again in a moment.",
  "mcp.passkey_failed": "Windows Hello did not confirm it, so nothing changed.",
  "mcp.no_vault": "The vault is not ready (its master key file was not found), so keys can't be saved.",
  "mcp.bad_key": "That doesn't look like a key: 8 to 4096 characters, no spaces.",
  "mcp.not_listed": "Test it first: approving needs the list of its tools.",
  "mcp.list_changed": "Its tools changed since this page showed them. Test again and look at them before approving.",
  "mcp.unknown_tool": "A ticked tool is not in its list any more. Test again before approving.",
  "mcp.already_approved": "It is already approved.",
  "mcp.not_on": "It is not switched on.",
};

export function mcpProblem(failure: unknown): string {
  if (failure instanceof ApiError && failure.code !== null) {
    const known = REFUSED[failure.code];
    if (failure.code === "mcp.bad_address" && failure.why !== null) return `That address can't be used: ${failure.why}.`;
    if (known !== undefined) return known;
  }
  return notDone(failure instanceof ApiError ? failure.code : null, "That didn't work. Try again in a moment.");
}

function plural(count: number, one: string): string {
  return `${count} ${one}${count === 1 ? "" : "s"}`;
}

const button = BUTTON;
const primary = BUTTON_PRIMARY;

function TestResult({ server }: { server: McpServer }) {
  const { test, approval } = server;
  if (test === null) {
    return <p className="text-[13px] text-muted">Not tested yet. Test lists its tools without using any.</p>;
  }
  if (test.outcome !== "mcp.listed" || test.tools === null) {
    return (
      <p className="flex items-start gap-1.5 text-[13px] text-body">
        <TriangleAlert className="mt-0.5 size-4 shrink-0 text-warn" aria-hidden="true" />
        <span>
          Tested {ago(test.at)}: {OUTCOME[test.outcome] ?? "the test failed."}
        </span>
      </p>
    );
  }
  const skipped = test.skipped ?? 0;
  const reads = new Set(server.status === "approved" ? (approval?.read_only ?? []) : []);
  return (
    <details className="text-[13px]">
      <summary className="cursor-pointer rounded-sm text-body hover:text-ink focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand">
        Tested {ago(test.at)}: {plural(test.tools.length, "tool")}
        {test.server_name ? ` from "${test.server_name}"` : ""}
        {skipped > 0 ? ` (${plural(skipped, "tool")} left out: unusable names)` : ""}
      </summary>
      <p className="mt-2 flex items-center gap-1.5 text-xs text-untrusted">
        <TriangleAlert className="size-3.5 shrink-0 text-warn" aria-hidden="true" />
        What the server says about its tools, in its own words. Not checked.
      </p>
      <ul className="mt-1.5 flex max-h-64 flex-col gap-1.5 overflow-y-auto">
        {test.tools.map((tool) => (
          <li key={tool.name} className="rounded-md border border-line bg-well px-2.5 py-1.5">
            <span className="font-mono text-xs text-ink">{tool.name}</span>
            {server.status === "approved" && (
              <span className="ml-2 text-xs text-muted">{reads.has(tool.name) ? "only reads" : "acts"}</span>
            )}
            {tool.description !== "" && (
              <p className="line-clamp-3 text-xs whitespace-pre-line text-body" title={tool.description}>
                {tool.description}
              </p>
            )}
          </li>
        ))}
      </ul>
    </details>
  );
}

interface KeyProps {
  server: McpServer;
  canSign: boolean;
  busy: boolean;
  onSave: (key: string) => void;
}

function KeyForm({ server, canSign, busy, onSave }: KeyProps) {
  const saved = server.key_saved_at !== null;
  return (
    <div className="flex flex-col gap-2 text-[13px]">
      {server.key_saved_at !== null ? (
        <p className="inline-flex items-start gap-1.5 text-body">
          <ShieldCheck className="mt-0.5 size-4 shrink-0 text-ok" aria-hidden="true" />
          Key saved {ago(server.key_saved_at)}, locked in the vault. Only this server ever gets it.
        </p>
      ) : (
        <p className="text-muted">No key saved. Add one if the server asks for it.</p>
      )}
      {canSign ? (
        <ReplaceOpens saved={saved} openLabel={saved ? "Replace key" : "Add a key"} startOpen={false}>
          {(done) => <KeyInput server={server} busy={busy} onSave={onSave} done={done} />}
        </ReplaceOpens>
      ) : (
        <p className="text-muted">Set up your passkey first (Access tab): keys are saved with Windows Hello.</p>
      )}
    </div>
  );
}

function KeyInput({ server, busy, onSave, done }: Omit<KeyProps, "canSign"> & { done: () => void }) {
  const [key, setKey] = useState("");
  const cleaned = key.trim();
  const looksRight = cleaned.length >= MIN_KEY && cleaned.length <= MAX_KEY && !/\s/.test(cleaned);
  return (
    <form
      className="flex flex-wrap items-center gap-2"
      onSubmit={(event) => {
        event.preventDefault();
        if (!looksRight) return;
        onSave(cleaned);
        setKey(""); // never kept on the page after it is sent
        done();
      }}
    >
      <label className={`${FIELD_BOX} min-w-48 flex-1`}>
        <KeyRound className="size-4 shrink-0 text-muted" aria-hidden="true" />
        <span className="sr-only">Key for {server.name}</span>
        <input
          type="password"
          value={key}
          onChange={(event) => {
            setKey(event.target.value);
          }}
          autoComplete="off"
          spellCheck={false}
          maxLength={MAX_KEY}
          placeholder={server.key_saved_at !== null ? "Replace the key" : "Paste its key"}
          className={FIELD_BOX_INPUT}
        />
      </label>
      <button type="submit" disabled={busy || !looksRight} className={button}>
        <ScanFace className="size-4" aria-hidden="true" />
        Save key
      </button>
    </form>
  );
}

interface ApproveProps {
  server: McpServer;
  canSign: boolean;
  busy: boolean;
  onApprove: (fingerprint: string, readOnly: string[]) => void;
}

function Approve({ server, canSign, busy, onApprove }: ApproveProps) {
  const [open, setOpen] = useState(false);
  const [reads, setReads] = useState<ReadonlySet<string>>(new Set());
  const { test } = server;
  if (test?.tools == null || test.fingerprint === null) return null;
  const { tools, fingerprint } = test;
  if (!canSign) {
    return (
      <p className="text-[13px] text-muted">Set up your passkey first (Access tab): approving needs Windows Hello.</p>
    );
  }
  if (!open) {
    return (
      <div>
        <button
          type="button"
          disabled={busy}
          onClick={() => {
            setReads(new Set()); // every tool starts as acting
            setOpen(true);
          }}
          className={button}
        >
          <ShieldCheck className="size-4" aria-hidden="true" />
          Review and approve…
        </button>
      </div>
    );
  }
  return (
    <fieldset className="flex flex-col gap-2.5 rounded-md border border-line-strong bg-well p-3 text-[13px]">
      <legend className="px-1 font-medium text-ink">Approve {server.name}</legend>
      <p className="text-body">
        Tick only the tools that just read. Every tool you leave unticked counts as acting: later it can only ever
        suggest an action for you to approve. The server's own descriptions are not checked.
      </p>
      <ul className="flex max-h-64 flex-col gap-1.5 overflow-y-auto">
        {tools.map((tool) => (
          <li key={tool.name} className="rounded-md border border-line bg-panel px-2.5 py-1.5">
            <label className="flex items-start gap-2">
              <input
                type="checkbox"
                checked={reads.has(tool.name)}
                onChange={(event) => {
                  const next = new Set(reads);
                  if (event.target.checked) next.add(tool.name);
                  else next.delete(tool.name);
                  setReads(next);
                }}
                className="mt-0.5 accent-brand"
              />
              <span className="min-w-0">
                <span className="font-mono text-xs text-ink">{tool.name}</span>
                <span className="ml-2 text-xs text-muted">{reads.has(tool.name) ? "only reads" : "acts"}</span>
                {tool.description !== "" && (
                  <span className="line-clamp-3 block text-xs whitespace-pre-line text-body" title={tool.description}>
                    {tool.description}
                  </span>
                )}
              </span>
            </label>
          </li>
        ))}
      </ul>
      <p className="text-xs text-muted">
        Approving gives it to no agent yet. If its tools change later, it is switched off until you approve again.
      </p>
      <div className="flex gap-2">
        <button
          type="button"
          disabled={busy}
          onClick={() => {
            onApprove(fingerprint, tools.map((t) => t.name).filter((name) => reads.has(name)));
            setOpen(false);
          }}
          className={primary}
        >
          <ScanFace className="size-4" aria-hidden="true" />
          Approve with Windows Hello
        </button>
        <button
          type="button"
          disabled={busy}
          onClick={() => {
            setOpen(false);
          }}
          className={button}
        >
          Cancel
        </button>
      </div>
    </fieldset>
  );
}

// Each status in words on the card, never colour alone.
const STATUS: Record<McpServer["status"], { status: string; tone: CardTone }> = {
  approved: { status: "Approved · given to no agent yet", tone: "ok" },
  changed: { status: "Off: its tools changed", tone: "alert" },
  requested: { status: "Requested · not usable", tone: "warn" },
};

interface PageProps extends Omit<Props, "page" | "onAdd"> {
  server: McpServer;
  onBack: () => void;
}

// One server's own page, in place of the cards: where it is, its tools, its key, approving, and its buttons.
function ServerPage({ server, busy, canSign, onBack, onTest, onRemove, onSaveKey, onApprove, onSwitchOff }: PageProps) {
  return (
    <DetailPage
      back="All MCP servers"
      onBack={onBack}
      icon={<Plug className="size-5" strokeWidth={1.8} />}
      title={server.name}
      subtitle={STATUS[server.status].status}
    >
      {server.status === "changed" && (
        <p className={`flex items-start gap-1.5 ${NOTE_ALERT}`}>
          <TriangleAlert className="mt-0.5 size-4 shrink-0 text-alert" aria-hidden="true" />
          <span>
            Its tools changed since you approved them, so it was switched off. Look at them again and approve only if
            they are fine.
          </span>
        </p>
      )}
      <DetailBox title="Where it is">
        <p className="font-mono text-xs break-all text-ink">{server.url}</p>
        <p className="text-muted">Added {ago(server.added_at)}.</p>
        {server.status === "approved" && server.approval !== null && (
          <p>
            Approved {ago(server.approval.at)}: {plural(server.approval.read_only.length, "tool")} only read, the rest
            act.
          </p>
        )}
      </DetailBox>
      <DetailBox title="Its tools">
        <TestResult server={server} />
        <div>
          <button
            type="button"
            disabled={busy}
            onClick={() => {
              onTest(server.name);
            }}
            className={button}
          >
            <Search className="size-4" aria-hidden="true" />
            {server.test === null ? "Test" : "Test again"}
          </button>
        </div>
      </DetailBox>
      <DetailBox title="Its key">
        <KeyForm
          server={server}
          canSign={canSign}
          busy={busy}
          onSave={(key) => {
            onSaveKey(server.name, key);
          }}
        />
      </DetailBox>
      {server.status !== "approved" && server.test?.tools != null && server.test.fingerprint !== null && (
        <DetailBox title="Approve">
          <Approve
            server={server}
            canSign={canSign}
            busy={busy}
            onApprove={(fingerprint, readOnly) => {
              onApprove(server.name, fingerprint, readOnly);
            }}
          />
        </DetailBox>
      )}
      <div className="flex flex-wrap items-center gap-2">
        {server.status !== "requested" && (
          <button
            type="button"
            disabled={busy}
            aria-label={`Switch off ${server.name}`}
            onClick={() => {
              onSwitchOff(server.name);
            }}
            className={button}
          >
            <Power className="size-4" aria-hidden="true" />
            Switch off
          </button>
        )}
        <button
          type="button"
          disabled={busy}
          aria-label={`Remove ${server.name}`}
          onClick={() => {
            onRemove(server.name);
          }}
          className={BUTTON_GHOST}
        >
          <Trash2 className="size-3.5" aria-hidden="true" />
          Remove
        </button>
      </div>
    </DetailPage>
  );
}

interface Props {
  page: McpPage;
  busy: boolean;
  canSign: boolean;
  onAdd: (name: string, url: string) => void;
  onTest: (name: string) => void;
  onRemove: (name: string) => void;
  onSaveKey: (name: string, key: string) => void;
  onApprove: (name: string, fingerprint: string, readOnly: string[]) => void;
  onSwitchOff: (name: string) => void;
}

export function McpPanel({ page, busy, canSign, onAdd, onTest, onRemove, onSaveKey, onApprove, onSwitchOff }: Props) {
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const cleanName = name.trim();
  const cleanUrl = url.trim();
  const nameOk = NAME.test(cleanName);
  const urlOk = cleanUrl.startsWith("https://") && cleanUrl.length <= 512;
  const [openName, setOpenName] = useState<string | null>(null);

  if (!page.available) {
    return <p className="text-[13px] text-muted">{REFUSED["mcp.not_available"]}</p>;
  }
  const open = page.servers.find((server) => server.name === openName);
  if (open !== undefined) {
    return (
      <ServerPage
        server={open}
        busy={busy}
        canSign={canSign}
        onBack={() => {
          setOpenName(null);
        }}
        onTest={onTest}
        onRemove={(name) => {
          setOpenName(null);
          onRemove(name);
        }}
        onSaveKey={onSaveKey}
        onApprove={onApprove}
        onSwitchOff={onSwitchOff}
      />
    );
  }
  return (
    <div className="flex flex-col gap-3">
      <Panel title={<KeyTitle icon={Plug}>Add custom MCP</KeyTitle>} bodyClassName="flex flex-col gap-3 p-4">
        <p className="max-w-[80ch] text-[13px] text-body">
          For an MCP server that isn't in our list. Adding only files a request: nothing can use it until you approve
          it with Windows Hello, and every tool counts as acting until you mark it as only reading. Public https
          addresses only, for now.
        </p>
        <form
          className="flex flex-wrap items-center gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            if (!nameOk || !urlOk) return;
            onAdd(cleanName, cleanUrl);
            setName("");
            setUrl("");
          }}
        >
          <label className={FIELD_BOX}>
            <span className={FIELD_BOX_LABEL}>Name</span>
            <input
              value={name}
              onChange={(event) => {
                setName(event.target.value);
              }}
              autoComplete="off"
              spellCheck={false}
              maxLength={32}
              placeholder="web-search"
              className={`${FIELD_BOX_INPUT} w-32 flex-none`}
            />
          </label>
          <label className={`${FIELD_BOX} min-w-60 flex-1`}>
            <span className={FIELD_BOX_LABEL}>Address</span>
            <input
              type="url"
              value={url}
              onChange={(event) => {
                setUrl(event.target.value);
              }}
              autoComplete="off"
              spellCheck={false}
              maxLength={512}
              placeholder="https://mcp.example.com/mcp"
              className={FIELD_BOX_INPUT}
            />
          </label>
          <button type="submit" disabled={busy || !nameOk || !urlOk} className={primary}>
            Add
          </button>
          {cleanName.length > 0 && !nameOk && (
            <span className="w-full text-[13px] text-muted">{REFUSED["mcp.bad_name"]}</span>
          )}
          {cleanUrl.length > 0 && !cleanUrl.startsWith("https://") && (
            <span className="w-full text-[13px] text-muted">The address must start with https://</span>
          )}
        </form>
      </Panel>

      {page.servers.length === 0 ? (
        <p className="rounded-lg border border-line bg-panel px-4 py-7 text-center text-[13px] text-muted shadow-panel">
          No custom MCP servers added.
        </p>
      ) : (
        <CardGrid label="Custom MCP servers">
          {page.servers.map((server) => {
            const look = STATUS[server.status];
            return (
              <SlickCard
                key={server.name}
                icon={<Plug className="size-4" strokeWidth={1.8} />}
                title={server.name}
                status={look.status}
                tone={look.tone}
                control={
                  server.status === "approved" ? (
                    <button
                      type="button"
                      disabled={busy}
                      aria-label={`Switch off ${server.name}`}
                      onClick={() => {
                        onSwitchOff(server.name);
                      }}
                      className={button}
                    >
                      <Power className="size-4" aria-hidden="true" />
                      Switch off
                    </button>
                  ) : undefined
                }
                onOpen={() => {
                  setOpenName(server.name);
                }}
              />
            );
          })}
        </CardGrid>
      )}
    </div>
  );
}
