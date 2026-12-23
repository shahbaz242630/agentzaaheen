// The step after Add a project with a repository (S1a): the server already holds a GitHub key that covers it, so
// the project's own read-only connection is made at once, with one Windows Hello touch and nothing to paste. The
// key never reaches this page. If it does not go through, the project is still there, and this says why.
import { TriangleAlert } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import { ApiError, type ConnectInput } from "../api";
import { connectProblem } from "../format";
import { PasskeyProblem } from "../passkey";
import { connectSaid, connectWithPasskey } from "./connectHelpers";
import { BUTTON, BUTTON_PRIMARY, NOTE_ALERT } from "./ui/controlStyles";

export const GITHUB = "github";

const WHY: Record<string, string> = {
  "connect.not_allowed":
    "Only the owner can use a GitHub key already saved on this server. Ask the owner to connect it, or connect GitHub with a read-only key you made.",
  "connect.no_saved_key":
    "No GitHub key saved on this server can read this repository now. Connect GitHub with a read-only key for it.",
};
const CANCELLED =
  "Windows Hello was closed before confirming, so GitHub was not connected. If Bitwarden or another password manager opened instead, choose its option to use another device.";

function said(failure: unknown): string {
  if (failure instanceof PasskeyProblem && failure.reason === "cancelled") return CANCELLED;
  const own = failure instanceof ApiError && failure.code !== null ? WHY[failure.code] : undefined;
  return own ?? connectSaid(failure);
}

interface Props {
  slug: string;
  name: string;
  repo: string;
  // Connected, or the person goes on without it: open the project.
  onOpen: () => void;
  // Connect GitHub by hand: the Connect screen, for this project and repository.
  onConnect: () => void;
}

export function ConnectRepository({ slug, name, repo, onOpen, onConnect }: Props) {
  const [problem, setProblem] = useState<string | null>(null);
  const asked = useRef(false); // Windows Hello opens once, not once per mount of a development render
  const live = useRef(true);
  const opening = useRef(onOpen);
  useEffect(() => {
    opening.current = onOpen;
  });

  const connect = useCallback(() => {
    const input: ConnectInput = {
      settings: { repo },
      key: "",
      expires_at: null,
      attest_read_only: false,
      use_saved_key: true,
    };
    setProblem(null);
    connectWithPasskey(slug, GITHUB, input).then(
      (result) => {
        if (!live.current) return; // they went elsewhere meanwhile: never pull them back
        if (result.accepted) opening.current();
        else setProblem(connectProblem(result.code) ?? result.says);
      },
      (failure: unknown) => {
        if (live.current) setProblem(said(failure));
      },
    );
  }, [slug, repo]);

  useEffect(() => {
    live.current = true;
    if (!asked.current) {
      asked.current = true;
      connect();
    }
    return () => {
      live.current = false;
    };
  }, [connect]);

  return (
    <section
      aria-labelledby="connect-repository"
      className="flex max-w-[760px] flex-col items-start gap-4 rounded-lg border border-line bg-panel p-5 shadow-panel"
    >
      <h2 id="connect-repository" className="text-[17px] leading-tight font-semibold text-ink">
        {problem === null ? `${name} was added. Connecting its repository…` : `${name} was added, but GitHub is not connected yet`}
      </h2>
      {problem === null ? (
        <p role="status" className="max-w-[62ch] text-sm text-body">
          Confirm with Windows Hello to let {name} read {repo}. It uses the read-only GitHub key already saved on this
          server, which is tested first and never shown.
        </p>
      ) : (
        <>
          <p role="alert" className={`flex items-start gap-2 ${NOTE_ALERT}`}>
            <TriangleAlert className="mt-0.5 size-4 shrink-0 text-alert" aria-hidden="true" />
            {problem}
          </p>
          <p className="max-w-[62ch] text-sm text-body">
            Nothing is lost: the project and its repository are saved. Its agents can read {repo} once GitHub is connected.
          </p>
          <div className="flex flex-wrap gap-3">
            <button type="button" onClick={connect} className={BUTTON_PRIMARY}>
              Try again
            </button>
            <button type="button" onClick={onConnect} className={BUTTON}>
              Connect GitHub
            </button>
            <button type="button" onClick={onOpen} className={BUTTON}>
              Open {name}
            </button>
          </div>
        </>
      )}
    </section>
  );
}
