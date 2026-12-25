// The server's one code for a step that is real in a customer's own install and cannot be done here.
export * from "../../../dashboard/src/outerSignIn";
import { notDone as theirs } from "../../../dashboard/src/outerSignIn";

export const NOT_HERE = "demo.not_here";
export const NOT_HERE_WORDS =
  "Not available in this demo, so nothing changed. It works in your own install, where you connect your own services.";

export function notDone(code: string | null | undefined, otherwise?: string): string {
  return code === NOT_HERE ? NOT_HERE_WORDS : theirs(code, otherwise);
}
