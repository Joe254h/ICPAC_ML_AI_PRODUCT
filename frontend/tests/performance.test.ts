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
