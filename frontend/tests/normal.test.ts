import { expect, test } from "vitest";
import { normalText } from "../features/operational/shared";
import type { CountryRow } from "../types/operational";

const stats = { mean_mm: 15, median_mm: 14, min_mm: 1, max_mm: 40 };
const row = (
  anomaly: CountryRow["anomaly"],
  category: CountryRow["category"],
) =>
  ({
    country: "Kenya",
    cell_count: 1,
    raw: stats,
    mbc: stats,
    anomaly,
    category,
  }) as CountryRow;

test("says how a country compares with normal", () => {
  expect(
    normalText(
      row(
        { status: "available", normal_mm: 10, percent_of_normal: 150 },
        { status: "available", dominant: "above normal" },
      ),
    ),
  ).toBe("Above normal, 150% of normal");
  expect(
    normalText(
      row(
        { status: "available", normal_mm: 0.4, percent_of_normal: null },
        { status: "available", dominant: "dry season" },
      ),
    ),
  ).toBe("Dry season, normal 0.4 mm");
  expect(
    normalText(row({ status: "unavailable" }, { status: "unavailable" })),
  ).toBe("—");
});
