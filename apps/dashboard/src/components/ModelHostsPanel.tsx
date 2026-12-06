// The tenant's model hosts on the Customize page (ADR-046 slice 1), read only. Each host shows its label, the
// host's name (never its full address or a key), whether customer data may go there, what it is used for and
// which jobs it does, and what its last test found. The first host is written once from --model-url at start;
// adding, testing and removing hosts come in a later slice.
import { Cpu, Lock, Globe } from "lucide-react";
import { useEffect, useState } from "react";

import { api, type HostUse, type ModelHost, type ModelHosts, type ModelJob } from "../api";
import { ago } from "../format";
import { BADGE } from "./ui/controlStyles";
import { Panel } from "./ui/Panel";
import { StateTag } from "./ui/StateTag";

const USE: Record<HostUse, string> = { chat: "Chat", embed: "Meaning", search: "Web search" };
const JOB: Record<ModelJob, string> = {
  level2: "Level 2",
  level2b: "Level 2b",
  embed: "Meaning",
  search: "Web search",
  level3: "Level 3",
  level4: "Level 4",
};
const KIND: Record<ModelHost["kind"], string> = {
  openai_compatible: "OpenAI-compatible",
  anthropic: "Anthropic",
  openai_cloud: "OpenAI",
  searxng: "SearXNG",
};

function lastTest(host: ModelHost): string {
  if (host.tested_at === null) return "Not tested yet.";
  const found = [
    host.context_tokens === null ? null : `${host.context_tokens.toLocaleString("en")} tokens of context`,
    host.embed_dims === null ? null : `meanings of ${host.embed_dims} numbers`,
  ].filter((part) => part !== null);
  const passed = host.verdict === "model_host.passed" ? "passed" : "did not pass";
  return `Last tested ${ago(host.tested_at)}: ${passed}${found.length > 0 ? `, ${found.join(", ")}` : ""}.`;
}

function HostRow({ host }: { host: ModelHost }) {
  return (
    <li className="flex flex-col gap-1.5 px-4 py-3">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-mono text-[13px] font-medium text-ink">{host.label}</span>
        <span className="text-[13px] text-muted">{host.host}</span>
        <span className="ml-auto">
          {host.trust === "private" ? (
            <StateTag tone="ok" icon={Lock}>
              Your model host (private)
            </StateTag>
          ) : (
            <StateTag tone="plain" icon={Globe}>
              Cloud: no customer data
            </StateTag>
          )}
        </span>
      </div>
      <div className="flex flex-wrap items-center gap-1.5">
        <span className={BADGE}>{KIND[host.kind]}</span>
        {host.uses.map((use) => (
          <span key={use} className={BADGE}>
            {USE[use]}
          </span>
        ))}
      </div>
      <p className="text-[13px] text-body">
        {host.jobs.length > 0 ? `Does: ${host.jobs.map((job) => JOB[job]).join(", ")}.` : "Does no job yet."}{" "}
        <span className="text-muted">{lastTest(host)}</span>
      </p>
    </li>
  );
}

export function ModelHostsPanel() {
  const [found, setFound] = useState<ModelHosts | null | "failed">(null);

  useEffect(() => {
    let live = true;
    api.modelHosts().then(
      (answer) => {
        if (live) setFound(answer);
      },
      () => {
        if (live) setFound("failed");
      },
    );
    return () => {
      live = false;
    };
  }, []);

  return (
    <Panel
      title={
        <span className="inline-flex items-center gap-2">
          <Cpu className="size-4 text-muted" aria-hidden="true" />
          Models
        </span>
      }
      meta="read only for now"
      bodyClassName=""
    >
      {found === null ? (
        <p className="px-4 py-3 text-[13px] text-muted">Loading the model hosts…</p>
      ) : found === "failed" ? (
        <p className="px-4 py-3 text-[13px] text-muted">The model hosts could not be loaded. Reload the page to try again.</p>
      ) : !found.switches ? (
        <p className="px-4 py-3 text-[13px] text-muted">
          Model hosts are kept in the laptop database: start the dashboard with --switches to see them.
        </p>
      ) : found.hosts.length === 0 ? (
        <p className="px-4 py-3 text-[13px] text-muted">No model connected: answers by search only.</p>
      ) : (
        <ul className="divide-y divide-line">
          {found.hosts.map((host) => (
            <HostRow key={host.label} host={host} />
          ))}
        </ul>
      )}
    </Panel>
  );
}
