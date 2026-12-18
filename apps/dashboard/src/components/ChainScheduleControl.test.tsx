import { describe, expect, it } from "vitest";

import { dayWords, scheduleWords } from "./ChainScheduleControl";

describe("a chain's schedule in words", () => {
  it("joins three or more days in a row into a range", () => {
    expect(dayWords(["monday", "tuesday", "wednesday", "thursday", "friday"])).toBe("Mon-Fri");
    expect(dayWords(["friday", "monday", "wednesday"])).toBe("Mon, Wed, Fri");
    expect(dayWords(["saturday", "sunday"])).toBe("Sat, Sun");
    expect(dayWords(["monday", "tuesday", "wednesday", "saturday"])).toBe("Mon-Wed, Sat");
    expect(dayWords([])).toBe("");
  });

  it("says the time, the days and the zone, or that there is none", () => {
    const every = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"] as const;
    expect(scheduleWords({ time: "06:00", days: [...every] }, "Asia/Dubai")).toBe("Runs at 06:00 every day (Asia/Dubai)");
    expect(scheduleWords({ time: "18:15", days: ["sunday"] }, null)).toBe("Runs at 18:15 on Sun");
    expect(scheduleWords(null, "Europe/London")).toBe("No schedule");
  });
});
