// Step 1: what the judge brings and from where, then a pretend upload of our own sample.
import { AppWindow, Building2, Check, FileText, Folder, GitBranch, Globe, type LucideIcon } from "lucide-react";
import { useEffect, useState } from "react";

import type { Choice } from "./setupApi";
import { Body, Foot } from "./SetupFrame";
import { useCalm } from "./useCalm";

const WHAT: Record<Choice["what"], { icon: LucideIcon; name: string; text: string }> = {
  business: { icon: Building2, name: "A business", text: "Emails, orders and prices" },
  website: { icon: Globe, name: "A website", text: "Pages, prices and news" },
  app: { icon: AppWindow, name: "An app", text: "Code, uptime and payments" },
};
const HOW: Record<Choice["how"], { icon: LucideIcon; name: string; text: string }> = {
  github: { icon: GitBranch, name: "From GitHub", text: "A repository, only ever read" },
  folder: { icon: Folder, name: "Upload a folder", text: "Files from your computer" },
};
const TILE = [
  "relative flex cursor-pointer items-center gap-3 rounded-lg border border-line-strong bg-panel px-4 py-3 shadow-panel transition-colors hover:border-muted",
  "has-checked:border-brand has-checked:bg-brand-soft has-focus-visible:outline-2 has-focus-visible:outline-offset-2 has-focus-visible:outline-brand",
].join(" ");

interface GroupProps<T extends string> {
  name: string;
  title: string;
  all: Record<T, { icon: LucideIcon; name: string; text: string }>;
  value: T;
  onPick: (value: T) => void;
  className: string;
}

function Group<T extends string>({ name, title, all, value, onPick, className }: GroupProps<T>) {
  return (
    <fieldset>
      <legend className="mb-2 text-[13.5px] font-semibold text-ink">{title}</legend>
      <div className={`grid gap-2.5 ${className}`}>
        {(Object.keys(all) as T[]).map((id) => {
          const { icon: Icon, name: label, text } = all[id];
          return (
            <label key={id} className={TILE}>
              <input
                type="radio"
                name={name}
                className="sr-only"
                checked={value === id}
                onChange={() => {
                  onPick(id);
                }}
              />
              <Icon className={`size-5 shrink-0 ${value === id ? "text-brand" : "text-muted"}`} strokeWidth={1.7} aria-hidden="true" />
              <span className="min-w-0 pr-4">
                <span className="block text-[14px] font-medium text-ink">{label}</span>
                <span className="block text-[12.5px] text-muted">{text}</span>
              </span>
              {value === id && <Check className="setup-land absolute top-3 right-3 size-4 text-brand" strokeWidth={2.4} aria-hidden="true" />}
            </label>
          );
        })}
      </div>
    </fieldset>
  );
}

interface Props {
  choice: Choice;
  documents: readonly string[];
  back: boolean;
  onPick: (choice: Choice) => void;
  onBack: () => void;
  onBrought: () => void;
  onPart: (part: number) => void;
}

export function Bring({ choice, documents, back, onPick, onBack, onBrought, onPart }: Props) {
  const [moving, setMoving] = useState(false);
  if (moving) {
    return (
      <Upload
        how={choice.how}
        documents={documents}
        onPart={onPart}
        onBack={() => {
          onPart(0);
          setMoving(false);
        }}
        onBrought={onBrought}
      />
    );
  }
  return (
    <>
      <Body
        title="What do you want to connect?"
        lead="Choose what is closest to yours."
        back={back}
        explain={[
          "In your own install, you point Agent Zaaheen to your real project here.",
          "In this demo each choice brings the same sample: Desert Rose Trading, a made-up business that sells things for the home.",
          "Nothing is taken from your computer or your GitHub.",
        ]}
      >
        <div className="space-y-5">
          <Group
            name="what"
            title="What is it?"
            all={WHAT}
            value={choice.what}
            className="min-[640px]:grid-cols-3"
            onPick={(what) => {
              onPick({ ...choice, what });
            }}
          />
          <Group
            name="how"
            title="Where is it?"
            all={HOW}
            value={choice.how}
            className="min-[640px]:grid-cols-2"
            onPick={(how) => {
              onPick({ ...choice, how });
            }}
          />
        </div>
      </Body>
      <Foot
        back={onBack}
        locked={false}
        problem={null}
        main={{
          label: choice.how === "folder" ? "Upload the sample folder" : "Connect the sample repository",
          onClick: () => {
            setMoving(true);
          },
        }}
      />
    </>
  );
}

const TICK_MS = 80;

interface UploadProps {
  how: Choice["how"];
  documents: readonly string[];
  onPart: (part: number) => void;
  onBack: () => void;
  onBrought: () => void;
}

function Upload({ how, documents, onPart, onBack, onBrought }: UploadProps) {
  const calm = useCalm();
  const [done, setDone] = useState(0); // of 1
  const full = done >= 1;

  useEffect(() => {
    const step = TICK_MS / (calm ? 800 : 2600);
    const timer = setInterval(() => {
      setDone((before) => Math.min(1, before + step));
    }, TICK_MS);
    return () => {
      clearInterval(timer);
    };
  }, [calm]);
  useEffect(() => {
    onPart(done);
  }, [done, onPart]);
  useEffect(() => {
    if (!full) return;
    const timer = setTimeout(onBrought, 650); // long enough to see the last tick
    return () => {
      clearTimeout(timer);
    };
  }, [full, onBrought]);

  const folder = how === "folder";
  const Icon = folder ? Folder : GitBranch;
  const percent = Math.round(done * 100);
  return (
    <>
      <Body
        title={folder ? "Uploading the sample folder" : "Reading the sample repository"}
        lead="A pretend one: these files are ours and are already here."
        explain={[
          "The files below are the ones the scout reads in the next step.",
          "In your own install they stay on your own server, and you choose which AI model may read them.",
          "The sample orders and price list come with them.",
        ]}
      >
        <div className="rounded-lg border border-line bg-panel shadow-panel">
          <div className="flex items-center gap-3 px-4 pt-4">
            <span className="grid size-[34px] shrink-0 place-items-center rounded-[7px] bg-brand-soft text-brand" aria-hidden="true">
              <Icon className="size-[18px]" strokeWidth={1.8} />
            </span>
            <span className="min-w-0 flex-1">
              <span className="block truncate text-[14px] font-medium text-ink">desert-rose-trading</span>
              <span className="block text-[12.5px] text-muted">Sample {folder ? "folder" : "repository"}</span>
            </span>
            <span className="figure text-[14px] text-ink">{percent}%</span>
          </div>
          <div
            role="progressbar"
            aria-label="Pretend upload"
            aria-valuenow={percent}
            aria-valuemin={0}
            aria-valuemax={100}
            className="mx-4 mt-3 mb-1 h-1.5 overflow-hidden rounded-full bg-raised"
          >
            <div
              className={`h-full origin-left rounded-full transition-[transform,background-color] duration-150 ease-linear ${full ? "bg-ok" : "bg-brand"}`}
              style={{ transform: `scaleX(${done})` }}
            />
          </div>
          <ul className="divide-y divide-line px-4 pb-1">
            {documents.map((name, n) => {
              const here = done >= (n + 1) / documents.length;
              return (
                <li key={name} className={`flex items-center gap-2.5 py-2.5 font-mono text-[12.5px] transition-colors ${here ? "text-ink" : "text-muted"}`}>
                  <FileText className="size-4 shrink-0" strokeWidth={1.7} aria-hidden="true" />
                  <span className="min-w-0 flex-1 truncate">{name}</span>
                  {here && <Check className="setup-land size-4 text-ok" strokeWidth={2.4} aria-hidden="true" />}
                </li>
              );
            })}
          </ul>
        </div>
      </Body>
      <Foot
        back={onBack}
        locked={false}
        problem={null}
        main={{ label: full ? "Connected" : folder ? "Uploading…" : "Reading…", off: true, busy: !full, onClick: () => undefined }}
      />
    </>
  );
}
