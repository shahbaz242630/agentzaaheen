import { useEffect, useRef, useState } from "react";

import {
  api,
  onOuterSignInEnded,
  onSignedOut,
  type ModelChoice,
  type ProjectDetail,
  type ProjectSummary,
  type RegistryPage,
  type SettingsValues,
} from "./api";
import { ChatThreads } from "./chatThreads";
import { AppShell, feedOf, type Place } from "./components/AppShell";
import { NotificationBell } from "./components/NotificationBell";
import { BoardView } from "./components/BoardView";
import { ChatPanel } from "./components/ChatPanel";
import { type ConnectAt, OAuthReturnNote, readOAuthReturn } from "./components/ConnectorsPanel";
import { ConnectRepository, GITHUB } from "./components/ConnectRepository";
import { CustomizeView } from "./components/CustomizeView";
import { InviteScreen } from "./components/InviteScreen";
import { LogsView } from "./components/LogsView";
import { OuterSignInNotice } from "./components/OuterSignInNotice";
import { SignInScreen } from "./components/SignInScreen";
import { StandbyBanner } from "./components/StandbyBanner";
import { BUTTON } from "./components/ui/controlStyles";
import { type Tab, TAB_LABEL, WorkspaceView } from "./components/WorkspaceView";
import { OuterSignInEndedContext, useOuterSignInEnded } from "./outerSignIn";
import { DEFAULT_SETTINGS, SettingsContext } from "./settings";

type Load<T> = { state: "loading" } | { state: "ready"; data: T } | { state: "failed" };

// Home reads its figures again this often, and whenever the browser tab is shown again (V1 review, item 3).
export const HOME_REFRESH_MS = 60_000;

// What the centre shows: the Board (home), one workspace and its tab, the Logs page or the Customize page.
// ``scout``: a project just added, so its Agents tab asks the scout straight away. ``agent``: the agent
// whose own page is open on the Agents tab (the bell opens one there).
type View =
  | { kind: "board" }
  | { kind: "workspace"; slug: string; tab: Tab; scout?: boolean; agent?: string | null }
  // A project just added with a repository: its GitHub is connected before it opens.
  | { kind: "repository"; slug: string; name: string; repo: string }
  | { kind: "logs" }
  | { kind: "customize"; names?: boolean; tab?: "projects"; connect?: ConnectAt & { round: number } };

// Signing in (ADR-SEC-010). "open": no sign-in asked here (our server's copy, sample mode), or the check
// itself failed, in which case the dashboard shows its own "could not load" and any 401 brings sign-in back.
type Session = "checking" | "open" | "signed_in" | "signed_out" | "ended";

// The whole page, and over it the notice that the outer sign-in has ended. The screens stay mounted under the
// notice, so nothing typed is lost.
export function App() {
  const [outerEnded, setOuterEnded] = useState(false);
  useEffect(
    () =>
      onOuterSignInEnded(() => {
        setOuterEnded(true);
      }),
    [],
  );
  return (
    <OuterSignInEndedContext value={outerEnded}>
      {outerEnded && <OuterSignInNotice />}
      <Screens />
    </OuterSignInEndedContext>
  );
}

function Screens() {
  const [session, setSession] = useState<Session>("checking");
  // A fresh dashboard after each sign-in, so it reads everything again.
  const [round, setRound] = useState(0);
  // An invite's link (ADR-042 slice 4) opens the joining screen, signed in or not.
  const [joining, setJoining] = useState(() => window.location.pathname === "/invite");

  useEffect(() => {
    let live = true;
    api.session().then(
      (status) => {
        if (live) setSession(!status.required ? "open" : status.signed_in ? "signed_in" : "signed_out");
      },
      () => {
        if (live) setSession("open");
      },
    );
    const stop = onSignedOut(() => {
      setSession((now) => (now === "signed_in" || now === "open" ? "ended" : now));
    });
    return () => {
      live = false;
      stop();
    };
  }, []);

  if (joining) {
    return (
      <InviteScreen
        onJoined={() => {
          setJoining(false);
          setRound((n) => n + 1);
          setSession("signed_in");
        }}
      />
    );
  }
  if (session === "checking") return null;
  if (session === "signed_out" || session === "ended") {
    return (
      <SignInScreen
        ended={session === "ended"}
        onSignedIn={() => {
          setRound((n) => n + 1);
          setSession("signed_in");
        }}
      />
    );
  }
  return (
    <Dashboard
      key={round}
      onSignOut={
        session === "signed_in"
          ? () => {
              // Signed out here even if the server can't be reached: the screen asks again either way.
              const done = () => {
                setSession("signed_out");
              };
              api.signOut().then(done, done);
            }
          : null
      }
    />
  );
}

function Dashboard({ onSignOut }: { onSignOut: (() => void) | null }) {
  const [workspaces, setWorkspaces] = useState<Load<ProjectSummary[]>>({ state: "loading" });
  const [models, setModels] = useState<ModelChoice[]>([]);
  const [view, setView] = useState<View>({ kind: "board" });
  const [detail, setDetail] = useState<Load<ProjectDetail>>({ state: "loading" });
  const [registry, setRegistry] = useState<Load<RegistryPage>>({ state: "loading" });
  const [notice, setNotice] = useState<string | null>(null);
  const [threads] = useState(() => new ChatThreads()); // a new sign-in is a new Dashboard: chats start afresh
  // Back from Google's sign-in (ADR-045): what it sent, moved by the server into the fragment.
  const [oauthBack] = useState(() => readOAuthReturn(window.location.hash));
  // The tenant's own settings (white label A3): today's defaults until read, and if they cannot be read.
  const [settings, setSettings] = useState<SettingsValues>(DEFAULT_SETTINGS);

  const slug = view.kind === "workspace" ? view.slug : null;
  const [detailTry, setDetailTry] = useState(0); // "Try again" reads the workspace once more
  const outerEnded = useOuterSignInEnded();

  // The browser tab carries the product's name too (white label A3).
  useEffect(() => {
    document.title = settings.product_name;
  }, [settings.product_name]);

  // The sign-in's code leaves the address bar at once (it is single use, and only the page needs it).
  useEffect(() => {
    if (oauthBack !== null) window.history.replaceState(null, "", window.location.pathname + window.location.search);
  }, [oauthBack]);

  useEffect(() => {
    let live = true;
    api.projects().then(
      (data) => {
        if (live) setWorkspaces({ state: "ready", data });
      },
      () => {
        if (live) setWorkspaces({ state: "failed" });
      },
    );
    api.models().then(
      (data) => {
        if (live) setModels(data);
      },
      () => {
        if (live) setModels([]);
      },
    );
    api.settings().then(
      (found) => {
        if (live) setSettings(valuesOf(found));
      },
      () => {
        // Kept at the defaults: the frame, the clock and the greeting still work.
      },
    );
    // The Board's "Action required", a workspace's Sources and the Customize page all read it.
    api.registry().then(
      (data) => {
        if (live) setRegistry({ state: "ready", data });
      },
      () => {
        if (live) setRegistry({ state: "failed" });
      },
    );
    return () => {
      live = false;
    };
  }, []);

  useEffect(() => {
    if (slug === null) return;
    let live = true;
    api.project(slug).then(
      (data) => {
        if (live) setDetail({ state: "ready", data });
      },
      () => {
        if (live) setDetail({ state: "failed" });
      },
    );
    return () => {
      live = false;
    };
  }, [slug, detailTry]);

  // Home refreshes itself (V1 review, item 3): every minute while it shows, and when the browser tab is shown
  // or focused again. The old figures stay on screen until the new ones arrive (no flicker, and a read that
  // fails keeps them); a read still going is never started twice; leaving Home stops the timer.
  const refreshing = useRef(false);
  const connectRound = useRef(0); // each Connect card click opens the wizard afresh
  const onHome = view.kind === "board";
  useEffect(() => {
    if (!onHome) return;
    let live = true;
    const refresh = () => {
      if (refreshing.current || document.visibilityState === "hidden") return;
      refreshing.current = true;
      void Promise.allSettled([api.projects(), api.registry()]).then(([found, page]) => {
        refreshing.current = false;
        if (!live) return;
        if (found.status === "fulfilled") setWorkspaces({ state: "ready", data: found.value });
        if (page.status === "fulfilled") setRegistry({ state: "ready", data: page.value });
      });
    };
    const shown = () => {
      if (document.visibilityState === "visible") refresh();
    };
    const timer = setInterval(refresh, HOME_REFRESH_MS);
    document.addEventListener("visibilitychange", shown);
    window.addEventListener("focus", shown);
    return () => {
      live = false;
      clearInterval(timer);
      document.removeEventListener("visibilitychange", shown);
      window.removeEventListener("focus", shown);
    };
  }, [onHome]);

  // Tried again when Customize is opened after a failure.
  function retryRegistry() {
    if (registry.state !== "failed") return;
    setRegistry({ state: "loading" });
    api.registry().then(
      (data) => {
        setRegistry({ state: "ready", data });
      },
      () => {
        setRegistry({ state: "failed" });
      },
    );
  }

  // Read again after a project is archived, brought back or deleted.
  function reloadWorkspaces() {
    api.projects().then(
      (data) => {
        setWorkspaces({ state: "ready", data });
      },
      () => {
        setWorkspaces({ state: "failed" });
      },
    );
  }

  // A project just added: once the list has it, its Agents tab, where the scout is asked straight away.
  function openAdded(added: string) {
    api.projects().then(
      (data) => {
        setWorkspaces({ state: "ready", data });
        open({ kind: "workspace", slug: added, tab: "agents", scout: true });
      },
      () => {
        setWorkspaces({ state: "failed" });
        open({ kind: "board" });
      },
    );
  }

  // The Customize page with one project's Connect wizard open.
  function openConnect(at: ConnectAt) {
    connectRound.current += 1;
    open({ kind: "customize", connect: { ...at, round: connectRound.current } });
  }

  function open(next: View) {
    setNotice(null);
    if (next.kind === "workspace" && next.slug !== slug) setDetail({ state: "loading" });
    if (next.kind === "customize") retryRegistry();
    setView(next);
  }

  const nameOf = (id: string) =>
    workspaces.state === "ready" ? (workspaces.data.find((w) => w.id === id)?.name ?? id) : id;
  const registryData = registry.state === "ready" ? registry.data : null;

  const projects = workspaces.state === "ready" && workspaces.data.length > 0 ? workspaces.data : null;
  const projectsNote =
    workspaces.state === "loading" ? (
      <p className="text-muted">Loading workspaces…</p>
    ) : workspaces.state === "failed" ? (
      <p role="alert" className="text-alert">
        {outerEnded ? "Could not load the workspaces." : "Could not load the workspaces. Is the dashboard server running?"}
      </p>
    ) : (
      <p className="text-muted">No workspaces yet.</p>
    );
  // SAMPLE when every project is sample; never LIVE on a guess (see feedOf).
  const feed = feedOf(projects);
  const place: Place =
    view.kind === "workspace"
      ? { kind: "project", slug: view.slug }
      : view.kind === "repository"
        ? { kind: "board" }
        : view;
  const crumbs =
    view.kind === "workspace"
      ? ["Projects", nameOf(view.slug), TAB_LABEL[view.tab]]
      : [view.kind === "logs" ? "Logs" : view.kind === "customize" ? "Customize" : "Home"];

  return (
    <SettingsContext value={settings}>
    <AppShell
      place={place}
      onGo={(to) => {
        open(to.kind === "project" ? { kind: "workspace", slug: to.slug, tab: "overview" } : to);
      }}
      projects={projects}
      projectsNote={projectsNote}
      crumbs={crumbs}
      feed={feed}
      onSignOut={onSignOut}
      bell={
        <NotificationBell
          onOpen={(to, agentId) => {
            open({ kind: "workspace", slug: to, tab: "agents", agent: agentId });
          }}
        />
      }
      aside={
        // A chat per workspace (and one for the Board): one workspace's conversation never shows in another,
        // and each is kept while signed in (F19 slice 3).
        <ChatPanel
          key={slug ?? "board"}
          threads={threads}
          models={models}
          onModels={setModels}
          projectId={slug}
          projectName={slug === null ? null : nameOf(slug)}
          onOpen={(card) => {
            // The chat's Connect card (ADR-SEC-021): the Connectors tab with that project's wizard open.
            openConnect({ slug: card.project, connector: card.connector });
          }}
        />
      }
    >
      <StandbyBanner />
      {oauthBack !== null && (
        <OAuthReturnNote
          back={oauthBack}
          onOpen={() => {
            open({ kind: "customize" });
          }}
        />
      )}
      {view.kind === "board" && workspaces.state === "ready" && (
        <BoardView
          workspaces={workspaces.data}
          registry={registryData}
          onOpen={(id, tab) => {
            open({ kind: "workspace", slug: id, tab: tab ?? "overview" });
          }}
          onCustomize={(tab) => {
            open(tab === undefined ? { kind: "customize" } : { kind: "customize", tab });
          }}
          notice={notice}
          onChanged={reloadWorkspaces}
          onAdded={({ slug: added, name, repo }) => {
            if (repo === null) {
              openAdded(added);
              return;
            }
            reloadWorkspaces();
            open({ kind: "repository", slug: added, name, repo });
          }}
        />
      )}
      {view.kind === "repository" && (
        <ConnectRepository
          key={view.slug}
          slug={view.slug}
          name={view.name}
          repo={view.repo}
          onOpen={() => {
            openAdded(view.slug);
          }}
          onConnect={() => {
            openConnect({ slug: view.slug, connector: GITHUB, settings: { repo: view.repo } });
          }}
        />
      )}
      {view.kind === "logs" && <LogsView workspaces={workspaces.state === "ready" ? workspaces.data : []} />}
      {view.kind === "customize" && (
        <>
          {registry.state === "loading" && <p className="text-muted">Loading…</p>}
          {registry.state === "failed" && (
            <p role="alert" className="text-alert">
              Could not load the connectors and skills.
            </p>
          )}
          {registry.state === "ready" && (
            <CustomizeView
              page={registry.data}
              projectName={nameOf}
              onChange={(data) => {
                setRegistry({ state: "ready", data });
              }}
              onSettings={(saved) => {
                setSettings(valuesOf(saved));
              }}
              focusNames={view.names === true}
              startTab={view.tab}
              connect={view.connect ?? null}
            />
          )}
        </>
      )}
      {view.kind === "workspace" && (
        <>
          {detail.state === "loading" && <p className="text-muted">Loading…</p>}
          {detail.state === "failed" && (
            <div className="flex flex-wrap items-center gap-3">
              <p role="alert" className="text-alert">
                Could not load this workspace.
              </p>
              <button
                type="button"
                className={BUTTON}
                onClick={() => {
                  setDetail({ state: "loading" });
                  setDetailTry((count) => count + 1);
                }}
              >
                Try again
              </button>
            </div>
          )}
          {detail.state === "ready" && (
            <WorkspaceView
              detail={detail.data}
              registry={registry.state === "failed" ? "failed" : registryData}
              tab={view.tab}
              askScout={view.scout === true}
              agent={view.agent ?? null}
              onAgent={(agentId) => {
                open({ ...view, agent: agentId });
              }}
              onOpenAgent={(agentId) => {
                open({ ...view, tab: "agents", agent: agentId });
              }}
              onTab={(tab) => {
                open({ ...view, tab, agent: null });
              }}
              onRemoved={(message) => {
                reloadWorkspaces();
                open({ kind: "board" });
                setNotice(message);
              }}
              onConnect={() => {
                open({ kind: "customize" });
              }}
              onConnectService={(connector) => {
                openConnect({ slug: view.slug, connector });
              }}
              onSetUpNames={() => {
                open({ kind: "customize", names: true });
              }}
            />
          )}
        </>
      )}
    </AppShell>
    </SettingsContext>
  );
}

// The values the page uses, without whether they can be changed here or when.
function valuesOf(found: SettingsValues): SettingsValues {
  return {
    time_zone: found.time_zone,
    briefing_gather_time: found.briefing_gather_time,
    briefing_send_time: found.briefing_send_time,
    weekly_meeting_day: found.weekly_meeting_day,
    owner_display_name: found.owner_display_name,
    product_name: found.product_name,
  };
}
