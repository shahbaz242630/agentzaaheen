// Sentences of the real page that would not be true in the demo, each with the one that is (and how often it is
// there, when not once). The build puts them in and counts them, as with the other patches (build.mjs).
const OURS = "../../../customer-desk/ui/src";
const FRESH = `import { useFresh } from "${OURS}/live";\n`;

// Only the agents of Desert Rose Trading run here; what the others would refuse is away or switched off beforehand.
const LIVE = 'slug === "desert-rose"';

// Parts that read once, when they open, read again in place on every change (src/live.tsx).
const again = (after) => [`  }, [slug]);\n${after}`, `  }, [slug, useFresh()]);\n${after}`];

export const WORDS = {
  "components/SiteAddressPanel.tsx": [
    ["No site address yet: the dashboard opens only on this computer.", "No site address yet."],
  ],
  // The real chat starts with the private model on the owner's own server. In the demo that one is not connected,
  // so the box starts with the first model that can answer: Claude, shown as the cloud model it is.
  "components/ChatPanel.tsx": [
    [
      'const fallback = models.find((m) => m.default && m.where === "local");',
      "const fallback = models.find((m) => m.available) ?? models.find((m) => m.default);",
    ],
    ['import { ChatMarkdown } from "./ChatMarkdown";', `import { showChatEnd } from "${OURS}/chatEnd";\nimport { ChatMarkdown } from "./ChatMarkdown";`],
    [
      'const end = endRef.current;\n    // jsdom (tests) has no scrollIntoView.\n    if (end !== null && "scrollIntoView" in end) end.scrollIntoView({ block: "end" });',
      "showChatEnd(endRef.current, messages);",
    ],
    // No voice in the demo, so no button for it.
    [" by typing. Voice comes after typing works.", "."],
    ['<button\n          type="button"\n          disabled\n          title="Voice', '<button\n          type="button"\n          hidden\n          disabled\n          title="Voice'],
    ["aria-label=\"Voice (coming later)\"\n          className={`${BUTTON} ${ICON_BUTTON}`}", 'aria-label="Voice (coming later)"\n          className="hidden"'],
  ],
  // A no asks why, so the agents can learn from it (ui/src/reason.tsx).
  "components/EmailDraftsPanel.tsx": [
    ['import { notDone } from "../outerSignIn";', 'import { rejectDraft } from "../../../customer-desk/ui/src/reason";\nimport { useFresh } from "../../../customer-desk/ui/src/live";\nimport { notDone } from "../outerSignIn";'],
    again("\n  const waitingNow = page?.waiting"),
    ["Leak check passed", "Code check passed"],
    [">Rules: {email.rule_ids", ">Why: {email.rule_ids"],
    ["api.rejectEmailDraft(slug, draft.id)", "rejectDraft(slug, draft.id)"],
    ["Windows Hello was closed, so nothing changed.", "You closed it, so nothing changed."],
    [
      "An owner or admin sends one with approve and send and their passkey; without a sender, copy the text and send it yourself.",
      "You send one with Approve and send, after your yes.",
    ],
  ],
  "components/ProposalsPanel.tsx": [
    ['import { notDone } from "../outerSignIn";', 'import { rejectProposal } from "../../../customer-desk/ui/src/reason";\nimport { useFresh } from "../../../customer-desk/ui/src/live";\nimport { ProposalDetails } from "../../../customer-desk/ui/src/ProposalDetails";\nimport { DoneShopLink } from "../../../customer-desk/ui/src/ShopLink";\nimport { notDone } from "../outerSignIn";'],
    ["api.rejectProposal(slug, p.id)", "rejectProposal(slug, p.id)"],
    again("\n  const waitingNow = items?."),
    // A proposal's details as a person reads them, not as code; and where to see what it is about.
    [
      '<pre className="overflow-x-auto rounded-md border border-line bg-well px-3 py-2.5 font-mono text-xs whitespace-pre-wrap text-body">\n                {JSON.stringify(p.arguments, null, 2)}\n              </pre>',
      "<ProposalDetails proposal={p} />",
    ],
    ["            {note}\n", "            {note} <DoneShopLink slug={slug} note={note} proposals={items} />\n"],
    ["Windows Hello was closed, so nothing was sent.", "You closed it, so nothing was sent."],
  ],
  // The Board reads replies and posts before the owner: accepting one is the owner's yes to its proposal, not here.
  "components/ChainResultsPanel.tsx": [
    ['import { notDone } from "../outerSignIn";', `${FRESH}import { notDone } from "../outerSignIn";`],
    again("\n  const publishable"),
    ["Scheduled agent</span>", "One agent</span>"],
    ["result is a separate step, with a passkey.", "result is a separate step, with your yes."],
    [
      "{decided === null ? (",
      '{decided === null && review.board_reason !== null ? (\n        <p className="text-[13px] text-muted">{review.board_reason}</p>\n      ) : decided === null ? (',
    ],
  ],
  "components/ProposalsTab.tsx": [
    ['import { ChainResultsPanel }', `${FRESH}import { ChainResultsPanel }`],
    again("  const setProposals"),
  ],
  "components/Lessons.tsx": [
    // What a lesson may hold, said beside the box, and each no in its own words (desk/advice.py, desk/lessons.py).
    ["characters. No web links or customer names.", "characters, at least 3 words, in English. Plain numbers are fine. No prices, days, order numbers, links, promises of money or customer names.", 2],
    [
      '  "lesson.unknown_role":',
      '  "lesson.too_long": "That is too long. The most is 300 characters.",\n  "lesson.too_short": "That is too short. Write at least 3 words.",\n  "lesson.link": "A lesson may not hold a web link. Take it out and save again.",\n  "lesson.price": "A lesson may not hold a price: agents take prices from your files. Take it out and save again.",\n  "lesson.day": "A lesson may not name a day or a date. Take it out and save again.",\n  "lesson.order": "A lesson may not name an order. Take it out and save again.",\n  "lesson.money": "A lesson may not promise a refund or a payment: that is always your own yes.",\n  "lesson.name": "A lesson may not name a customer. Take the name out and save again.",\n  "lesson.language": "Please write the lesson in English.",\n  "lesson.boast": "A lesson for posts may not ask for claims such as the best or the cheapest.",\n  "lesson.orders_an_ai": "That reads like an order to an AI. Say in plain words how the text should be.",\n  "lesson.too_many": "There are 20 lessons, the most this demo keeps. Delete one first.",\n  "lesson.unknown_role":',
    ],
    ['import { notDone } from "../outerSignIn";', `${FRESH}import { notDone } from "../outerSignIn";`],
    again("  const set = useCallback"),
  ],
  "components/WorkspaceView.tsx": [
    ['import { AgentsPanel } from "./AgentsPanel";', `${FRESH}import { AgentsPanel } from "./AgentsPanel";`],
    again("  return seen.slug === slug ? seen.found : null;"),
    // What waits on the Email tab is said on the tab, so the tabs add up to the head's number.
    ["            {TAB_LABEL[t]}\n", '            {TAB_LABEL[t]}\n            {t === "email" && (emails?.waiting ?? 0) > 0 && (\n              <span className="ml-1.5 font-mono text-xs font-semibold text-alert tabular">{emails?.waiting}</span>\n            )}\n'],
    // The demo's businesses stay: Start again is the way to a fresh one.
    ["<RemoveButton slug={project.id} name={project.name} onRemoved={onRemoved} />", "{null}"],
    ['import { RemoveButton } from "./RemoveProject";\n', ""],
    ["  onRemoved,\n", ""],
    [
      '<span className="text-faint">Everything on this page belongs to {project.name} only.</span>\n          </p>\n',
      '<span className="text-faint">Everything on this page belongs to {project.name} only.</span>\n          </p>\n          {project.id !== "desert-rose" && (\n            <p className="mt-1.5 text-[13px] text-body"><b className="font-medium text-ink">Sample business:</b> you can approve, reject, teach and switch. Its agents do not run here.</p>\n          )}\n',
    ],
  ],
  // The heads here are Claude, so nothing is kept from a cloud model.
  "components/BoardPanel.tsx": [["Customer side: kept from cloud-model heads", "About a customer"]],
  // Two or four cards side by side, never three and one.
  "components/HomeSections.tsx": [
    ['import { Panel } from "./ui/Panel";', `import { askedIn } from "${OURS}/homeCounts";\nimport { Panel } from "./ui/Panel";`],
    // The agents' questions have a line of their own.
    ['found === undefined || found === "failed" ? 0 : chainResultsWaiting(found);\n    return n === 0 ? [] : [{ w, n }];\n  });\n', 'found === undefined || found === "failed" ? 0 : chainResultsWaiting(found) - askedIn(found);\n    return n === 0 ? [] : [{ w, n }];\n  });\n  const asks = workspaces.map((w) => ({ w, n: askedIn(chains[w.id]) })).filter((one) => one.n > 0);\n'],
    ["    results.reduce((sum, r) => sum + r.n, 0) +\n", "    results.reduce((sum, r) => sum + r.n, 0) +\n    asks.reduce((sum, one) => sum + one.n, 0) +\n"],
    ["          {results.map(({ w, n }) => (\n", '          {asks.map(({ w, n }) => (\n            <Item key={`asks-${w.id}`} tone="brand" icon={<ListChecks className="size-4" strokeWidth={1.6} />}>\n              <b className="block font-medium text-ink">{n === 1 ? `1 agent of ${w.name} asks you something.` : `${String(n)} agents of ${w.name} ask you something.`}</b>\n              <small className="mt-px block text-[12.5px] text-muted">Your answer goes back to the agent, on the Messages tab.</small>\n              <div className="mt-2">\n                <button type="button" onClick={() => { onOpen(w.id, "messages"); }} className={BUTTON}>\n                  Open {w.name}\'s Messages\n                </button>\n              </div>\n            </Item>\n          ))}\n          {results.map(({ w, n }) => (\n'],
    ["1 result in ${w.name} is waiting", "1 result or lesson in ${w.name} is waiting"],
    ["results in ${w.name} are waiting", "results and lessons in ${w.name} are waiting"],
    ["High priority or severe, with no reply approved and not marked dealt with", "Not sorted yet, left to you, or with a reply that waits for your yes"],
    // The minutes stand on the project's Messages tab.
    ['export type ProjectTab = "overview" | "email" | "proposals";', 'export type ProjectTab = "overview" | "email" | "proposals" | "messages";'],
    ["  boards: Seen<readonly BoardMessage[]>;\n  now: Date;\n  onOpen: (slug: string) => void;", "  boards: Seen<readonly BoardMessage[]>;\n  now: Date;\n  onOpen: (slug: string, tab?: ProjectTab) => void;"],
    ["onOpen(w.id);\n                }}\n                className={`self-start", 'onOpen(w.id, "messages");\n                }}\n                className={`self-start'],
    ["grid grid-cols-2 gap-3 @min-[34rem]:grid-cols-3 @min-[56rem]:grid-cols-5", "grid grid-cols-2 gap-3 @min-[56rem]:grid-cols-4"],
  ],
  // Dates and times in our own way, whatever the browser's is (src/dates.tsx).
  "components/DayPicker.tsx": [
    ['import type { DaysWithData, TimelineChange } from "../api";', `import { DayField } from "${OURS}/dates";\nimport type { DaysWithData, TimelineChange } from "../api";`],
    ['<input\n        type="date"', "<DayField"],
    // A day outside the kept ones: the nearest is shown, and it says so.
    ["  const icon = \"size-4\";\n", '  const icon = "size-4";\n  const [outside, setOutside] = useState(false);\n'],
    ["          pick(event.target.value);\n", '          const day = event.target.value;\n          setOutside(day !== "" && (day < min || day > max));\n          pick(day);\n'],
    ['        <ChevronRight className={icon} aria-hidden="true" />\n      </button>\n    </div>', '        <ChevronRight className={icon} aria-hidden="true" />\n      </button>\n      {outside && <span role="status" className="text-[13px] text-muted">That day is not kept. The nearest one is shown.</span>}\n    </div>'],
  ],
  "components/ChainScheduleControl.tsx": [
    ['import { useId, useState } from "react";', `import { useId, useState } from "react";\n\nimport { TimeField } from "${OURS}/dates";`],
    ['<input\n          id={id}\n          type="time"\n          step={60}\n          required', "<TimeField\n          id={id}"],
  ],
  "components/connectHelpers.ts": [["new Intl.DateTimeFormat(undefined, ", 'new Intl.DateTimeFormat("en-GB", ']],
  "format.ts": [["formatValue(value: Value, locale?: string)", 'formatValue(value: Value, locale = "en-US")']],
  "components/AgentScheduleSection.tsx": [['{schedules !== "failed" && schedules.may_change', `{schedules !== "failed" && ${LIVE} && schedules.may_change`]],
  "components/AgentTasks.tsx": [
    ['import { notDone } from "../outerSignIn";', `import { whyNoTask } from "${OURS}/whyNot";\nimport { notDone } from "../outerSignIn";`],
    ["export function AgentTaskBox({ slug, agent, pollMs = TASK_POLL_MS }: Props) {\n", "export function AgentTaskBox({ slug, agent, on = true, pollMs = TASK_POLL_MS }: Props & { on?: boolean }) {\n  const why = whyNoTask(slug, agent, on);\n"],
    ["          maxLength={2000}\n          rows={3}", "          maxLength={2000}\n          disabled={why !== null}\n          rows={3}"],
    ['disabled={sending || task.trim() === ""}', 'disabled={sending || why !== null || task.trim() === ""}'],
    ["            It works in the background, reads and reports. Anything it would do waits on the Proposals tab for you.\n", '            {why ?? "It works in the background, reads and reports. Anything it would do waits on the Proposals tab for you."}\n'],
    ['"No tasks yet. Give it one above."', `(${LIVE} ? "No tasks yet. Give it one above." : "No tasks yet.")`],
    [
      "A local model can take 10 to 20 minutes for a research task. You can leave this page.",
      "This takes a minute or two here. You can leave this page.",
    ],
  ],
  // No cards for roles that could not be added: one box opens the whole list (src/MoreAgents.tsx).
  "components/AgentsPanel.tsx": [
    // The full round goes without an agent that is off, so its steps are read again when one is switched.
    // Whether the project's agents are on: what cannot start then is off and says why (src/whyNot.ts).
    ["<ChainsSection key={slug} slug={slug} agents={data.agents}", "<ChainsSection key={`${slug} ${data.agents.filter((one) => one.enabled).map((one) => one.id).join()}`} slug={slug} on={data.enabled} agents={data.agents}"],
    ["        <AgentPage\n          slug={slug}\n", "        <AgentPage\n          slug={slug}\n          on={data.enabled}\n"],
    ["function AgentPage({ slug, agent,", "function AgentPage({ slug, on, agent,"],
    ["interface PageProps {\n", "interface PageProps {\n  on: boolean;\n"],
    ["<AgentTaskBox slug={slug} agent={agent} />", "<AgentTaskBox slug={slug} on={on} agent={agent} />"],
    // The most is said beside the box (desk/portal/live/agents.py, MAX_CAP).
    ['disabled={disabled || parsed === "bad" || parsed === cap}', 'disabled={disabled || parsed === "bad" || parsed === cap || (parsed !== null && parsed > 10_000_000)}'],
    ["          Save cap\n        </button>\n", '          Save cap\n        </button>\n        <span className="text-[12.5px] text-muted">At most 100,000 dollars a month.</span>\n'],
    // Fixed in the demo: the agent that answers customers keeps its drafts.
    ['              {tools.includes("email.draft") && <EmailDraftGrant slug={slug} agentId={agent.id} title={agent.title} />}\n', ""],
    ['import { EmailDraftGrant } from "./EmailDraftsPanel";\n', ""],
    ["          Set up {name} with the scout\n", `          {${LIVE} ? <>Set up {name} with the scout</> : "What the scout found"}\n`],
    [".filter((r) => !given.has(r.id))\n    .sort(", ".filter(() => false)\n    .sort("],
    ['import { ScoutPanel } from "./ScoutPanel";', `import { MoreAgents } from "${OURS}/MoreAgents";\nimport { ScoutPanel } from "./ScoutPanel";`],
    [
      "                onAdd={() => void act(() => api.giveAgent(slug, role.id))}\n              />\n            </li>\n          ))}\n",
      "                onAdd={() => void act(() => api.giveAgent(slug, role.id))}\n              />\n            </li>\n          ))}\n          <MoreAgents name={name} live={" + LIVE + "} on={data.enabled} agents={data.agents} roles={roles} busy={busy} problem={problem} onAdd={(one) => void setAgent(one, { enabled: true, cap_minor: one.cap_minor })} />\n",
    ],
    [
      '"agents.not_allowed": "That is not allowed from here."',
      '"agents.not_allowed": "This role runs on our platform, not in this demo. The agents you see here really work."',
    ],
  ],
  // The menu's colours follow on every page, not on Home alone.
  "App.tsx": [
    ["    if (!onHome) return;\n    let live = true;\n    const refresh", "    let live = true;\n    const refresh"],
    // Each page is a place in the browser's history (src/places.ts).
    ['import { DEFAULT_SETTINGS, SettingsContext } from "./settings";', 'import { DEFAULT_SETTINGS, SettingsContext } from "./settings";\nimport { goView, startView, useBackView } from "../../customer-desk/ui/src/places";'],
    ['useState<View>({ kind: "board" })', 'useState<View>(() => startView<View>({ kind: "board" }))'],
    [
      "    setView(next);\n  }\n",
      '    setView(next);\n    goView(next);\n  }\n  useBackView((found) => {\n    const next = found as View;\n    setNotice(null);\n    if (next.kind === "workspace" && next.slug !== slug) setDetail({ state: "loading" });\n    setView(next);\n  });\n',
    ],
  ],
  // A desk is new, so nearly nothing went wrong on it: the page opens on every line, not on warnings alone.
  "components/LogsView.tsx": [['    level: "warning",\n    days: 1,', '    level: "info",\n    days: 1,']],
  // On a phone the list spans the screen.
  "components/NotificationBell.tsx": [
    ["absolute right-0 z-20 mt-2 w-[min(22rem,calc(100vw-2rem))]", "absolute right-0 z-20 mt-2 w-[min(22rem,calc(100vw-2rem))] max-[859.98px]:fixed max-[859.98px]:inset-x-4 max-[859.98px]:w-auto"],
  ],
  // The summaries here are always worked out afresh, and nothing goes to a phone.
  "components/Summaries.tsx": [
    ["Sent to your phone ${ago(b.sent_at ?? b.made_at)}", "In your own install this goes to your phone"],
    ["          Summaries are made at {settings.briefing_gather_time} and", "          In your own install summaries are made at {settings.briefing_gather_time} and"],
    [" ({place} time). Making them now does not send anything.", " ({place} time). This demo sends nothing to a phone."],
    ['<button\n          type="button"\n          onClick={makeNow}', '<button\n          type="button"\n          hidden\n          onClick={makeNow}'],
    ['          className="min-h-11 rounded-md border border-line-strong bg-raised px-3 text-[13px] font-medium text-ink hover:border-faint', '          className="hidden min-h-11 rounded-md border border-line-strong bg-raised px-3 text-[13px] font-medium text-ink hover:border-faint'],
  ],
  // An email's own words can be opened where it is listed; and the settings nobody can change here stay away.
  "components/EmailTab.tsx": [
    ['import { DayPicker } from "./DayPicker";', `import { EmailWords } from "${OURS}/EmailWords";\nimport { DayPicker } from "./DayPicker";`],
    ['<p className="mt-0.5 text-xs text-body">Why: {row.why.join("; ")}</p>\n', '<p className="mt-0.5 text-xs text-body">Why: {row.why.join("; ")}</p>\n                <EmailWords slug={slug} id={row.id} open={writing === row.id} />\n'],
    ["{row.mark !== null && ` · ${MARK_WORDS[row.mark]}`}\n                      </p>\n", "{row.mark !== null && ` · ${MARK_WORDS[row.mark]}`}\n                      </p>\n                      <EmailWords slug={slug} id={row.id} />\n"],
    [
      'row.mail_class === "L4" ? "border-alert-line bg-alert-soft text-alert" : "border-warn-line bg-warn-soft text-ink",\n                ].join(" ")}\n              >\n                {row.mail_class === "L4" ? "Severe" : "High"}',
      'row.mail_class === "L4" ? "border-alert-line bg-alert-soft text-alert" : row.why.some((one) => one.startsWith("Nobody has sorted")) ? "border-line bg-raised text-body" : "border-warn-line bg-warn-soft text-ink",\n                ].join(" ")}\n              >\n                {row.mail_class === "L4" ? "Severe" : row.why.some((one) => one.startsWith("Nobody has sorted")) ? "Not sorted yet" : "High"}',
    ],
    ["<span>{needs.waiting_today} need you</span>", '<span>{needs.waiting_today} {needs.waiting_today === 1 ? "needs" : "need"} you</span>'],
    ['      <div>\n        <button\n          type="button"\n          className={BUTTON}\n          aria-expanded={settings}', '      <div hidden>\n        <button\n          type="button"\n          className={BUTTON}\n          aria-expanded={settings}'],
  ],
  "components/McpPanel.tsx": [
    ['import { Panel } from "./ui/Panel";', `import { LookNote } from "${OURS}/LookOnly";\nimport { Panel } from "./ui/Panel";`],
    ['    <div className="flex flex-col gap-3">\n      <Panel title={<KeyTitle icon={Plug}>Add custom MCP', '    <div className="flex flex-col gap-3">\n      <LookNote />\n      <Panel title={<KeyTitle icon={Plug}>Add custom MCP'],
    [">Add custom MCP<", ">Your own MCP servers<"],
    ["          For an MCP server that isn't in our list. Adding", "          In your own install you add an MCP server that isn't in our list. Adding"],
    ['        <form\n          className="flex flex-wrap items-center gap-2"\n          onSubmit={(event) => {\n            event.preventDefault();\n            if (!nameOk', '        <form\n          hidden\n          className="flex flex-wrap items-center gap-2"\n          onSubmit={(event) => {\n            event.preventDefault();\n            if (!nameOk'],
    ["        <div>\n          <button\n            type=\"button\"\n            disabled={busy}\n            onClick={() => {\n              onTest(", '        <div hidden>\n          <button\n            type="button"\n            disabled={busy}\n            onClick={() => {\n              onTest('],
    ['{server.status !== "approved" && server.test?.tools != null', '{false && server.test?.tools != null'],
    ['      <div className="flex flex-wrap items-center gap-2">\n        {server.status !== "requested"', '      <div hidden className="flex flex-wrap items-center gap-2">\n        {server.status !== "requested"'],
    ['                  server.status === "approved" ? (\n                    <button', "                  false ? (\n                    <button"],
  ],
  "components/CustomPluginsPanel.tsx": [
    ['import { mcpProblem } from "./McpPanel";', `import { LookNote } from "${OURS}/LookOnly";\nimport { mcpProblem } from "./McpPanel";`],
    ['  const waiting = plugin.status === "requested";', '  const waiting = false;'],
    ['        {plugin.status === "approved" && (\n          <button', "        {false && (\n          <button"],
    ["          className={BUTTON_GHOST}\n          disabled={busy}\n          onClick={() => {\n            onRemove(", "          hidden\n          className={BUTTON_GHOST}\n          disabled={busy}\n          onClick={() => {\n            onRemove("],
    ['    <section aria-label="Custom plugins" className="flex flex-col gap-3">\n', '    <section aria-label="Custom plugins" className="flex flex-col gap-3">\n      <LookNote />\n'],
    ["            Upload a plugin as a .zip", "            In your own install you upload a plugin as a .zip"],
    ["        <label\n          className={`${button} cursor-pointer", "        <label\n          hidden\n          className={`${button} cursor-pointer"],
    ['                  plugin.status === "approved" ? (\n                    <button', "                  false ? (\n                    <button"],
  ],
  "components/ConnectorsPanel.tsx": [
    ["<KeyTitle icon={PlugZap}>Connect a service</KeyTitle>", "<KeyTitle icon={PlugZap}>Connecting a service</KeyTitle>"],
    ["                Show a service&apos;s live numbers", "                In your own install you show a service&apos;s live numbers"],
    ["                  Connect a service\n                </button>", "                  How connecting works\n                </button>"],
  ],
  "components/ConnectorCatalogue.tsx": [
    ['          <div className="pt-1">\n', '          <div className="flex flex-wrap items-center gap-3 pt-1">\n            <p className="text-[13px] text-body">In your own install you connect {item.name} to a project here.</p>\n'],
    ["              Connect {item.name}\n", "              How connecting works\n"],
    ["className={BUTTON_PRIMARY}\n            >\n              <PlugZap", "className={BUTTON}\n            >\n              <PlugZap"],
    ['import { BUTTON_PRIMARY, CHIP_ICON_TONE }', "import { BUTTON, CHIP_ICON_TONE }"],
  ],
  "components/BuiltWith.tsx": [
    ["aria-label={`Connect ${p.name}`}", "aria-label={`See how ${p.name} is connected`}"],
    ["                          Connect\n", "                          See the connectors\n"],
  ],
  "components/SiteAddressPanel.tsx": [["          To use it from anywhere, save its https address here.\n", "          In your own install you save its https address here, to use it from anywhere.\n"]],
  // Alerts: nothing of this demo reaches a phone.
  "components/AlertKeysPanel.tsx": [
    ['about: "The ntfy topic your phone listens to: site-down alerts and the morning briefing go there."', 'about: "In your own install: the address your phone listens to, with the free ntfy app. Site-down alerts and the morning briefing go there. This demo sends nothing."'],
    ['intro="Where Agent Zaaheen sends its phone alerts and morning briefing, and how it reads your uptime targets.', 'intro="In your own install: where Agent Zaaheen sends its phone alerts and morning briefing, and how it reads your uptime targets.'],
  ],
  // The owner looks at the roles; nobody here gives or takes one.
  "components/MembersPanel.tsx": [
    ["const may = mayChange(page, r.workspace, r.role);", "const may = false;"],
    ["  const manages = places.length > 0;", "  const manages = false;"],
    ['    !person.you && !person.disabled && (page.tenant_role', '    !person.name && !person.disabled && (page.tenant_role'],
  ],
  // A connection here is a sample: it shows how it stands.
  "components/ProjectConnections.tsx": [
    // Nothing connects here, so no button says Connect: each tells how it is done (src/NoKeys.tsx).
    ['      label: "Connect",\n', '      label: "How connecting works",\n'],
    ["  if (working && needsKey(service)) {", "  if (false) {"],
    ["              Connect {item.name} on {project.name}\n", "              How connecting works\n"],
    ["            Add a service\n          </button>", "            What else it can connect\n          </button>"],
    ["            aria-label={`Add a service to ${project.name}`}", "            aria-label={`What else ${project.name} can connect`}"],
    ["        Add a service to {project.name}\n", "        In your own install you connect these to {project.name} too\n"],
    ['            <button\n              type="button"\n              disabled={disabled}\n              aria-label={`Connect ${service.display_name} on ${project.name}`}\n              aria-describedby={`${ids}-${service.connector}`}\n              onClick={() => {\n                onPick(service.connector);\n              }}\n', "            <div\n"],
    ["px-3 py-2 text-left hover:border-brand hover:bg-brand-soft", "px-3 py-2 text-left"],
    ["              </span>\n            </button>\n          </li>\n        ))}\n      </ul>\n      <div>\n        <button type=\"button\" onClick={onClose} className={BUTTON}>\n          Cancel", "              </span>\n            </div>\n          </li>\n        ))}\n      </ul>\n      <div className=\"flex flex-wrap gap-2\">\n        <button type=\"button\" disabled={disabled} onClick={() => { onPick(unused[0]?.connector ?? \"\"); }} className={BUTTON}>\n          How connecting works\n        </button>\n        <button type=\"button\" onClick={onClose} className={BUTTON}>\n          Close"],
    ["<p>Connected: {service.connected_at}</p>", "<p>Connected: {new Date(service.connected_at).toLocaleString()}</p>"],
    ["  if (working) {\n    items.push({ label: \"Disconnect\"", '  if (false) {\n    items.push({ label: "Disconnect"'],
    ["  items.push({\n    label: \"Remove\",", '  if (false) items.push({\n    label: "Remove",'],
    ["control={<ManageMenu id={manageId} name={`Manage ${where}`} items={items} disabled={busy} />}", "control={items.length > 0 ? <ManageMenu id={manageId} name={`Manage ${where}`} items={items} disabled={busy} /> : null}"],
  ],
  "components/ProjectSetup.tsx": [["Claude reviews each result on your own key: it", "It reads each result: it"]],
  // Codes the demo's server also sends when a chain cannot start.
  "components/ChainsSection.tsx": [
    ['import { notDone } from "../outerSignIn";', `import { whyNoRun } from "${OURS}/whyNot";\nimport { notDone } from "../outerSignIn";`],
    ["export function ChainsSection({ slug, agents, pollMs = POLL_MS, onRefresh }: Props) {", "export function ChainsSection({ slug, agents, on = true, pollMs = POLL_MS, onRefresh }: Props & { on?: boolean }) {"],
    ["                  may={may}\n", "                  may={{ ...may, why: whyNoRun(slug, chain.steps, agents, on) }}\n"],
    ["change: loaded.data.may_change }", `change: loaded.data.may_change && ${LIVE} }`],
    ["{!on && may.change && (", "{!on && may.pause && ("],
    ["className={BTN_PRIMARY} disabled={busy} aria-label={`Run now: ${chain.name}`}", "className={BTN_PRIMARY} disabled={busy || may.why !== null} aria-label={`Run now: ${chain.name}`}"],
    ["              </>\n            )}\n          </div>\n        )\n      )}\n    </article>", `              </>\n            )}\n            {on && may.why !== null && <p className="basis-full text-[12.5px] text-muted">{may.why}</p>}\n          </div>\n        )\n      )}\n    </article>`],
    [
      '  "run.agent_off": "An agent in this chain is switched off. Switch it on first.",',
      '  "run.agent_off": "An agent in this chain is switched off. Switch it on first.",\n  "run.workspace_off": "This project\'s agents are switched off. Switch them on above first.",\n  "run.workspace_cap_used": "The spending limit is used up, so nothing was started. What is already done stays.",\n  "run.agent_cap_used": "An agent\'s monthly cap is used up. Raise it on the agent\'s page first.",\n  "run.no_workspace_cap": "Set a monthly cap for this project first.",\n  "run.no_agent_cap": "Set a monthly cap for each agent in this chain first.",\n  "run.no_agent": "An agent in this chain is not in this project any more.",\n  "run.busy": "The agents are at work. Try again when they are done.",',
    ],
    ["notDone(code, `That did not work (${code}). Please try again.`)", 'notDone(code, "That did not work. Please try again.")'],
  ],
  "components/CardView.tsx": [
    ["Not connected yet. These numbers are made up to show the layout.", "Sample numbers, to show how it looks."],
    ['import { SAMPLE_HATCH,', 'import { ShopLink } from "../../../customer-desk/ui/src/ShopLink";\nimport { SAMPLE_HATCH,'],
    ["        {card.sample && (\n          <p", '        {card.id === "own-website" && <ShopLink className="mt-3" />}\n        {card.sample && (\n          <p'],
  ],
  "components/ScoutPanel.tsx": [
    // A sample's report is finished work, there to read (ui/src/SampleReport.tsx).
    ['import { Panel } from "./ui/Panel";', `import { SampleReport } from "${OURS}/SampleReport";\nimport { Panel } from "./ui/Panel";`],
    ["        <Advice\n", "        <Report\n"],
    ["interface AdviceProps {\n", `function Report(props: AdviceProps) {\n  return props.slug === "desert-rose" ? <Advice {...props} /> : <SampleReport name={props.name} report={props.report} finishedAt={props.finishedAt} />;\n}\n\ninterface AdviceProps {\n`],
    ["          <Steps current={step} />\n", `          {${LIVE} && <Steps current={step} />}\n`],
    ["{onConnect !== undefined && <ServicesFound slug={slug} onConnect={onConnect} />}", "{null}"],
    ['          <button type="button" className={BTN_PRIMARY} disabled={asking} onClick={ask}>', `          <button type="button" className={BTN_PRIMARY} hidden={!(${LIVE})} disabled={asking} onClick={ask}>`],
    ['            <button type="button" className={BTN} disabled={asking} onClick={ask}>', `            <button type="button" className={BTN} hidden={!(${LIVE})} disabled={asking} onClick={ask}>`],
    [".filter((r) => !advised.get(r.id)?.recommend)", '.filter((r) => slug !== "desert-rose" && !advised.get(r.id)?.recommend)'],
    ["Reading the repository (read-only)…", "Reading what the project holds (read-only)…"],
    [
      "The local model is thinking. Without a graphics card one try takes about 10 to 15 minutes.",
      "The model is thinking. This takes about half a minute here.",
    ],
    [
      '"scout.busy": "The scout is already looking at this project.",',
      '"scout.busy": "The scout is already looking at this project.",\n  "scout.limit": "The demo\'s spending limit is reached, so the scout did not run. What is already done stays.",',
    ],
    ["asked twice more. Nothing was guessed.", "asked once more. Nothing was guessed.", 2],
    [
      'GitHub: {scout.repo ?? "the project\'s repository"}',
      '{scout.repo === null ? "Reads: the project\'s own documents, website, mailbox and orders" : `GitHub: ${scout.repo}`}',
    ],
    ["<span>Folder: not connected yet</span>", "{null}"],
    [
      "The scout reads {name}'s repository on our own server's model and recommends agents, each with its reason\n            and the files it found.",
      "The scout reads what {name} holds and recommends agents, each with its reason and the words it found.",
    ],
    ["checked against the\n        repository by code.", "checked by code\n        against what it read."],
  ],
  "components/FoldersPanel.tsx": [
    [
      '"bridge.not_a_folder": "That is not a folder.",',
      '"bridge.not_a_folder": "That is not a folder.",\n  "bridge.demo": "This demo cannot read your computer. In your own install the Folder Bridge connects a folder here.",\n  "bridge.demo_local": "Local only needs a model on your own computer, and this demo has none. Choose Off or the demo\'s model.",',
    ],
    // No folder of the visitor's own, no choice that is only refused, and no Disconnect: Off does the same.
    ['          <PickForm onPick={(path, setting) => act(() => signed.pick(slug, path, setting), "Folder connected.")} />\n', ""],
    ['          {(["off", "local_only", "our_server"] as const).map((s) =>\n            s === folder.setting', '          {(slug === "desert-rose" ? (["off", "our_server"] as const) : [folder.setting]).map((s) =>\n            s === folder.setting'],
    ["        <button\n          type=\"button\"\n          className={BUTTON_DANGER}", '        <button\n          type="button"\n          hidden\n          className={BUTTON_DANGER}'],
    ['{entry.refused === "bridge.blocked_name" && entry.kind === "file" && (', "{false && ("],
    ['              <button key={s} type="button" aria-pressed="true" className={MODE_CHIP}>\n                <span>{SETTING_WORDS[s]}</span>\n                <span className="sr-only"> (current setting)</span>\n              </button>', '              slug === "desert-rose" ? (\n              <button key={s} type="button" aria-pressed="true" className={MODE_CHIP}>\n                <span>{SETTING_WORDS[s]}</span>\n                <span className="sr-only"> (current setting)</span>\n              </button>\n              ) : <span key={s} className="text-[13.5px] text-ink">{SETTING_WORDS[s]}</span>'],
    ['          <button type="button" disabled className={MODE_CHIP}>\n            Cloud (later)\n          </button>\n', ""],
    ["Connect a folder to {name}. Only the Folder Bridge reads it: keys, passwords and databases are blocked, and\n        nothing outside the folder is ever read. ", "What the agents of {name} may read. In your own install you connect folders here: keys, passwords and databases\n        are blocked, and nothing outside a folder is ever read. "],
    ['our_server: "Your model host (private)"', 'our_server: "The demo\'s model"'],
    [
      "set it to Local only or Your model host (private) to look inside.",
      "set it to The demo's model to look inside.",
    ],
    [
      "In Local only, nothing about it leaves this laptop. In Your model host\n        (private), the chat may send short passages to the model host the owner marked private.",
      "In this demo the folder is made up{slug === \"desert-rose\" ? \", and short parts of it go to the AI that answers here\" : \"\"}.\n        In your own install you choose: Local only, or your own private model host.",
    ],
    [
      "Your model host (private): when you ask this project's chat a question, or one of its agents a task, up to 3 short passages of matching files may go with it to the model host the owner marked private (never a cloud model). They are checked for secrets first, and each one is listed under What left this laptop. An agent that reads them can no longer use outside tools in that task. If the private host changes, the folder pauses until you approve it again.",
      "The demo's model: when you ask this project's chat a question, or one of its agents a task, matching lines of these made-up files may go with it to the AI that answers here. In your own install this is a private model host of your own, never a cloud model.",
    ],
    ["Blocked files (keys, passwords, databases) never leave this laptop.", "Blocked files (keys, passwords, databases) are never read."],
    ['title="What left this laptop"', 'title="What went to the AI"'],
    [
      "Nothing about this project&apos;s folders has left this laptop.",
      "Nothing of this project&apos;s folder has gone to the AI yet.",
    ],
  ],
};
