/** Rain over the eleven ICPAC member states as volumes, so country and region figures tally. */

/** Each member state's land area on the 0.05° ICPAC-11 grid (km², cells weighted by the
 * cosine of their latitude, as the forecast's area means are). */
export const COUNTRY_AREA_KM2: Record<string, number> = {
  Sudan: 1880707,
  Ethiopia: 1134181,
  Tanzania: 947974,
  Somalia: 644028,
  "South Sudan": 621970,
  Kenya: 595850,
  Uganda: 242630,
  Eritrea: 123233,
  Burundi: 27369,
  Rwanda: 25295,
  Djibouti: 21868,
};

/** The week's rain over each country as a volume (km³ = billion m³: mm × km² / 10⁶) and
 * the region's total and area-weighted average, which therefore tally exactly. */
export function regionTotals(rows: { country: string; mean_mm?: number }[]): {
  rows: {
    country: string;
    mean_mm: number;
    area_km2: number;
    volume_km3: number;
    share_pct: number;
  }[];
  area_km2: number;
  volume_km3: number;
  mean_mm: number;
  /** The 11 country averages added up (mm), and that sum over the number of countries. */
  sum_mm: number;
  country_mean_mm: number;
} {
  const held = rows
    .filter((r) => r.mean_mm != null && COUNTRY_AREA_KM2[r.country])
    .map((r) => ({
      country: r.country,
      mean_mm: r.mean_mm as number,
      area_km2: COUNTRY_AREA_KM2[r.country],
      volume_km3: ((r.mean_mm as number) * COUNTRY_AREA_KM2[r.country]) / 1e6,
    }));
  const area = held.reduce((a, r) => a + r.area_km2, 0);
  const volume = held.reduce((a, r) => a + r.volume_km3, 0);
  return {
    rows: held.map((r) => ({
      ...r,
      share_pct: volume ? (100 * r.volume_km3) / volume : 0,
    })),
    area_km2: area,
    volume_km3: volume,
    mean_mm: area ? (volume * 1e6) / area : 0,
    sum_mm: held.reduce((a, r) => a + r.mean_mm, 0),
    country_mean_mm: held.length
      ? held.reduce((a, r) => a + r.mean_mm, 0) / held.length
      : 0,
  };
}
