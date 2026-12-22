import { LogIn, RotateCw } from "lucide-react";

import { OUTER_SIGN_IN_WORDS } from "../outerSignIn";
import { BUTTON_PRIMARY } from "./ui/controlStyles";

// Shown over the top of the page once the outer sign-in has ended (see outerSignIn.ts). The page under it stays
// as it is and can still be used, so typed text can be copied; it reloads only when the person presses the button.
export function OuterSignInNotice() {
  return (
    <div className="pointer-events-none fixed inset-x-0 top-0 z-[60] flex justify-center p-3">
      <div
        role="alert"
        className="pointer-events-auto flex w-full max-w-[40rem] flex-wrap items-center gap-3 rounded-lg border border-warn-line bg-panel px-4 py-3 text-[13px] text-ink shadow-float"
      >
        <LogIn className="size-5 shrink-0 text-warn" strokeWidth={1.8} aria-hidden="true" />
        <div className="min-w-[12rem] flex-1">
          <p className="font-medium">{OUTER_SIGN_IN_WORDS}</p>
          <p className="mt-0.5 text-[12.5px] text-body">
            If you were typing something, copy it first: reloading clears it.
          </p>
        </div>
        <button
          type="button"
          className={BUTTON_PRIMARY}
          onClick={() => {
            window.location.reload();
          }}
        >
          <RotateCw className="size-4" strokeWidth={1.8} aria-hidden="true" />
          Reload page
        </button>
      </div>
    </div>
  );
}
