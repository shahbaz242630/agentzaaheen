// "Start here": the steps a judge is led through. Change, add or reorder them here; nothing else knows them.
//
// `go`: the place "Show me" opens, by the names the menu and the tabs show. `ask` puts a question in the chat box
// on Home instead; the judge sends it. `done`: the call the page makes when the step really happened (method and
// address), which ticks it. A step without one is only for looking, so opening it ticks it.
export interface Step {
  title: string;
  text: string;
  go: { project: string; tab: string } | { ask: string };
  done?: RegExp;
}

const LIVE = "Desert Rose Trading"; // the business the demo's agents really work for
const at = (rest: string) => new RegExp(`^POST /api/workspaces/desert-rose/${rest}$`);

export const STEPS: readonly Step[] = [
  {
    title: "Start the team",
    text: "Desert Rose Trading has a team of agents. Press Run now, or open one agent and ask it something.",
    go: { project: LIVE, tab: "Agents" },
    done: at("(?:agents/[^/]+/ask|chains/[^/]+/run)"),
  },
  {
    title: "Watch the Board check the work",
    text: "The Board reads each draft before you do. The first conversation shows what it said to an agent, and the next try. Empty? The team has not worked yet.",
    go: { project: LIVE, tab: "Messages" },
  },
  {
    title: "Say yes to a website fix",
    text: "The first proposal is a wrong price on the website. Read it before and after, approve it, then look at the page.",
    go: { project: LIVE, tab: "Proposals" },
    done: at("proposals/[^/]+/approve"),
  },
  {
    title: "Correct a reply, keep the lesson",
    text: "Edit two drafted replies to make them shorter, and approve and send each. Then a lesson waits for you at the end of this page: accept it.",
    go: { project: LIVE, tab: "Proposals" },
    done: at("lessons/[^/]+/accept"),
  },
  {
    title: "Ask the Board about everything",
    text: "The Board sees all four businesses. A question is ready in the chat: change it or just send it.",
    go: { ask: "Which of my four businesses needs me first, and why?" },
    done: /^POST \/api\/chat$/,
  },
];
