// Home's two sentences, short: how the businesses are, and how much waits. The list itself is under Action required.
export * from "../../../dashboard/src/components/homeData";
import * as theirs from "../../../dashboard/src/components/homeData";

export const healthSentence: typeof theirs.healthSentence = (workspaces) => {
  const [only] = workspaces;
  if (workspaces.length !== 1 || only === undefined) return theirs.healthSentence(workspaces);
  if (only.health === "ok") return `${only.name} is all good.`;
  if (only.health === "warn" || only.health === "alert") return `${only.name} needs a look.`;
  return `${only.name} has no news yet.`;
};

type Said = typeof theirs.waitingSentence;
export const waitingSentence: Said = (workspaces, proposals, requests, emails, chains, unowned) => {
  const total = theirs.actionCount(workspaces, proposals, emails ?? {}, requests, chains, unowned);
  if (total === 0) return theirs.waitingSentence(workspaces, proposals, requests, emails, chains, unowned);
  const said = total === 1 ? "1 thing waits for you" : `${String(total)} things wait for you`;
  if (workspaces.length < 2) return `${said}.`;
  const shares = workspaces
    .map((one) => ({ name: one.name, n: theirs.actionCount([one], proposals, emails ?? {}, 0, chains) }))
    .sort((a, b) => b.n - a.n);
  const first = shares[0];
  if (first === undefined || first.n * 2 <= total) return `${said}.`;
  return `${said}, ${first.n === total ? "all" : "most"} of them at ${first.name}.`;
};
