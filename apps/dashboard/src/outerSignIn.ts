// The outer sign-in: a dashboard may sit behind a sign-in proxy of its own (a customer's or ours). When that
// proxy's session ends, it answers every call of the page with a redirect to its sign-in page. A call can't
// follow it: only opening the page again can. This file holds the words and the state for that one case.
import { createContext, useContext } from "react";

// The ApiError code of a call the outer sign-in answered instead of our server (made by the page, never sent).
export const OUTER_SIGN_IN_ENDED = "page.outer_sign_in_ended";
export const OUTER_SIGN_IN_WORDS = "Your sign-in has ended. Reload the page to sign in again.";

// The words for a failure no panel has its own words for: "try again" only when trying again can help.
export function notDone(code: string | null | undefined, otherwise = "That did not work. Please try again."): string {
  return code === OUTER_SIGN_IN_ENDED ? OUTER_SIGN_IN_WORDS : otherwise;
}

// True once the outer sign-in has ended: from then on nothing on the page is live.
export const OuterSignInEndedContext = createContext(false);

export function useOuterSignInEnded(): boolean {
  return useContext(OuterSignInEndedContext);
}
