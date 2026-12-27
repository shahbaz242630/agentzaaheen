// Sentences of the real page that would not be true in the demo, each with the one that is (and how often it is
// there, when not once). The build puts them in and counts them, as with the other patches (build.mjs).
const OURS = "../../../customer-desk/ui/src";
const FRESH = `import { useFresh } from "${OURS}/live";\n`;

// Parts that read once, when they open, read again in place on every change (src/live.tsx).
const again = (after) => [`  }, [slug]);\n${after}`, `  }, [slug, useFresh()]);\n${after}`];

export const WORDS = {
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
    ['import { notDone } from "../outerSignIn";', `${FRESH}import { notDone } from "../outerSignIn";`],
    again("  const set = useCallback"),
  ],
  "components/WorkspaceView.tsx": [
    ['import { AgentsPanel } from "./AgentsPanel";', `${FRESH}import { AgentsPanel } from "./AgentsPanel";`],
    again("  return seen.slug === slug ? seen.found : null;"),
    // The demo's businesses stay: Start again is the way to a fresh one.
    ["<RemoveButton slug={project.id} name={project.name} onRemoved={onRemoved} />", "{null}"],
    ['import { RemoveButton } from "./RemoveProject";\n', ""],
    ["  onRemoved,\n", ""],
  ],
  // The heads here are Claude, so nothing is kept from a cloud model.
  "components/BoardPanel.tsx": [["Customer side: kept from cloud-model heads", "About a customer"]],
  // Two or four cards side by side, never three and one.
  "components/HomeSections.tsx": [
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
  ],
  "components/ChainScheduleControl.tsx": [
    ['import { useId, useState } from "react";', `import { useId, useState } from "react";\n\nimport { TimeField } from "${OURS}/dates";`],
    ['<input\n          id={id}\n          type="time"\n          step={60}\n          required', "<TimeField\n          id={id}"],
  ],
  "components/connectHelpers.ts": [["new Intl.DateTimeFormat(undefined, ", 'new Intl.DateTimeFormat("en-GB", ']],
  "format.ts": [["formatValue(value: Value, locale?: string)", 'formatValue(value: Value, locale = "en-US")']],
  "components/AgentTasks.tsx": [
    [
      "A local model can take 10 to 20 minutes for a research task. You can leave this page.",
      "This takes a minute or two here. You can leave this page.",
    ],
  ],
  // Only the four agents of Desert Rose run here, so no cards for roles that could not be added.
  "components/AgentsPanel.tsx": [
    // Fixed in the demo: the agent that answers customers keeps its drafts.
    ['              {tools.includes("email.draft") && <EmailDraftGrant slug={slug} agentId={agent.id} title={agent.title} />}\n', ""],
    ['import { EmailDraftGrant } from "./EmailDraftsPanel";\n', ""],
    [".filter((r) => !given.has(r.id))\n    .sort(", '.filter((r) => slug !== "desert-rose" && !given.has(r.id))\n    .sort('],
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
      '    setView(next);\n    goView(next);\n  }\n  useBackView<View>((next) => {\n    setNotice(null);\n    if (next.kind === "workspace" && next.slug !== slug) setDetail({ state: "loading" });\n    setView(next);\n  });\n',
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
    ["<span>{needs.waiting_today} need you</span>", '<span>{needs.waiting_today} {needs.waiting_today === 1 ? "needs" : "need"} you</span>'],
    ['      <div>\n        <button\n          type="button"\n          className={BUTTON}\n          aria-expanded={settings}', '      <div hidden>\n        <button\n          type="button"\n          className={BUTTON}\n          aria-expanded={settings}'],
  ],
  "components/ProjectSetup.tsx": [["Claude reviews each result on your own key: it", "It reads each result: it"]],
  // Codes the demo's server also sends when a chain cannot start.
  "components/ChainsSection.tsx": [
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
    ["<span>Folder: not connected yet</span>", "{scout.repo !== null && <span>Folder: not connected yet</span>}"],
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
    // No folder of the visitor's own, and no choice that is only refused.
    ['          <PickForm onPick={(path, setting) => act(() => signed.pick(slug, path, setting), "Folder connected.")} />\n', ""],
    ['          {(["off", "local_only", "our_server"] as const).map((s) =>\n            s === folder.setting', '          {(["off", "our_server"] as const).map((s) =>\n            s === folder.setting'],
    ['          <button type="button" disabled className={MODE_CHIP}>\n            Cloud (later)\n          </button>\n', ""],
    ["Connect a folder to {name}. Only the Folder Bridge reads it: keys, passwords and databases are blocked, and\n        nothing outside the folder is ever read. ", "What the agents of {name} may read. In your own install you connect folders here: keys, passwords and databases\n        are blocked, and nothing outside a folder is ever read. "],
    ['our_server: "Your model host (private)"', 'our_server: "The demo\'s model"'],
    [
      "set it to Local only or Your model host (private) to look inside.",
      "set it to The demo's model to look inside.",
    ],
    [
      "In Local only, nothing about it leaves this laptop. In Your model host\n        (private), the chat may send short passages to the model host the owner marked private.",
      "In this demo the folder is made up, and short parts of it go\n        to the AI that answers here. In your own install you choose: Local only, or your own private model host.",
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
