// Builds the demo's page: the real dashboard's own source (apps/dashboard/src) in a demo bar, with its own sign-in
// screen, two thin wrappers (ui/src) and the few sentences that would not be true here (words.mjs). It uses the
// dashboard's installed packages, so there is no second package.json to keep in step.
//   node build.mjs          -> ../web-dist
//   node build.mjs --dev    -> http://localhost:5173, the API at :8770
import { createRequire } from "node:module";
import { dirname, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

import { demoWords } from "./words.mjs";

const here = dirname(fileURLToPath(import.meta.url));
const dashboard = resolve(here, "../../dashboard");
const packages = resolve(dashboard, "node_modules");
const from = createRequire(resolve(dashboard, "package.json"));
const load = async (name) => import(pathToFileURL(from.resolve(name)).href);
const { build, createServer, normalizePath } = await load("vite");
const react = (await load("@vitejs/plugin-react")).default;
const tailwind = (await load("@tailwindcss/vite")).default;

const SWAPPED = new Map(
  ["SignInScreen", "ChatPanel", "WorkspaceView"].map((name) => [
    normalizePath(resolve(dashboard, `src/components/${name}.tsx`)),
    resolve(here, `src/${name}.tsx`),
  ]),
);
const own = normalizePath(resolve(here, "src"));

// The dashboard's imports stay as they are; these files are answered with the demo's own.
const swaps = {
  name: "demo-swaps",
  enforce: "pre",
  async resolveId(source, importer, options) {
    if (!source.startsWith(".") || importer?.startsWith(own)) return null; // our own files wrap the real ones
    const found = await this.resolve(source, importer, { ...options, skipSelf: true });
    const swap = found && SWAPPED.get(normalizePath(found.id));
    return swap ? normalizePath(swap) : null;
  },
};

const PACKAGES = ["react", "react-dom", "lucide-react", "zod", "tailwindcss", "@fontsource"];
const config = {
  configFile: false,
  root: here,
  publicDir: resolve(dashboard, "public"),
  plugins: [swaps, demoWords(normalizePath(resolve(dashboard, "src"))), react(), tailwind()],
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
}
