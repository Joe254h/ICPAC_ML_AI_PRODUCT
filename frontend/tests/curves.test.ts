import { expect, test } from "vitest";
import { curvesSentence } from "../features/operational/skill";
import type { ProbabilisticSummary } from "../types/operational";

const base: ProbabilisticSummary = {
  weeks: 11,
  layer: "hybrid",
  threshold_mm: 25,
  thresholds_mm: [10, 25, 50],
  source: "best",
  observed_by: { CHIRPS: 11 },
  auc: 0.89,
  brier_skill: 0.27,
  reliability: [
    { probability: 0.6, observed: 0.3, count: 100 },
    { probability: 1, observed: 0.7, count: 100 },
  ],
};

test("states the scores and calls an over-confident forecast so", () => {
  const text = curvesSentence(base) ?? "";
  expect(text).toContain("Over 11 weeks");
  expect(text).toContain("ROC area 0.89");
  expect(text).toContain("better than climatology (Brier skill 0.27)");
  expect(text).toContain("over-confident: where it gave 80% on average");
  expect(text).toContain("came in 50% of cells");
});

test("says nothing without a verified week", () => {
  expect(curvesSentence({ ...base, weeks: 0 })).toBeNull();
});
