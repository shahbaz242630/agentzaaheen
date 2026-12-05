// The tenant's own settings on the Customize page (white label A3): the time zone of the clock and the
// morning briefing, when the summaries are gathered and the briefing is sent, the weekly meeting's day, what
// the page calls the owner, and the product's name in the frame. Changing them is confirmed with Windows
// Hello; the server checks every value again.
import { ScanFace, Settings2, ShieldCheck } from "lucide-react";
import { useId, useState } from "react";

import { ApiError, type SettingsValues, type TenantSettings, Weekday } from "../api";
import { ago } from "../format";
import { dayName, usableZone } from "../settings";
import { BUTTON_PRIMARY, FIELD, FIELD_MONO, LABEL } from "./ui/controlStyles";
import { KeySaved, KeyTitle } from "./ui/KeySaved";
import { Panel } from "./ui/Panel";

interface Props {
  settings: TenantSettings;
  canSign: boolean;
  busy: boolean;
  onSave: (values: SettingsValues) => void;
}

const MAX_OWNER = 60;
const MAX_PRODUCT = 40;
const HHMM = /^([01][0-9]|2[0-3]):[0-5][0-9]$/;

// What each refusal means, in plain words.
const PROBLEM: Record<string, string> = {
  "settings.bad_zone": "That time zone isn't one this computer knows. Pick one from the list, like Asia/Dubai.",
  "settings.bad_time": "Times are 24-hour, like 07:00.",
  "settings.bad_order": "The summaries must be gathered before the briefing is sent.",
  "settings.bad_day": "Pick a day of the week for the meeting.",
  "settings.bad_name": "Names can't be empty, too long, or hold hidden characters.",
  "settings.passkey_failed": "Windows Hello did not confirm it, so nothing changed. Please try again.",
  "settings.read_only": "Settings need the laptop database. Start the dashboard with --switches.",
  "settings.store_unavailable": "The laptop database did not answer. Is it running?",
};

// A refusal of the settings in words; ``null`` when it was not about them.
export function settingsProblem(failure: unknown): string | null {
  if (!(failure instanceof ApiError) || failure.code === null) return null;
  return PROBLEM[failure.code] ?? null;
}

// Every zone the browser knows, for the list under the field (empty in an old browser: typing still works).
function zones(): readonly string[] {
  return typeof Intl.supportedValuesOf === "function" ? Intl.supportedValuesOf("timeZone") : [];
}

function valuesOf(settings: TenantSettings): SettingsValues {
  return {
    time_zone: settings.time_zone,
    briefing_gather_time: settings.briefing_gather_time,
    briefing_send_time: settings.briefing_send_time,
    weekly_meeting_day: settings.weekly_meeting_day,
    owner_display_name: settings.owner_display_name,
    product_name: settings.product_name,
  };
}

// Why the form can't be sent yet, in words; ``null`` when it can.
function formProblem(values: SettingsValues): string | null {
  if (values.time_zone.trim() === "" || usableZone(values.time_zone.trim()) !== values.time_zone.trim()) {
    return "Pick a time zone from the list, like Asia/Dubai.";
  }
  if (!HHMM.test(values.briefing_gather_time) || !HHMM.test(values.briefing_send_time)) {
    return "Times are 24-hour, like 07:00.";
  }
  if (values.briefing_gather_time >= values.briefing_send_time) {
    return "The summaries must be gathered before the briefing is sent.";
  }
  const owner = values.owner_display_name.trim();
  const product = values.product_name.trim();
  if (owner === "" || owner.length > MAX_OWNER) return `Your name is 1 to ${String(MAX_OWNER)} characters.`;
  if (product === "" || product.length > MAX_PRODUCT) {
    return `The product's name is 1 to ${String(MAX_PRODUCT)} characters.`;
  }
  return null;
}

export function SettingsPanel({ settings, canSign, busy, onSave }: Props) {
  const saved = valuesOf(settings);
  const [values, setValues] = useState<SettingsValues>(saved);
  const listId = useId();
  const problem = formProblem(values);
  const changed = (Object.keys(saved) as (keyof SettingsValues)[]).some((k) => saved[k] !== values[k]);
  const set = <K extends keyof SettingsValues>(key: K) => (value: SettingsValues[K]) => {
    setValues((now) => ({ ...now, [key]: value }));
  };
  const editable = settings.switches && canSign;

  return (
    <Panel
      title={<KeyTitle icon={Settings2}>Settings</KeyTitle>}
      actions={
        <span className="ml-auto">
          <KeySaved saved={settings.changed_at !== null} yes="Saved" no="Defaults" />
        </span>
      }
      bodyClassName="flex flex-col gap-4 p-4"
    >
      {settings.changed_at !== null ? (
        <p className="inline-flex items-start gap-1.5 text-[13px] text-body">
          <ShieldCheck className="mt-0.5 size-4 shrink-0 text-ok" aria-hidden="true" />
          Saved {ago(settings.changed_at)}, confirmed with Windows Hello.
        </p>
      ) : (
        <p className="text-[13px] text-body">
          These are the defaults. The clock, the greeting and the morning briefing follow the time zone here.
        </p>
      )}
      {!settings.switches ? (
        <p className="text-[13px] text-muted">Read-only here: start the dashboard with --switches to change them.</p>
      ) : (
        !canSign && (
          <p className="text-[13px] text-muted">Set up your passkey first: settings are changed with Windows Hello.</p>
        )
      )}
      <form
        className="grid gap-3 min-[560px]:grid-cols-2"
        onSubmit={(event) => {
          event.preventDefault();
          if (!editable || problem !== null || !changed) return;
          onSave({
            ...values,
            time_zone: values.time_zone.trim(),
            owner_display_name: values.owner_display_name.trim(),
            product_name: values.product_name.trim(),
          });
        }}
      >
        <fieldset disabled={!editable || busy} className="contents">
          <label className="min-[560px]:col-span-2">
            <span className={LABEL}>Time zone</span>
            <input
              list={listId}
              value={values.time_zone}
              onChange={(event) => {
                set("time_zone")(event.target.value);
              }}
              autoComplete="off"
              spellCheck={false}
              className={FIELD_MONO}
            />
            <datalist id={listId}>
              {zones().map((zone) => (
                <option key={zone} value={zone} />
              ))}
            </datalist>
          </label>
          <label>
            <span className={LABEL}>Summaries gathered at</span>
            <input
              type="time"
              value={values.briefing_gather_time}
              onChange={(event) => {
                set("briefing_gather_time")(event.target.value);
              }}
              className={FIELD_MONO}
            />
          </label>
          <label>
            <span className={LABEL}>Briefing sent at</span>
            <input
              type="time"
              value={values.briefing_send_time}
              onChange={(event) => {
                set("briefing_send_time")(event.target.value);
              }}
              className={FIELD_MONO}
            />
          </label>
          <label>
            <span className={LABEL}>Weekly meeting</span>
            <select
              value={values.weekly_meeting_day}
              onChange={(event) => {
                set("weekly_meeting_day")(Weekday.parse(event.target.value));
              }}
              className={FIELD}
            >
              {Weekday.options.map((day) => (
                <option key={day} value={day}>
                  {dayName(day)}
                </option>
              ))}
            </select>
          </label>
          <label>
            <span className={LABEL}>Your name on the page</span>
            <input
              value={values.owner_display_name}
              maxLength={MAX_OWNER}
              onChange={(event) => {
                set("owner_display_name")(event.target.value);
              }}
              className={FIELD}
            />
          </label>
          <label className="min-[560px]:col-span-2">
            <span className={LABEL}>Product name</span>
            <input
              value={values.product_name}
              maxLength={MAX_PRODUCT}
              onChange={(event) => {
                set("product_name")(event.target.value);
              }}
              className={FIELD}
            />
          </label>
          <div className="flex flex-wrap items-center gap-3 min-[560px]:col-span-2">
            <button type="submit" disabled={busy || problem !== null || !changed} className={BUTTON_PRIMARY}>
              <ScanFace className="size-4" aria-hidden="true" />
              Save settings
            </button>
            {changed && problem !== null && <span className="text-[13px] text-muted">{problem}</span>}
          </div>
        </fieldset>
      </form>
    </Panel>
  );
}
