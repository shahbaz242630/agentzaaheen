// Step 1: what the judge brings and from where, then a pretend upload of our own sample.
import { AppWindow, Building2, Folder, GitBranch, Globe, Layers, type LucideIcon, ShoppingBag } from "lucide-react";
import { useEffect, useState } from "react";

import type { Choice } from "./setupApi";
import { Body, Foot } from "./SetupFrame";
import { Files, Thin, Thing, Tick } from "./SetupParts";
import { useCalm } from "./useCalm";

const WHAT: Record<Choice["what"], { icon: LucideIcon; name: string; text: string }> = {
  business: { icon: Building2, name: "A business", text: "Emails, orders and prices" },
  website: { icon: Globe, name: "A website", text: "Pages, prices and news" },
  shop: { icon: ShoppingBag, name: "An online store", text: "Products, orders and customers" },
  app: { icon: AppWindow, name: "An app", text: "Code, uptime and payments" },
  saas: { icon: Layers, name: "A SaaS product", text: "Subscriptions, support and uptime" },
};
const HOW: Record<Choice["how"], { icon: LucideIcon; name: string; text: string }> = {
  github: { icon: GitBranch, name: "From GitHub", text: "A repository, only ever read" },
  folder: { icon: Folder, name: "Upload a folder", text: "Files from your computer" },
};
const ROW = [
  "setup-option relative flex flex-1 cursor-pointer items-center gap-3 px-4 py-2 transition-colors hover:bg-tile-hover has-checked:bg-brand-soft",
  "has-focus-visible:outline-2 has-focus-visible:-outline-offset-2 has-focus-visible:outline-brand first:rounded-t-[9px] last:rounded-b-[9px]",
].join(" ");

interface GroupProps<T extends string> {
  name: string;
  title: string;
  all: Record<T, { icon: LucideIcon; name: string; text: string }>;
  value: T;
  onPick: (value: T) => void;
}

function Group<T extends string>({ name, title, all, value, onPick }: GroupProps<T>) {
  const [first] = useState(value); // its tick was there before
  const [moved, setMoved] = useState(false);
  return (
    <fieldset className="flex min-w-0 flex-col">
      <legend className="mb-2 text-[14px] font-semibold text-ink">{title}</legend>
      <div className="flex flex-1 flex-col divide-y divide-line rounded-[10px] border border-line">
        {(Object.keys(all) as T[]).map((id) => {
          const { icon: Icon, name: label, text } = all[id];
          return (
            <label key={id} className={ROW}>
              <input
                type="radio"
                name={name}
                className="sr-only"
                checked={value === id}
                onChange={() => {
                  setMoved(true);
                  onPick(id);
                }}
              />
              <Icon className={`size-[18px] shrink-0 transition-colors ${value === id ? "text-brand" : "text-muted"}`} strokeWidth={1.8} aria-hidden="true" />
              <span className="min-w-0 flex-1">
                <span className="block text-[14px] font-medium text-ink">{label}</span>
                <span className="block text-[13px] text-muted">{text}</span>
              </span>
              {value === id && <Tick className="size-4 text-brand" still={!moved && id === first} />}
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
        icon={WHAT[choice.what].icon}
        title="What do you want to connect?"
        note="Sample business"
        lead="Choose what is closest to yours."
        from={back ? "back" : "next"}
        explain={[
          "In your own install, you point Agent Zaaheen to your real project here.",
          "In this demo each choice brings the same sample: Desert Rose Trading, a made-up business that sells things for the home.",
          "Nothing is taken from your computer or your GitHub.",
        ]}
      >
        <div className="grid gap-5 min-[640px]:grid-cols-2">
          <Group
            name="what"
            title="What is it?"
            all={WHAT}
            value={choice.what}
            onPick={(what) => {
              onPick({ ...choice, what });
            }}
          />
          <Group
            name="how"
            title="Where is it?"
            all={HOW}
            value={choice.how}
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
  const percent = Math.round(done * 100);
  const next = documents.findIndex((_, n) => done < (n + 1) / documents.length);
  return (
    <>
      <Body
        icon={HOW[how].icon}
        title={folder ? "Uploading the sample folder" : "Reading the sample repository"}
        note={`Sample ${folder ? "folder" : "repository"}`}
        lead="A pretend one: these files are ours and are already here."
        explain={[
          "The files here are the ones the scout reads in the next step.",
          "In your own install they stay on your own server, and you choose which AI model may read them.",
          "The sample orders and price list come with them.",
        ]}
      >
        <Thing
          icon={HOW[how].icon}
          name="desert-rose-trading"
          text={`Sample ${folder ? "folder" : "repository"}`}
          state={<span className="tabular text-[14px] text-ink">{percent}%</span>}
          line={<Thin done={done} label="Pretend upload" />}
        >
          <Files label="The files that come" documents={documents} stateOf={(n) => (next === -1 || n < next ? "here" : n === next ? "reading" : "waits")} />
        </Thing>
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
