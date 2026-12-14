import { Compass, Search, TriangleAlert } from "lucide-react";
import { useEffect, useState } from "react";

import {
  ApiError,
  api,
  type ClaudeKeyStatus,
  type ServerTokenStatus,
  type ModelKeyStatus,
  type ItemState,
  type Kind,
  type McpPage,
  type PasskeyStatus,
  type RegistryPage,
  type SettingsValues,
  type TenantSettings,
} from "../api";
import {
  PASSKEY_PROBLEM,
  PasskeyProblem,
  approveWithPasskey,
  onPasskeyAddress,
  setUpPasskey,
  withPasskeyIfNeeded,
} from "../passkey";
import { AlertKeysPanel } from "./AlertKeysPanel";
import { ChatAllowPanel } from "./ChatAllowPanel";
import { ClaudeKeyPanel } from "./ClaudeKeyPanel";
import { type ConnectAt, ConnectorsPanel } from "./ConnectorsPanel";
import { CustomPluginsPanel } from "./CustomPluginsPanel";
import { McpPanel, mcpProblem } from "./McpPanel";
import { ServerTokenPanel } from "./ServerTokenPanel";
import { ModelHostsPanel } from "./ModelHostsPanel";
import { ModelKeyPanel } from "./ModelKeyPanel";
import { NameCheckPanel } from "./NameCheckPanel";
import { PasskeyPanel, setUpWithinADay } from "./PasskeyPanel";
import { ConnectorCard, PluginCard, SkillCard, skillTitle } from "./RegistryCards";
import { RequestList, SwitchControl, reason } from "./RegistrySwitch";
import { ServiceKeysPanel } from "./ServiceKeysPanel";
import { SettingsPanel, settingsProblem } from "./SettingsPanel";
import { MembersPanel } from "./MembersPanel";
import { SiteAddressPanel } from "./SiteAddressPanel";
import { YourPasskeysPanel } from "./YourPasskeysPanel";
import {
  FIELD_BOX,
  FIELD_BOX_INPUT,
  NOTE_ALERT,
  SEG_BUTTON,
  SEG_GROUP,
  TAB,
  TAB_LIST,
} from "./ui/controlStyles";

function explain(failure: unknown): string {
  if (failure instanceof PasskeyProblem) return PASSKEY_PROBLEM[failure.reason];
  const aboutSettings = settingsProblem(failure);
  if (aboutSettings !== null) return aboutSettings;
  return reason(failure instanceof ApiError ? failure.code : null);
}

type Shelf = "yours" | "discover";
// The MCP tab holds custom MCP servers (ADR-041); "keys" every key the passkey guards; "access" who can
// sign in (passkeys, members). All three only with switches: they live in the database. Settings are the
// tenant's own (white label A3): shown always, changed only with switches.
type Tab = Kind | "mcp" | "keys" | "access" | "settings";

const TABS: { kind: Tab; label: string }[] = [
  { kind: "connector", label: "Connectors" },
  { kind: "skill", label: "Skills" },
  { kind: "plugin", label: "Plugins" },
  { kind: "mcp", label: "MCP" },
  { kind: "keys", label: "Keys" },
  { kind: "access", label: "Access" },
  { kind: "settings", label: "Settings" },
];

const EMPTY: Record<Shelf, Record<Kind, string>> = {
  yours: {
    connector: "No connectors are on.",
    skill: "No skills are on.",
    plugin: "Plugins from outside are view only for now; see Discover.",
  },
  discover: {
    connector: "Every connector Agent Zaaheen has is on.",
    skill: "Every skill Agent Zaaheen has is on.",
    plugin: "No plugins found. Start the dashboard with --bundles DIR to show plugin bundles from a folder.",
  },
};

// Yours: what Agent Zaaheen may use now. Discover: everything else it has found.
const ON_SHELF: Record<Shelf, (state: ItemState) => boolean> = {
  yours: (state) => state === "on",
  discover: (state) => state !== "on",
};

interface Props {
  page: RegistryPage;
  projectName: (id: string) => string;
  onChange: (page: RegistryPage) => void;
  // The settings were saved: the frame, the clock and the greeting follow them at once.
  onSettings?: (saved: TenantSettings) => void;
  // Opened from the drafts page's "set it up" link: the Settings tab, scrolled to Customer names (G24).
  focusNames?: boolean;
  // Opened from a chat's "Open the Connect screen" card (ADR-SEC-021): the Connectors tab, its wizard open.
  // ``round`` changes with every click, so the same card opens the wizard again.
  connect?: (ConnectAt & { round: number }) | null;
}

function matches(query: string, ...texts: string[]): boolean {
  const wanted = query.trim().toLowerCase();
  return wanted === "" || texts.some((text) => text.toLowerCase().includes(wanted));
}

export function CustomizeView({ page, projectName, onChange, onSettings, focusNames = false, connect = null }: Props) {
  const [tab, setTab] = useState<Tab>(focusNames ? "settings" : "connector");
  const [shelf, setShelf] = useState<Shelf>("yours");
  // A Connect card clicked while Customize is open: back to the Connectors tab (adjusted while rendering).
  const [connectSeen, setConnectSeen] = useState(connect?.round ?? null);
  if (connect !== null && connect.round !== connectSeen) {
    setConnectSeen(connect.round);
    setTab("connector");
    setShelf("yours");
  }
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [passkey, setPasskey] = useState<PasskeyStatus | null>(null);
  const [justSetUp, setJustSetUp] = useState(false); // keeps the confirmation where it was asked for
  const [setUpToday, setSetUpToday] = useState(false); // set up in the last day: its notice stays above the tabs
  const [claudeKey, setClaudeKey] = useState<ClaudeKeyStatus | null>(null);
  const [serverToken, setServerToken] = useState<ServerTokenStatus | null>(null);
  const [modelKey, setModelKey] = useState<ModelKeyStatus | null>(null);
  const [mcp, setMcp] = useState<McpPage | null>(null);
  const [settings, setSettings] = useState<TenantSettings | null>(null);

  useEffect(() => {
    let live = true;
    api.settings().then(
      (found) => {
        if (live) setSettings(found);
      },
      () => {
        if (live) setSettings(null);
      },
    );
    return () => {
      live = false;
    };
  }, []);

  useEffect(() => {
    if (!page.switches) return;
    let live = true;
    api.passkey().then(
      (status) => {
        if (!live) return;
        setPasskey(status);
        setSetUpToday(setUpWithinADay(status));
      },
      () => {
        if (live) setPasskey(null);
      },
    );
    api.claudeKey().then(
      (status) => {
        if (live) setClaudeKey(status);
      },
      () => {
        if (live) setClaudeKey(null);
      },
    );
    api.serverToken().then(
      (status) => {
        if (live) setServerToken(status);
      },
      () => {
        if (live) setServerToken(null);
      },
    );
    api.modelKey().then(
      (status) => {
        if (live) setModelKey(status);
      },
      () => {
        if (live) setModelKey(null);
      },
    );
    api.mcp().then(
      (found) => {
        if (live) setMcp(found);
      },
      () => {
        if (live) setMcp(null);
      },
    );
    return () => {
      live = false;
    };
  }, [page.switches]);

  const connectorName = (id: string) => page.connectors.find((c) => c.id === id)?.name ?? id;
  const title = (kind: Kind, id: string) =>
    kind === "connector" ? connectorName(id) : kind === "skill" ? skillTitle(id) : id;
  const keep = ON_SHELF[shelf];
  const connectors = page.connectors.filter(
    (c) => keep(c.state) && matches(query, c.name, c.category, c.description),
  );
  const skills = page.skills.filter((s) => keep(s.state) && matches(query, s.id, skillTitle(s.id), s.description));
  const plugins = page.plugins.filter((p) => keep(p.state) && matches(query, p.id, p.description));
  const counts: Record<Tab, number> = {
    connector: page.connectors.filter((c) => keep(c.state)).length,
    skill: page.skills.filter((s) => keep(s.state)).length,
    plugin: page.plugins.filter((p) => keep(p.state)).length,
    mcp: mcp?.servers.length ?? 0,
    // Each key saved with the passkey.
    keys: [claudeKey?.saved, serverToken?.saved, modelKey?.saved].filter(Boolean).length,
    settings: 0, // not counted: there is always one set
    access: 0, // counted on the tab itself
  };
  const tabs = TABS.filter(({ kind }) => (kind !== "keys" && kind !== "mcp" && kind !== "access") || page.switches);
  const shown = {
    connector: connectors.length,
    skill: skills.length,
    plugin: plugins.length,
    mcp: 0,
    keys: 0,
    access: 0,
    settings: 0,
  }[tab];
  const problems = page.problems.filter((p) => p.kind === tab);
  const canSign = passkey?.enrolled === true && onPasskeyAddress();
  // Above the tabs while it needs you (wrong address, none yet, set-up open, or just set up: here or in the
  // last day, so a passkey nobody here made is seen, ADR-SEC-015); else on its tab.
  const passkeyNeedsYou =
    passkey !== null &&
    (justSetUp || setUpToday || !onPasskeyAddress() || !passkey.enrolled || passkey.enrolment_open);

  function act(change: Promise<RegistryPage>) {
    setBusy(true);
    setError(null);
    change.then(
      (next) => {
        onChange(next);
        setBusy(false);
      },
      (failure: unknown) => {
        setError(explain(failure));
        setBusy(false);
      },
    );
  }

  function setUp(code: string) {
    setBusy(true);
    setError(null);
    setUpPasskey(code).then(
      (status) => {
        setPasskey(status);
        setJustSetUp(true);
        setBusy(false);
      },
      (failure: unknown) => {
        setError(explain(failure));
        setBusy(false);
      },
    );
  }

  function saveClaudeKey(key: string) {
    setBusy(true);
    setError(null);
    withPasskeyIfNeeded(
      () => api.saveClaudeKey(key),
      () => api.claudeKeyOptions(key),
      (credential) => api.saveClaudeKey(key, credential),
    ).then(
      (status) => {
        setClaudeKey(status);
        setBusy(false);
      },
      (failure: unknown) => {
        setError(explain(failure));
        setBusy(false);
      },
    );
  }

  function saveServerToken(clientId: string, clientSecret: string) {
    setBusy(true);
    setError(null);
    withPasskeyIfNeeded(
      () => api.saveServerToken(clientId, clientSecret),
      () => api.serverTokenOptions(clientId, clientSecret),
      (credential) => api.saveServerToken(clientId, clientSecret, credential),
    ).then(
      (status) => {
        setServerToken(status);
        setBusy(false);
      },
      (failure: unknown) => {
        setError(explain(failure));
        setBusy(false);
      },
    );
  }

  function saveModelKey(key: string) {
    setBusy(true);
    setError(null);
    withPasskeyIfNeeded(
      () => api.saveModelKey(key),
      () => api.modelKeyOptions(key),
      (credential) => api.saveModelKey(key, credential),
    ).then(
      (status) => {
        setModelKey(status);
        setBusy(false);
      },
      (failure: unknown) => {
        setError(explain(failure));
        setBusy(false);
      },
    );
  }

  function saveSettings(values: SettingsValues) {
    setBusy(true);
    setError(null);
    withPasskeyIfNeeded(
      () => api.saveSettings(values),
      () => api.settingsOptions(values),
      (credential) => api.saveSettings(values, credential),
    ).then(
      (saved) => {
        setSettings(saved);
        onSettings?.(saved);
        setBusy(false);
      },
      (failure: unknown) => {
        setError(explain(failure));
        setBusy(false);
      },
    );
  }

  function changeMcp(change: Promise<McpPage>) {
    setBusy(true);
    setError(null);
    change.then(
      (next) => {
        setMcp(next);
        setBusy(false);
      },
      (failure: unknown) => {
        // A refusal of ours reads as MCP words; Windows Hello's own failures read as for the keys.
        const ours = failure instanceof ApiError && failure.code?.startsWith("mcp.") === true;
        setError(ours ? mcpProblem(failure) : explain(failure));
        setBusy(false);
      },
    );
  }

  function control(kind: Kind, id: string, state: ItemState) {
    if (!page.switches) return undefined;
    return (
      <SwitchControl
        name={title(kind, id)}
        state={state}
        waiting={page.requests.some((r) => r.kind === kind && r.item_id === id)}
        busy={busy}
        onSwitchOff={() => {
          act(api.switchOff(kind, id));
        }}
        onRequest={() => {
          act(api.requestOn(kind, id));
        }}
      />
    );
  }

  return (
    <section aria-labelledby="customize-title" className="flex flex-col gap-4">
      <header>
        <h1
          id="customize-title"
          className="text-[26px] leading-tight font-semibold tracking-[-0.015em] text-ink max-[860px]:text-[22px]"
        >
          Customize
        </h1>
        <p className="mt-1 max-w-[80ch] text-[13px] text-muted">
          {page.switches
            ? "The connectors, skills and plugins Agent Zaaheen can use. Switch off anything you don't want used; switching something on always comes to you for approval."
            : "The connectors, skills and plugins Agent Zaaheen can use. Read-only for now: start the dashboard with --switches to change what is on."}
        </p>
      </header>

      {page.switches && passkey !== null && passkeyNeedsYou && (
        <div className="max-w-[760px]">
          <PasskeyPanel status={passkey} onAddress={onPasskeyAddress()} busy={busy} onSetUp={setUp} />
        </div>
      )}

      {error !== null && (
        <p role="alert" className={`flex items-start gap-2 ${NOTE_ALERT}`}>
          <TriangleAlert className="mt-0.5 size-4 shrink-0 text-alert" aria-hidden="true" />
          {error}
        </p>
      )}

      <RequestList
        requests={page.requests}
        title={title}
        busy={busy}
        canApprove={canSign}
        onWithdraw={(requestId) => {
          act(api.withdraw(requestId));
        }}
        onRefuse={(requestId) => {
          act(api.refuse(requestId));
        }}
        onApprove={(requestId) => {
          act(approveWithPasskey(requestId));
        }}
      />

      <div className={TAB_LIST}>
        <div role="tablist" aria-label="Kind" className="flex gap-0.5">
          {tabs.map(({ kind, label }) => (
            <button
              key={kind}
              type="button"
              role="tab"
              aria-selected={tab === kind}
              onClick={() => {
                setTab(kind);
              }}
              className={TAB}
            >
              {label}
              {kind !== "settings" && kind !== "access" && (
                <>
                  {" "}
                  <span className="ml-0.5 font-mono text-xs text-muted tabular">{counts[kind]}</span>
                </>
              )}
            </button>
          ))}
        </div>
      </div>
      {tab !== "keys" && tab !== "mcp" && tab !== "access" && tab !== "settings" && (
        <div className="flex flex-wrap items-center gap-3">
          <div role="group" aria-label="Show" className={SEG_GROUP}>
            {(["yours", "discover"] as const).map((value) => (
              <button
                key={value}
                type="button"
                aria-pressed={shelf === value}
                onClick={() => {
                  setShelf(value);
                }}
                className={SEG_BUTTON}
              >
                {value === "yours" ? "Yours" : "Discover"}
              </button>
            ))}
          </div>
          <label className={`${FIELD_BOX} w-56`}>
            <Search className="size-4 shrink-0 text-muted" aria-hidden="true" />
            <span className="sr-only">Search</span>
            <input
              type="search"
              value={query}
              onChange={(event) => {
                setQuery(event.target.value);
              }}
              placeholder="Search"
              className={`${FIELD_BOX_INPUT} font-sans`}
            />
          </label>
        </div>
      )}

      {tab === "settings" ? (
        <div className="flex max-w-[760px] flex-col gap-4">
          {settings !== null ? (
            <SettingsPanel settings={settings} canSign={canSign} busy={busy} onSave={saveSettings} />
          ) : (
            <p className="text-[13px] text-muted">The settings could not be loaded. Reload the page to try again.</p>
          )}
          <SiteAddressPanel canSign={canSign} />
          <ModelHostsPanel canSign={canSign} />
          <NameCheckPanel focus={focusNames} />
        </div>
      ) : tab === "access" ? (
        <div className="flex max-w-[760px] flex-col gap-3">
          {passkey?.enrolled === true && <YourPasskeysPanel />}
          {passkey !== null && !passkeyNeedsYou && (
            <PasskeyPanel status={passkey} onAddress busy={busy} onSetUp={setUp} />
          )}
          <MembersPanel />
          <ChatAllowPanel />
        </div>
      ) : tab === "mcp" ? (
        mcp !== null ? (
          <McpPanel
            page={mcp}
            busy={busy}
            onAdd={(name, url) => {
              changeMcp(api.addMcp(name, url));
            }}
            onTest={(name) => {
              changeMcp(api.testMcp(name));
            }}
            onRemove={(name) => {
              changeMcp(api.removeMcp(name));
            }}
            canSign={canSign}
            onSaveKey={(name, key) => {
              changeMcp(
                withPasskeyIfNeeded(
                  () => api.saveMcpKey(name, key),
                  () => api.mcpKeyOptions(name, key),
                  (credential) => api.saveMcpKey(name, key, credential),
                ),
              );
            }}
            onApprove={(name, fingerprint, readOnly) => {
              changeMcp(
                withPasskeyIfNeeded(
                  () => api.approveMcp(name, fingerprint, readOnly),
                  () => api.approveMcpOptions(name, fingerprint, readOnly),
                  (credential) => api.approveMcp(name, fingerprint, readOnly, credential),
                ),
              );
            }}
            onSwitchOff={(name) => {
              changeMcp(api.switchOffMcp(name));
            }}
          />
        ) : (
          <p className="text-[13px] text-muted">Custom MCP servers could not be loaded. Reload the page to try again.</p>
        )
      ) : tab === "keys" ? (
        <div className="flex flex-col gap-3">
          <div className="grid grid-cols-[repeat(auto-fill,minmax(20rem,1fr))] items-start gap-3">
            {claudeKey?.switches === true && (
              <ClaudeKeyPanel status={claudeKey} canSign={canSign} busy={busy} onSave={saveClaudeKey} />
            )}
            {serverToken?.switches === true && (
              <ServerTokenPanel status={serverToken} canSign={canSign} busy={busy} onSave={saveServerToken} />
            )}
            {modelKey?.switches === true && (
              <ModelKeyPanel status={modelKey} canSign={canSign} busy={busy} onSave={saveModelKey} />
            )}
          </div>
          <div className="flex max-w-[760px] flex-col gap-3">
            <AlertKeysPanel canSign={canSign} />
            <ServiceKeysPanel canSign={canSign} />
          </div>
        </div>
      ) : (
        <>
          {tab === "connector" && shelf === "yours" && page.switches && (
            <ConnectorsPanel
              key={connect === null ? "connectors" : `connect-${String(connect.round)}`}
              canSign={canSign}
              startWith={connect}
            />
          )}
          {tab === "plugin" && shelf === "yours" && page.switches && <CustomPluginsPanel />}
          {shelf === "discover" && (
            <p className="flex items-center gap-2 text-[13px] text-muted">
              <Compass className="size-4 shrink-0" aria-hidden="true" />
              Everything Agent Zaaheen has found that is not on. Asking to switch one on comes to you for approval.
            </p>
          )}
          {shelf === "yours" && problems.length > 0 && (
            <div className={NOTE_ALERT}>
              <p className="flex items-center gap-2 font-medium">
                <TriangleAlert className="size-4 text-alert" aria-hidden="true" />
                {problems.length === 1 ? "1 item could not be loaded" : `${problems.length} items could not be loaded`}
              </p>
              <ul className="mt-1.5 flex flex-col gap-1 text-body">
                {problems.map((problem) => (
                  <li key={problem.path}>
                    <span className="font-mono text-xs text-ink">{problem.path}</span>: {problem.message}
                  </li>
                ))}
              </ul>
            </div>
          )}
          {shown === 0 ? (
            <p className="rounded-lg border border-line bg-panel px-4 py-7 text-center text-[13px] text-muted shadow-panel">
              {query.trim() ? `Nothing matches "${query.trim()}".` : EMPTY[shelf][tab]}
            </p>
          ) : (
            <div className="grid grid-cols-[repeat(auto-fill,minmax(18rem,1fr))] items-stretch gap-3">
              {tab === "connector" &&
                connectors.map((item) => (
                  <ConnectorCard
                    key={item.id}
                    item={item}
                    projectName={projectName}
                    control={control("connector", item.id, item.state)}
                  />
                ))}
              {tab === "skill" &&
                skills.map((item) => (
                  <SkillCard
                    key={item.id}
                    item={item}
                    connectorName={connectorName}
                    control={control("skill", item.id, item.state)}
                  />
                ))}
              {tab === "plugin" && plugins.map((item) => <PluginCard key={item.id} item={item} />)}
            </div>
          )}
        </>
      )}
    </section>
  );
}
