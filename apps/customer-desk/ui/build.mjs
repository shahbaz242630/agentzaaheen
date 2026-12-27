// Builds the demo's page: the real dashboard's own source (apps/dashboard/src) inside a demo bar, with only the
// files and words named below changed. It uses the dashboard's installed packages, so there is no second
// package.json to keep in step.   node build.mjs          -> ../web-dist
//                                 node build.mjs --dev    -> http://localhost:5173, the API at :8770
import { readFileSync, readdirSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, relative, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

import { WORDS } from "./words.mjs";
import { NOT_SAID, sayYes } from "./yesWords.mjs";

const here = dirname(fileURLToPath(import.meta.url));
const dashboard = resolve(here, "../../dashboard");
const packages = resolve(dashboard, "node_modules");
const from = createRequire(resolve(dashboard, "package.json"));
const load = async (name) => import(pathToFileURL(from.resolve(name)).href);
const { build, createServer, normalizePath } = await load("vite");
const react = (await load("@vitejs/plugin-react")).default;
const tailwind = (await load("@tailwindcss/vite")).default;

// The dashboard's file, and the demo's own that answers for it. A file here may still import the one it replaces.
const SWAPPED = new Map(
  [
    ["components/SignInScreen.tsx", "SignInScreen.tsx"],
    ["components/ui/LiveBadge.tsx", "DemoBadge.tsx"], // nothing here claims to be live
    ["components/connectHelpers.ts", "demoConnect.ts"], // nor does a connection
    ["outerSignIn.ts", "demoWords.ts"], // the words for "not available in this demo"
    ["components/ConnectWizard.tsx", "NoKeys.tsx"],
    ["components/ChatCloudSetup.tsx", "NoKeys.tsx"],
    ["components/ConnectionDetail.tsx", "demoConnection.tsx"],
    ["components/ui/KeyDetail.tsx", "demoKeyDetail.tsx"],
    ["components/WorkspaceView.tsx", "WorkspaceView.tsx"], // follows running work
    ["components/BoardView.tsx", "HomeView.tsx"], // after the set-up: where things stand, the areas, the team
    ["components/AddProject.tsx", "AddProject.tsx"], // adds a sample business, nothing of the visitor's own
    ["components/homeData.ts", "homeWords.ts"], // Home in two short sentences
    ["components/FoldersPanel.tsx", "FoldersPanel.tsx"], // a place to bring a file
  ].map(([theirs, ours]) => [
    normalizePath(resolve(dashboard, "src", theirs)),
    normalizePath(resolve(here, "src", ours)),
  ]),
);

// A few words inside a bigger file. The build stops when one is not there exactly so often, so none is lost unseen.
const PATCHED = new Map(
  [
    // Home opens on its projects, not on an empty page; with one business, on what waits for the owner.
    ["components/BoardView.tsx", [
      ["useState<HomeTab | null>(null)", 'useKeptTab<HomeTab | null>("home", workspaces.length > 1 ? "projects" : "outstanding")'],
      // What waits is one number everywhere, so Home counts replies and lessons too (ui/src/homeCounts.ts).
      ['import { useSettings } from "../settings";', 'import { emailsAndReplies, resultsAndLessons } from "../../../customer-desk/ui/src/homeCounts";\nimport { useKeptTab } from "../../../customer-desk/ui/src/places";\nimport { useSettings } from "../settings";'],
      ["useEach(workspaces, api.emailsWaiting)", "useEach(workspaces, emailsAndReplies)"],
      ["useEach(workspaces, readChainResults)", "useEach(workspaces, resultsAndLessons)"],
      // Each business with its own team and what waits there (ui/src/Businesses.tsx).
      ['import { type Added, AddProject } from "./AddProject";', 'import { Businesses } from "../../../customer-desk/ui/src/Businesses";\nimport { type Added, AddProject } from "./AddProject";'],
      ["<ProjectTiles workspaces={workspaces} details={details} onOpen={onOpen} />", "<Businesses workspaces={workspaces} agents={agents} proposals={proposals} emails={emails} chains={chains} onOpen={onOpen} />"],
      // The figures stand beside the words only where both have room; the chat takes a part of the width.
      ["min-[860px]:grid-cols-[minmax(0,1fr)_auto] min-[860px]:items-end", "min-[1400px]:grid-cols-[minmax(0,1fr)_auto] min-[1400px]:items-end"],
      ["flex-col-reverse min-[860px]:text-right", "flex-col-reverse min-[1400px]:text-right"],
    ]],
    ["components/AppShell.tsx", [
      ["Signed in with Windows Hello", "Signed in to the demo"],
      ["signed in with Windows Hello", "signed in to the demo"],
    ]],
    // Its tabs are places in the browser's history too (ui/src/places.ts). A Connect card opens the page anew.
    ["components/CustomizeView.tsx", [
      ['import { useEffect, useState } from "react";', 'import { useEffect, useState } from "react";\n\nimport { LookOnly } from "../../../customer-desk/ui/src/LookOnly";\nimport { useKeptTab } from "../../../customer-desk/ui/src/places";'],
      ["useState<Tab>(", 'useKeptTab<Tab>("customize", '],
      ["useState<SettingsPart>(", 'useKeptTab<SettingsPart>("settings", '],
      ["useState<Shelf>(", 'useKeptTab<Shelf>("shelf", '],
      ['    setTab("connector");\n    setShelf("yours");\n', ""],
      // What can only be looked at says so first, and offers no button that would be refused (ui/src/LookOnly.tsx).
      // Uploaded plugins have a list of their own, which this number leaves out.
      ["{counts[kind]}", '{kind === "plugin" && counts[kind] === 0 ? "" : counts[kind]}'],
      ["<SiteAddressPanel canSign={canSign} />", "<LookOnly><SiteAddressPanel canSign={canSign} /></LookOnly>"],
      ["<ModelHostsPanel canSign={canSign} />", "<LookOnly><ModelHostsPanel canSign={canSign} /></LookOnly>"],
      ["<NameCheckPanel focus={focusNames} />", "<LookOnly><NameCheckPanel focus={focusNames} /></LookOnly>"],
      ["{passkey?.enrolled === true && <YourPasskeysPanel />}\n          <MembersPanel />", "<LookOnly>{passkey?.enrolled === true && <YourPasskeysPanel />}<MembersPanel /></LookOnly>"],
    ]],
    ["components/SettingsPanel.tsx", [
      ["confirmed with Windows Hello.", "after your yes."],
      ['<input\n              type="time"', "<TimeField", 2],
      ['from "../settings";', 'from "../settings";\nimport { TimeField } from "../../../customer-desk/ui/src/dates";'],
    ]],
    // The forms that take a key inside these two never open.
    ["components/ModelHostsPanel.tsx", [
      ["found.switches && !adding ? (", "false ? ("],
      ["{adding && (", "{false && ("],
      ["<p>Last test: {host.verdict}</p>", "<p>Last test: {verdictWords(host.verdict)}</p>"],
      ['                disabled={busy}\n                onChange={(event) => {\n                  if (event.target.value !== "") onMove', '                disabled\n                onChange={(event) => {\n                  if (event.target.value !== "") onMove'],
    ]],
    ["components/PublishingSetup.tsx", [
      ["{page.may_connect && !replacing && (", "{false && ("],
      ["{page.may_connect ? (", "{false ? ("],
    ]],
    ...Object.entries(WORDS),
  ].map(([file, changes], place, all) => {
    if (all.findIndex(([other]) => other === file) !== place) throw new Error(`Patched in two places: ${file}`);
    return [normalizePath(resolve(dashboard, "src", file)), changes];
  }),
);

// Every dashboard file with a box for a key, and what closes it here. A new one stops the build until it is closed.
const KEY_BOXES = {
  "components/AlertKeysPanel.tsx": "demoKeyDetail",
  "components/ClaudeKeyPanel.tsx": "demoKeyDetail",
  "components/McpPanel.tsx": "demoKeyDetail",
  "components/ModelKeyPanel.tsx": "demoKeyDetail",
  "components/ServerTokenPanel.tsx": "demoKeyDetail",
  "components/ServiceKeysPanel.tsx": "demoKeyDetail",
  "components/ChatCloudSetup.tsx": "swapped",
  "components/ConnectWizard.tsx": "swapped",
  "components/ConnectionDetail.tsx": "swapped",
  "components/ModelHostsPanel.tsx": "patched",
  "components/PublishingSetup.tsx": "patched",
};

function checkKeyBoxes() {
  const source = resolve(dashboard, "src");
  const found = readdirSync(source, { recursive: true, withFileTypes: true })
    .filter((file) => file.isFile() && file.name.endsWith(".tsx") && !file.name.endsWith(".test.tsx"))
    .map((file) => resolve(file.parentPath, file.name))
    .filter((file) => /type=(?:"password"|\{)/.test(readFileSync(file, "utf8")))
    .map((file) => normalizePath(relative(source, file)));
  const open = found.filter((file) => !Object.hasOwn(KEY_BOXES, file));
  if (open.length > 0) throw new Error(`A box for a key is not closed in the demo: ${open.join(", ")}`);
}

const patched = new Set();
const swaps = {
  name: "demo-swaps",
  enforce: "pre",
  buildStart: checkKeyBoxes,
  async resolveId(source, importer, options) {
    if (!source.startsWith(".")) return null;
    const found = await this.resolve(source, importer, { ...options, skipSelf: true });
    const swap = found && SWAPPED.get(normalizePath(found.id));
    return swap && swap !== normalizePath(importer ?? "") ? swap : null;
  },
  transform(code, id) {
    const changes = PATCHED.get(normalizePath(id));
    if (changes === undefined) return null;
    let text = code.replaceAll("\r\n", "\n");
    for (const [from, to, times = 1] of changes) {
      if (text.split(from).length !== times + 1) throw new Error(`"${from}" is not ${times} times in ${id}`);
      text = text.replaceAll(from, () => to);
    }
    patched.add(normalizePath(id));
    return { code: text, map: null };
  },
};

// A judge has no Windows Hello: the owner's yes is a click here (yesWords.mjs).
const ours = normalizePath(resolve(dashboard, "src"));
const yesWords = {
  name: "demo-yes-words",
  enforce: "pre",
  transform(code, id) {
    if (!normalizePath(id).startsWith(`${ours}/`) || !/\.tsx?$/.test(id)) return null;
    const said = sayYes(code);
    return said === code ? null : { code: said, map: null };
  },
};

// The built page, before anybody may use it: our CSP allows no inline script or style and no other address.
const NEVER = [
  [/\.html$/, /<script(?![^>]*\ssrc="\/)|<style|\sstyle=|\son[a-z]+=|(?:src|href)="(?!\/)/, "something inline or from outside"],
  [/\.css$/, /url\(\s*["']?(?:https?:|\/\/|data:)|@import/, "an address outside"],
  [/\.js$/, /(?:fetch|EventSource|WebSocket|sendBeacon|import)\(\s*["'`](?:https?:|wss?:|\/\/)/, "a call to outside"],
  [/\.(?:html|css|js)$/, /sk-ant-[\w-]{16}|(?:sk|rk)_live_\w{8}|gh[pousr]_\w{20}|github_pat_\w{20}|AKIA[A-Z0-9]{16}|-----BEGIN [A-Z ]*KEY-----/, "a key"],
  [/\.js$/, NOT_SAID, "words for a passkey that no rule in yesWords.mjs covers"],
  [/\.js$/, /\btype:\s*["'`]time["'`]|DateTimeFormat\((?:void 0|undefined)\s*,/, "a time in the browser's own way (src/dates.tsx)"],
];

function checkBuilt(folder) {
  for (const file of readdirSync(folder, { recursive: true }).map(String)) {
    for (const [kind, never, what] of NEVER) {
      if (!kind.test(file)) continue;
      const found = never.exec(readFileSync(resolve(folder, file), "utf8"));
      if (found === null) continue;
      const around = what === "a key" ? "not shown" : found.input.slice(Math.max(0, found.index - 60), found.index + 60);
      throw new Error(`${file} holds ${what}: ${around}`);
    }
  }
}

const PACKAGES = ["react", "react-dom", "lucide-react", "zod", "tailwindcss", "@fontsource"];
const config = {
  configFile: false,
  root: here,
  publicDir: resolve(dashboard, "public"),
  plugins: [swaps, yesWords, react(), tailwind()],
  resolve: {
    alias: PACKAGES.map((name) => ({ find: new RegExp(`^${name}(?=/|$)`), replacement: normalizePath(resolve(packages, name)) })),
  },
  build: {
    outDir: resolve(here, "../web-dist"),
    emptyOutDir: true,
    assetsInlineLimit: 0,
    modulePreload: { polyfill: false },
    sourcemap: false,
    chunkSizeWarningLimit: 1500,
  },
  server: {
    fs: { allow: [resolve(here, "../..")] },
    proxy: { "/api": { target: "http://localhost:8770" }, "/shop": { target: "http://localhost:8770" } },
  },
};

if (process.argv.includes("--dev")) {
  const server = await createServer(config);
  await server.listen();
  server.printUrls();
} else {
  await build(config);
  const missed = [...PATCHED.keys()].filter((file) => !patched.has(file));
  if (missed.length > 0) throw new Error(`Never patched: ${missed.join(", ")}`);
  checkBuilt(config.build.outDir);
}
