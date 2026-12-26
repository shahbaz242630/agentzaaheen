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
  ],
  // A no asks why, so the agents can learn from it (ui/src/reason.tsx).
  "components/EmailDraftsPanel.tsx": [
    ['import { notDone } from "../outerSignIn";', 'import { rejectDraft } from "../../../customer-desk/ui/src/reason";\nimport { useFresh } from "../../../customer-desk/ui/src/live";\nimport { notDone } from "../outerSignIn";'],
    again("\n  const waitingNow = page?.waiting"),
    ["Leak check passed", "Code check passed"],
    [">Rules: {email.rule_ids", ">Why: {email.rule_ids"],
    ["api.rejectEmailDraft(slug, draft.id)", "rejectDraft(slug, draft.id)"],
    ["Windows Hello was closed, so nothing changed.", "You closed it, so nothing changed."],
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
  ],
  // The heads here are Claude, so nothing is kept from a cloud model.
  "components/BoardPanel.tsx": [["Customer side: kept from cloud-model heads", "About a customer"]],
  // Two or four cards side by side, never three and one.
  "components/HomeSections.tsx": [
    ["1 result in ${w.name} is waiting", "1 result or lesson in ${w.name} is waiting"],
    ["results in ${w.name} are waiting", "results and lessons in ${w.name} are waiting"],
    ["High priority or severe, with no reply approved and not marked dealt with", "Left to you, or with a reply that waits for your yes"],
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
    [".filter((r) => !given.has(r.id))\n    .sort(", '.filter((r) => slug !== "desert-rose" && !given.has(r.id))\n    .sort('],
    [
      '"agents.not_allowed": "That is not allowed from here."',
      '"agents.not_allowed": "This role runs on our platform, not in this demo. The agents you see here really work."',
    ],
  ],
  // The menu's colours follow on every page, not on Home alone.
  "App.tsx": [["    if (!onHome) return;\n    let live = true;\n    const refresh", "    let live = true;\n    const refresh"]],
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
