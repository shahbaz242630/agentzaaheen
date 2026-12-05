// The Customize page's switches (ADR-030): off at once (after a confirm on the
// page), "Ask to switch on" files a request, and a waiting request can be
// withdrawn, refused, or approved with your passkey (Windows Hello, ADR-SEC-007).
import {
  CircleCheck,
  CircleMinus,
  Clock,
  Eye,
  ScanFace,
  Power,
  TriangleAlert,
  Undo2,
  X,
  type LucideIcon,
} from "lucide-react";
import { useState } from "react";

import type { ItemState, Kind, SwitchRequest } from "../api";
import { BUTTON, BUTTON_DANGER, BUTTON_PRIMARY, type ChipTone } from "./ui/controlStyles";
import { Panel } from "./ui/Panel";
import { StateTag } from "./ui/StateTag";

// Each state has its own icon and words, never colour alone.
const STATE: Record<ItemState, { label: string; tone: ChipTone; icon: LucideIcon }> = {
  on: { label: "On", tone: "ok", icon: CircleCheck },
  off: { label: "Off", tone: "plain", icon: CircleMinus },
  changed: { label: "Off: changed since approved", tone: "warn", icon: TriangleAlert },
  view_only: { label: "View only (unsigned)", tone: "plain", icon: Eye },
};

// The server's reason codes, in plain English.
const REASON: Record<string, string> = {
  "registry.not_allowed": "That isn't allowed from here.",
  "registry.unknown_item": "That item no longer exists. Reload the page.",
  "registry.view_only": "Outside plugins are view only until they can be signed and checked.",
  "registry.not_on": "It is already off.",
  "registry.not_off": "It is already on.",
  "registry.already_asked": "You have already asked; it is waiting for approval.",
  "registry.unknown_request": "That request was already withdrawn or decided.",
  "registry.read_only": "Switches need the laptop database. Start the dashboard with --switches.",
  "registry.store_unavailable": "The laptop database did not answer. Is it running?",
  "registry.stale": "Its files changed since you asked, so it can't be approved. Withdraw it and ask again.",
  "registry.no_passkey": "Set up your passkey first: choose Set up Windows Hello on the sign-in page.",
  "registry.passkey_failed": "Windows Hello did not confirm it, so nothing was switched on. Please try again.",
  "passkey.wrong_code": "That code doesn't match the one shown when the dashboard started.",
  "passkey.enrol_closed": "Passkey set-up is closed. Start the dashboard with --enrol-passkey to open it.",
  "passkey.not_verified": "Windows Hello did not confirm it. Please try again.",
  "passkey.first_run_closed": "A passkey is already set up on this computer, so a new one can't be added here.",
  "passkey.not_local": "Windows Hello can only be set up from this computer, with the dashboard open at localhost.",
  "claude_key.bad_key": "That doesn't look like a Claude API key (they start with sk-ant-). Copy it again from the Claude Console.",
  "claude_key.passkey_failed": "Windows Hello did not confirm it, so the key was not saved. Please try again.",
  "claude_key.no_vault": "The vault has no master key yet. Run: uv run python -m tools.vault_key make-key, then restart the dashboard.",
  "claude_key.read_only": "Saving the Claude key needs the laptop database. Start the dashboard with --switches.",
  "claude_key.store_unavailable": "The laptop database did not answer. Is it running?",
  "server_token.bad_token": "That doesn't look like a Cloudflare service token. Copy both parts again from Cloudflare.",
  "server_token.passkey_failed": "Windows Hello did not confirm it, so the token was not saved. Please try again.",
  "server_token.no_vault": "The vault has no master key yet. Run: uv run python -m tools.vault_key make-key, then restart the dashboard.",
  "server_token.read_only": "Saving the server token needs the laptop database. Start the dashboard with --switches.",
  "server_token.store_unavailable": "The laptop database did not answer. Is it running?",
  "model_key.bad_key": "That doesn't look like our server model's key. Copy it again: it is letters and digits only.",
  "model_key.passkey_failed": "Windows Hello did not confirm it, so the model key was not saved. Please try again.",
  "model_key.no_vault": "The vault has no master key yet. Run: uv run python -m tools.vault_key make-key, then restart the dashboard.",
  "model_key.read_only": "Saving the model key needs the laptop database. Start the dashboard with --switches.",
  "model_key.store_unavailable": "The laptop database did not answer. Is it running?",
};

export function reason(code: string | null): string {
  return (code && REASON[code]) ?? "That did not work. Please try again.";
}

export function StatePill({ state }: { state: ItemState }) {
  const look = STATE[state];
  return (
    <StateTag tone={look.tone} icon={look.icon}>
      {look.label}
    </StateTag>
  );
}

const QUIET = BUTTON;
const STRONG = BUTTON_DANGER;
const APPROVE = BUTTON_PRIMARY;

interface SwitchProps {
  name: string;
  state: ItemState;
  waiting: boolean;
  busy: boolean;
  onSwitchOff: () => void;
  onRequest: () => void;
}

export function SwitchControl({ name, state, waiting, busy, onSwitchOff, onRequest }: SwitchProps) {
  const [confirming, setConfirming] = useState(false);
  if (state === "view_only") return null;
  if (state === "on") {
    return confirming ? (
      <div
        role="group"
        aria-label={`Switch ${name} off?`}
        className="flex flex-col gap-2.5 rounded-md border border-line bg-well p-3"
      >
        <p className="text-[13px] text-ink">
          Switch {name} off? To switch it back on, you ask and then approve it with your passkey.
        </p>
        <div className="flex gap-2">
          <button
            type="button"
            className={STRONG}
            disabled={busy}
            onClick={() => {
              setConfirming(false);
              onSwitchOff();
            }}
          >
            <Power className="size-4" aria-hidden="true" />
            Switch off
          </button>
          <button
            type="button"
            className={QUIET}
            onClick={() => {
              setConfirming(false);
            }}
          >
            Keep it on
          </button>
        </div>
      </div>
    ) : (
      <button
        type="button"
        className={`${QUIET} self-start`}
        disabled={busy}
        onClick={() => {
          setConfirming(true);
        }}
      >
        <Power className="size-4" aria-hidden="true" />
        Switch off
      </button>
    );
  }
  if (waiting) {
    return (
      <p className="inline-flex items-center gap-1.5 text-[13px] text-muted">
        <Clock className="size-4" aria-hidden="true" />
        Waiting for your approval
      </p>
    );
  }
  return (
    <button type="button" className={`${QUIET} self-start`} disabled={busy} onClick={onRequest}>
      Ask to switch on
    </button>
  );
}

interface RequestsProps {
  requests: SwitchRequest[];
  title: (kind: Kind, id: string) => string;
  busy: boolean;
  canApprove: boolean;
  onWithdraw: (requestId: string) => void;
  onApprove: (requestId: string) => void;
  onRefuse: (requestId: string) => void;
}

const KIND_LABEL: Record<Kind, string> = { connector: "Connector", skill: "Skill", plugin: "Plugin" };

export function RequestList({ requests, title, busy, canApprove, onWithdraw, onApprove, onRefuse }: RequestsProps) {
  if (requests.length === 0) return null;
  return (
    <Panel
      title="Waiting for approval"
      meta={requests.length === 1 ? "1 waiting" : `${String(requests.length)} waiting`}
      bodyClassName=""
    >
      <p className="px-4 pt-3 text-[13px] text-muted">
        Nothing switches on until you approve it with your passkey (Windows Hello asks each time).
      </p>
      <ul className="flex flex-col divide-y divide-line">
        {requests.map((request) => (
          <li key={request.id} className="flex flex-wrap items-center justify-between gap-3 px-4 py-3.5">
            <div className="min-w-0">
              <p className="font-medium text-ink">{title(request.kind, request.item_id)}</p>
              <p className="text-xs text-muted">
                {KIND_LABEL[request.kind]} · asked{" "}
                <span className="font-mono tabular">{new Date(request.requested_at).toLocaleString()}</span>
              </p>
              {request.stale && (
                <p className="mt-1 inline-flex items-center gap-1.5 text-xs text-ink">
                  <TriangleAlert className="size-3.5 text-warn" aria-hidden="true" />
                  Its files changed since you asked, so it can't be approved. Withdraw it and ask again.
                </p>
              )}
            </div>
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                className={APPROVE}
                disabled={busy || request.stale || !canApprove}
                aria-label={`Approve ${title(request.kind, request.item_id)} with your passkey`}
                onClick={() => {
                  onApprove(request.id);
                }}
              >
                <ScanFace className="size-4" aria-hidden="true" />
                Approve
              </button>
              <button
                type="button"
                className={QUIET}
                disabled={busy}
                aria-label={`Refuse ${title(request.kind, request.item_id)}`}
                onClick={() => {
                  onRefuse(request.id);
                }}
              >
                <X className="size-4" aria-hidden="true" />
                Refuse
              </button>
              <button
                type="button"
                className={QUIET}
                disabled={busy}
                aria-label={`Withdraw the request for ${title(request.kind, request.item_id)}`}
                onClick={() => {
                  onWithdraw(request.id);
                }}
              >
                <Undo2 className="size-4" aria-hidden="true" />
                Withdraw
              </button>
            </div>
          </li>
        ))}
      </ul>
    </Panel>
  );
}
