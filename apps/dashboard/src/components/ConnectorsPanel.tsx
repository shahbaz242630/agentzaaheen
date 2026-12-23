// The Connectors and Project connections tabs' shared part (F21): it loads every project's connections, runs
// the Connect wizard, and does what a connection's Manage menu asks (Disconnect, Remove, a mailbox's sender).
// The Connectors tab shows the catalogue (ConnectorCatalogue); the Project connections tab shows each project's
// cards (ProjectConnections). The wizard opens only when asked: a Connect button, or a chat's Connect card.
import { CircleCheck, CircleX, PlugZap, TriangleAlert } from "lucide-react";
import { type Dispatch, type ReactNode, type SetStateAction, useEffect, useRef, useState } from "react";

import { api, type ConnectionsPage, type ConnectorItem, type OAuthResult, type OAuthReturn } from "../api";
import { CONNECT_PROBLEM } from "../format";
import { withPasskeyIfNeeded } from "../passkey";
import { ConnectWizard, leaveFor } from "./ConnectWizard";
import { ConnectorCatalogue } from "./ConnectorCatalogue";
import { type Load, type Start, connectSaid, needsKey, removeAtProvider } from "./connectHelpers";
import { UnownedChecks } from "./HealthchecksMatch";
import { ImportBanner } from "./ImportBanner";
import { ProjectConnectionsView } from "./ProjectConnections";
import { BUTTON, BUTTON_PRIMARY, NOTE_ALERT, NOTE_PLAIN } from "./ui/controlStyles";
import { KeyTitle } from "./ui/KeySaved";
import { Panel } from "./ui/Panel";

// Kept for the files and tests that import them from here.
export { ConnectWizard } from "./ConnectWizard";
export {
  MICROSOFT_PERSONAL_APPS,
  MICROSOFT_WORK_APPS,
  type ProviderWords,
  SENDER_OWN_APP,
  browserPattern,
  callbackAddress,
  canReconnect,
  clientProblem,
  connectSaid,
  directoryProblem,
  howItConnects,
  inUse,
  keyProblem,
  needsKey,
  providerWords,
  readOAuthReturn,
  removeAtProvider,
  senderGuide,
  senderRecipe,
  settingProblem,
  sharedSenderWords,
} from "./connectHelpers";

// Back from the provider (ADR-045): the page sends what came back, signed in, from its own origin, and says how
// it went.
// Shown wherever the dashboard opens; the values were already taken out of the address bar.
export function OAuthReturnNote({ back, onOpen }: { back: OAuthReturn; onOpen: () => void }) {
  const [answer, setAnswer] = useState<{ result: OAuthResult } | { problem: string } | null>(null);
  const sent = useRef(false);
  useEffect(() => {
    if (sent.current) return; // a sign-in's state works once: never sent twice
    sent.current = true;
    api.oauthFinish(back).then(
      (result) => {
        setAnswer({ result });
      },
      (failure: unknown) => {
        setAnswer({ problem: connectSaid(failure) });
      },
    );
  }, [back]);
  if (answer === null) {
    return (
      <p role="status" className={NOTE_PLAIN}>
        Checking the access you allowed…
      </p>
    );
  }
  const good = "result" in answer && answer.result.accepted;
  const says = "result" in answer ? answer.result.says : answer.problem;
  return (
    <div role={good ? "status" : "alert"} className={`flex flex-wrap items-center gap-3 ${good ? NOTE_PLAIN : NOTE_ALERT}`}>
      {good ? (
        <CircleCheck className="size-4 shrink-0 text-ok" aria-hidden="true" />
      ) : (
        <CircleX className="size-4 shrink-0 text-alert" aria-hidden="true" />
      )}
      <p className="max-w-[70ch] flex-1">{good ? `Mailbox connected. ${says}` : `Not connected: ${says}`}</p>
      <button type="button" onClick={onOpen} className={BUTTON}>
        Open Connectors
      </button>
    </div>
  );
}

// Where the Connect wizard opens straight away: a chat's "Open the Connect screen" card (ADR-SEC-021), or the
// repository of a project just added that could not be connected by itself.
export interface ConnectAt {
  slug: string;
  connector: string;
  // Settings already known: the repository picked in Add a project.
  settings?: Record<string, string> | undefined;
}

export type ConnectionsLoad = Load<ConnectionsPage>;
export type SharedConnections = [ConnectionsLoad, Dispatch<SetStateAction<ConnectionsLoad>>];

// What the Connectors tab shows: the connectors on the chosen shelf, their switches, and the empty words.
export interface CatalogueProps {
  items: readonly ConnectorItem[];
  empty: string;
  control?: ((item: ConnectorItem) => ReactNode) | undefined;
}

interface Props {
  canSign: boolean;
  navigate?: ((url: string) => void) | undefined;
  startWith?: ConnectAt | null | undefined;
  // "projects" (default): the Project connections tab. "catalogue": the Connectors tab.
  view?: "projects" | "catalogue";
  // The connections, loaded once by the Customize page for both tabs; loaded here when not given.
  shared?: SharedConnections | undefined;
  // Every connector in the registry (what each project's cards and agents read).
  registry?: readonly ConnectorItem[] | undefined;
  catalogue?: CatalogueProps | undefined;
  projectName?: ((id: string) => string) | undefined;
}

function sameName(id: string): string {
  return id;
}

// Loads the connections here when the page did not hand them down.
function useConnections(shared: SharedConnections | undefined): SharedConnections {
  const own = useState<ConnectionsLoad>({ state: "loading" });
  const given = shared !== undefined;
  const [, setOwn] = own;
  useEffect(() => {
    if (given) return;
    let live = true;
    api.connections().then(
      (page) => {
        if (live) setOwn({ state: "ready", data: page });
      },
      (failure: unknown) => {
        if (live) setOwn({ state: "failed", why: connectSaid(failure) });
      },
    );
    return () => {
      live = false;
    };
  }, [given, setOwn]);
  return shared ?? own;
}

export function ConnectorsPanel({
  canSign,
  navigate,
  startWith = null,
  view = "projects",
  shared,
  registry = [],
  catalogue,
  projectName = sameName,
}: Props) {
  const [load, setLoad] = useConnections(shared);
  const [start, setStart] = useState<Start | null>(
    startWith === null ? null : { intent: "connect", ...startWith },
  );
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);

  function takeAway(change: Promise<ConnectionsPage>, said: string) {
    setBusy(true);
    setProblem(null);
    setDone(null);
    change.then(
      (page) => {
        setLoad({ state: "ready", data: page });
        setDone(said);
        setBusy(false);
      },
      (failure: unknown) => {
        setProblem(connectSaid(failure));
        setBusy(false);
      },
    );
  }

  function begin(next: Start) {
    setDone(null);
    setStart(next);
  }

  const page = load.state === "ready" && load.data.available ? load.data : null;
  const wizard =
    start !== null && page !== null ? (
      <ConnectWizard
        key={`${start.intent}:${start.slug ?? ""}:${start.connector ?? ""}`}
        page={page}
        start={start}
        canSign={canSign}
        navigate={navigate}
        onPage={(next) => {
          setLoad({ state: "ready", data: next });
        }}
        onClose={() => {
          setStart(null);
        }}
      />
    ) : null;
  const notes = (
    <>
      {problem !== null && (
        <p role="alert" className={`flex items-start gap-2 ${NOTE_ALERT}`}>
          <TriangleAlert className="mt-0.5 size-4 shrink-0 text-alert" aria-hidden="true" />
          {problem}
        </p>
      )}
      {done !== null && (
        <p role="status" className={NOTE_PLAIN}>
          {done}
        </p>
      )}
    </>
  );
  const why =
    load.state === "failed"
      ? `Connected services could not be loaded: ${load.why}`
      : load.state === "ready" && !load.data.available
        ? CONNECT_PROBLEM["connect.not_available"]
        : null;

  if (view === "catalogue") {
    return (
      <div className="flex flex-col gap-3">
        {wizard ??
          (page !== null && (
            <Panel
              title={<KeyTitle icon={PlugZap}>Connect a service</KeyTitle>}
              bodyClassName="flex flex-wrap items-center gap-3 p-4"
            >
              <p className="max-w-[70ch] flex-1 text-[13px] text-body">
                Show a service&apos;s live numbers on a project&apos;s page. You make a read-only key at the service
                (or sign in to a mailbox) and confirm with Windows Hello; it is tested first and saved only if it can
                read and cannot change anything.
              </p>
              {canSign ? (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => {
                    begin({ intent: "connect", slug: null, connector: null });
                  }}
                  className={BUTTON_PRIMARY}
                >
                  <PlugZap className="size-4" aria-hidden="true" />
                  Connect a service
                </button>
              ) : (
                <p className="text-[13px] text-muted">
                  Set up your passkey first (Access tab): keys are saved with Windows Hello.
                </p>
              )}
            </Panel>
          ))}
        {why !== null && <p className="text-[13px] text-muted">{why}</p>}
        <ConnectorCatalogue
          items={catalogue?.items ?? []}
          empty={catalogue?.empty ?? "No connectors."}
          connections={page}
          projectName={projectName}
          control={catalogue?.control}
          canConnect={canSign && !busy}
          onConnect={
            page === null
              ? undefined
              : (connector) => {
                  begin({ intent: "connect", slug: null, connector });
                }
          }
        />
      </div>
    );
  }

  if (load.state === "loading") return null;
  return (
    <div className="flex flex-col gap-3">
      {why !== null && <p className="text-[13px] text-muted">{why}</p>}
      {page !== null && (
        <ImportBanner
          canSign={canSign}
          said={connectSaid}
          onPage={(next) => {
            setLoad({ state: "ready", data: next });
          }}
        />
      )}
      <UnownedChecks canSign={canSign} />
      {notes}
      {wizard}
      <ProjectConnectionsView
        page={page ?? { available: false, projects: [] }}
        registry={registry}
        projectName={projectName}
        busy={busy}
        canSign={canSign}
        onStart={begin}
        onDisconnect={(project, service) => {
          takeAway(
            api.disconnect(project.slug, service.connector),
            `${service.display_name} is disconnected from ${project.name}.${needsKey(service) ? " Its key was deleted." : ""}${removeAtProvider(service)}`,
          );
        }}
        onAddSender={(project, service, input) => {
          // Windows Hello signs adding a sender to this mailbox; then the browser goes to the provider's sign-in,
          // which comes back through the same finish as Connect. Nothing is kept until the grant is proven.
          setBusy(true);
          setProblem(null);
          setDone(null);
          withPasskeyIfNeeded(
            () => api.senderStart(project.slug, service.connector, input),
            () => api.senderOptions(project.slug, service.connector, input),
            (credential) => api.senderStart(project.slug, service.connector, input, credential),
          ).then(
            (url) => {
              (navigate ?? leaveFor)(url);
            },
            (failure: unknown) => {
              setProblem(connectSaid(failure));
              setBusy(false);
            },
          );
        }}
        onStopSender={(project, service) => {
          setBusy(true);
          setProblem(null);
          setDone(null);
          api.senderDisconnect(project.slug, service.connector).then(
            (result) => {
              setLoad({ state: "ready", data: result.page });
              setDone(result.says);
              setBusy(false);
            },
            (failure: unknown) => {
              setProblem(connectSaid(failure));
              setBusy(false);
            },
          );
        }}
        onRemove={(project, service) => {
          takeAway(
            api.removeConnection(project.slug, service.connector),
            `${service.display_name} is removed from ${project.name}. ${needsKey(service) ? "Its key was deleted; its" : "Its"} history is kept.${removeAtProvider(service)}`,
          );
        }}
      />
    </div>
  );
}
