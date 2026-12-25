// Sentences of the real page that would not be true in the demo, each with the one that is. The page's source
// stays as it is; the build puts these in, and stops if a sentence is not there any more.
export const WORDS = {
  "components/AgentTasks.tsx": [
    [
      "A local model can take 10 to 20 minutes for a research task. You can leave this page.",
      "This takes a minute or two here. You can leave this page.",
    ],
  ],
  "components/AgentsPanel.tsx": [
    [
      '"agents.not_allowed": "That is not allowed from here."',
      '"agents.not_allowed": "This role runs on our platform, not in this demo. The agents you see here really work."',
    ],
  ],
  "components/ScoutPanel.tsx": [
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

// A vite plugin: the sentences above, in the dashboard's own files only.
export function demoWords(folder) {
  const left = new Set(Object.keys(WORDS));
  return {
    name: "demo-words",
    enforce: "pre",
    transform(code, id) {
      const path = id.split("?")[0];
      if (!path.startsWith(`${folder}/`)) return null;
      const name = path.slice(folder.length + 1);
      const pairs = WORDS[name];
      if (pairs === undefined) return null;
      left.delete(name);
      let text = code.replaceAll("\r\n", "\n");
      for (const [from, to, times = 1] of pairs) {
        const found = text.split(from).length - 1;
        if (found !== times) this.error(`${name}: found ${found} times, not ${times}: ${from}`);
        text = text.replaceAll(from, () => to);
      }
      return { code: text, map: null };
    },
    buildEnd(problem) {
      if (problem === undefined && left.size > 0) this.error(`Never seen: ${[...left].join(", ")}`);
    },
  };
}
