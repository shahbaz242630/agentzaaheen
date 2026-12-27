// "Start here": the steps a judge is led through. Change, add or reorder them here; nothing else knows them.
//
// `go`: the place "Show me" opens, by the names the menu and the tabs show. `part`: what it then scrolls to there,
// the first of these that is on the page (none yet: only the tab opens). `home`: the same for a part of Home. `ask` puts a question in the chat box on
// Home instead; the judge sends it. `done`: the call the page makes when the step really happened (method and
// address), which ticks it. A step without one is only for looking, so seeing its part ticks it. `needs`: the agents of
// the set-up it is about, one of them at least; without them in the team the step is left out.
export interface Step {
  title: string;
  text: string;
  go: { project: string; tab: string; part?: readonly string[] } | { home: readonly string[] } | { ask: string };
  done?: RegExp;
  needs?: readonly string[];
}

export const LIVE = "Desert Rose Trading"; // the business the demo's agents really work for
const at = (rest: string) => new RegExp(`^POST /api/workspaces/desert-rose/${rest}$`);

export const STEPS: readonly Step[] = [
  {
    title: "Run the team",
    text: "Desert Rose Trading, the business you set up, has a team of agents. Press Run now and they work one after the other.",
    go: { home: ['button[data-demo="run"]', 'section[aria-label="Your team\'s round"]'] },
    done: at("chains/[^/]+/run"),
  },
  {
    title: "Watch the Board check the work",
    text: "The Board reads each draft before you do. Here is what it said to an agent, and the agent's next try.",
    needs: ["customers", "marketing"],
    go: { project: LIVE, tab: "Messages", part: ['ul[aria-label="Conversations"] > li'] },
  },
  {
    title: "Say yes to a website fix",
    text: "A price on the website is wrong. See it now and after the fix, approve it, then look at the page.",
    needs: ["website"],
    go: { project: LIVE, tab: "Proposals", part: ['li:has([data-demo="website-fix"])'] },
    done: at("proposals/[^/]+/approve"),
  },
  {
    title: "Correct a reply, keep the lesson",
    text: "Edit two drafted replies: make each clearly shorter, about half. Approve and send both. Then a lesson waits: press Show me again and accept it.",
    needs: ["customers"],
    go: {
      project: LIVE,
      tab: "Proposals",
      part: ['ul[aria-label="Lessons waiting"] > li', 'li:has(> [aria-label="The draft reply"])'],
    },
    done: at("lessons/[^/]+/accept"),
  },
  {
    title: "Ask the Board",
    text: "The Board knows all your businesses and what their agents did. A question is ready in the chat: change it or just send it.",
    go: { ask: "What needs me first, and why?" },
    done: /^POST \/api\/chat$/,
  },
];
