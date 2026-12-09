import { expect, test } from "vitest";
import { monitoredWeeks, verdict } from "../features/operational/skill";
import type { Metrics, VerifiedWeek } from "../types/operational";

const m = (forecast: number, observed: number, rmse = 5): Metrics => ({
  mae: 3,
  rmse,
  bias: forecast - observed,
  correlation: 0.6,
  sample_count: 100,
  forecast_mean: forecast,
  observed_mean: observed,
});

const week = (
  start: string,
  forecast: number,
  chirps: number,
): VerifiedWeek => ({
  forecast_id: `w-${start}`,
  initialization: start,
  valid_start: start,
  valid_end: start,
  primary_layer: "hybrid",
  chirps: { hybrid: m(forecast, chirps), raw: m(forecast + 3, chirps, 8) },
  references: [
    {
      source: "imerg",
      name: "GPM IMERG",
      status: "available",
      domain: { hybrid: m(forecast, chirps + 2) },
    },
  ],
});

test("weeks run oldest first with every estimate and a verdict", () => {
  const weeks = monitoredWeeks([
    week("2026-07-12", 10, 4),
    week("2026-06-14", 5, 5),
  ]);
  expect(weeks.map((w) => w.valid_start)).toEqual(["2026-06-14", "2026-07-12"]);
  expect(weeks[1].observed).toEqual({ chirps: 4, imerg: 6 });
  expect(weeks[1].scores.chirps?.raw?.rmse).toBe(8);
  expect(verdict(weeks[0])).toEqual({ word: "About right", against: "CHIRPS" });
  expect(verdict(weeks[1]).word).toBe("Too wet");
});

test("periods offer each East African season and month held", async () => {
  const { periodOptions, inPeriod } = await import(
    "../features/operational/skill"
  );
  const opts = periodOptions(["2026-06-14", "2026-09-27", "2026-12-06"]);
  const values = opts.map((o) => o.value);
  expect(values[0]).toBe("all");
  expect(values).toContain("s:JJAS:2026");
  expect(values).toContain("s:OND:2026");
  expect(values).toContain("s:DJF:2027");
  expect(values).toContain("m:2026-12");
  expect(inPeriod("2026-12-06", "s:DJF:2027")).toBe(true);
  expect(inPeriod("2026-12-06", "s:OND:2026")).toBe(true);
  expect(inPeriod("2026-06-14", "s:OND:2026")).toBe(false);
  expect(inPeriod("2026-06-14", "m:2026-06")).toBe(true);
});

test("country volumes add up to the region's total and average", async () => {
  const { regionTotals } = await import("../lib/region");
  const t = regionTotals([
    { country: "Kenya", mean_mm: 20 },
    { country: "Sudan", mean_mm: 2 },
  ]);
  const volume = t.rows.reduce((a, r) => a + r.volume_km3, 0);
  expect(volume).toBeCloseTo(t.volume_km3, 9);
  expect(t.mean_mm).toBeCloseTo(
    (20 * 595850 + 2 * 1880707) / (595850 + 1880707),
    9,
  );
  expect(t.rows[0].share_pct + t.rows[1].share_pct).toBeCloseTo(100, 9);
});
