// The tenant's own settings on the page (white label A3): the clock's and the greeting's time zone, the
// briefing's times, what the page calls the owner, and the product's name in the frame. Read once when the
// dashboard opens; until then, or if they cannot be read, today's defaults are used, so nothing changes.
import { createContext, useContext } from "react";

import type { SettingsValues } from "./api";

export const DEFAULT_SETTINGS: SettingsValues = {
  time_zone: "Asia/Dubai",
  briefing_gather_time: "05:00",
  briefing_send_time: "07:00",
  weekly_meeting_day: "monday",
  owner_display_name: "Chairman",
  product_name: "Agent Zaaheen",
};

// A zone this browser knows, or the default: a zone the browser can't use must never break the page.
export function usableZone(zone: string): string {
  try {
    new Intl.DateTimeFormat("en-GB", { timeZone: zone });
    return zone;
  } catch {
    return DEFAULT_SETTINGS.time_zone;
  }
}

// The place a zone is named after, in words: "Asia/Dubai" is "Dubai", "America/New_York" is "New York".
export function zoneLabel(zone: string): string {
  const place = zone.split("/").at(-1) ?? zone;
  return place.replaceAll("_", " ");
}

// "monday" as "Monday".
export function dayName(day: string): string {
  return day.charAt(0).toUpperCase() + day.slice(1);
}

export const SettingsContext = createContext<SettingsValues>(DEFAULT_SETTINGS);

// The settings in use now (the defaults outside a dashboard, as in a component's own tests).
export function useSettings(): SettingsValues {
  return useContext(SettingsContext);
}
