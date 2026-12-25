// Turning a draft down asks why, if the owner wants to say: the agents learn from it (desk/advice.py).
import { useEffect, useState } from "react";

import { api, type Decided, type DraftStepped } from "../../../dashboard/src/api";
import { BUTTON, BUTTON_PRIMARY, FIELD } from "../../../dashboard/src/components/ui/controlStyles";
import { PasskeyProblem } from "../../../dashboard/src/passkey";
import { Modal } from "./Modal";

let show: ((answer: (reason: string | null) => void) => void) | null = null;

function why(): Promise<string> {
  return new Promise((resolve, reject) => {
    if (show === null) {
      resolve("");
      return;
    }
    show((reason) => {
      if (reason === null) reject(new PasskeyProblem("cancelled"));
      else resolve(reason);
    });
  });
}

async function turnDown<T>(slug: string, path: string, read: () => Promise<T>, plain: () => Promise<T>): Promise<T> {
  if (slug !== "desert-rose") return plain(); // no agent works in the samples, so none would learn
  const reason = (await why()).trim();
  if (reason === "") return plain();
  const answer = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-AgentZaaheen-Request": "1" },
    body: JSON.stringify({ reason }),
  });
  if (!answer.ok) return plain(); // the plain step says in the page's own words what is wrong
  return read();
}

export function rejectDraft(slug: string, id: string): Promise<DraftStepped> {
  return turnDown(
    slug,
    `/api/workspaces/${slug}/email-drafts/${id}/reject`,
    async () => ({ verdict: "email_draft.rejected", detail: null, page: await api.emailDrafts(slug) }),
    () => api.rejectEmailDraft(slug, id),
  );
}

export function rejectProposal(slug: string, id: string): Promise<Decided> {
  return turnDown(
    slug,
    `/api/workspaces/${slug}/proposals/${id}/reject`,
    async () => ({ verdict: "proposal.rejected", outcome: null, proposals: await api.proposals(slug) }),
    () => api.rejectProposal(slug, id),
  );
}

export function ReasonHost() {
  const [answer, setAnswer] = useState<((reason: string | null) => void) | null>(null);
  const [text, setText] = useState("");
  useEffect(() => {
    show = (next) => {
      setText("");
      setAnswer(() => next);
    };
    return () => {
      show = null;
    };
  }, []);
  if (answer === null) return null;
  const end = (reason: string | null) => {
    answer(reason);
    setAnswer(null);
  };
  return (
    <Modal
      title="Turn it down?"
      onClose={() => {
        end(null);
      }}
    >
      <label htmlFor="demo-reason" className="mt-2 block text-[13.5px] text-body">
        Why, if you want to say. When you give the same reason twice, your agents propose a lesson.
      </label>
      <textarea
        id="demo-reason"
        className={`${FIELD} mt-2 min-h-20 w-full`}
        maxLength={500}
        placeholder="Such as: too long"
        value={text}
        onChange={(event) => {
          setText(event.target.value);
        }}
      />
      <div className="mt-4 flex flex-wrap justify-end gap-2">
        <button
          type="button"
          className={`${BUTTON} min-h-10`}
          onClick={() => {
            end(null);
          }}
        >
          Keep it
        </button>
        <button
          type="button"
          className={`${BUTTON_PRIMARY} min-h-10`}
          onClick={() => {
            end(text);
          }}
        >
          Turn it down
        </button>
      </div>
    </Modal>
  );
}
