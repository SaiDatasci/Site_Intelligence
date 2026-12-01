/**
 * Choropleth colour scale. Deliberately free of any Leaflet import so it can be unit
 * tested in Node — importing the map component pulls in leaflet, which touches `window`
 * at module load and cannot run outside a browser.
 */

/** Sequential single-hue lightness ramp: colour-blind safe, unlike a red→green scale. */
export const RAMP = ["#eff6ff", "#bfdbfe", "#7dd3fc", "#38bdf8", "#0369a1"] as const;

/** Distinct from every RAMP step on purpose — absent data must not read as "low". */
export const NO_DATA = "#e5e7eb";

export function colourFor(pct: number | null, breaks: number[]): string {
  if (pct == null) return NO_DATA;
  let i = 0;
  while (i < breaks.length && pct >= breaks[i]) i += 1;
  return RAMP[Math.min(i, RAMP.length - 1)];
}

/**
 * Quantile breaks over the observed values. A fixed 0–100 ramp would render every disease
 * except the very commonest as one flat colour, because most prevalences are under 2%.
 */
export function quantileBreaks(values: number[], steps = RAMP.length - 1): number[] {
  const sorted = values.filter((v) => Number.isFinite(v)).sort((a, b) => a - b);
  if (sorted.length === 0) return [];
  return Array.from({ length: steps }, (_, i) =>
    sorted[Math.min(sorted.length - 1, Math.floor(((i + 1) / (steps + 1)) * sorted.length))]);
}

/** Marker geometry for the no-polygon fallback. Pure, so it can be tested in Node. */
export interface Marker {
  iso: string;
  at: readonly [number, number];
  radius: number;
  fillOpacity: number;
  colour: string;
}

export const MIN_RADIUS = 7;
export const MAX_RADIUS = 26;

/**
 * One marker per country that has both a value and a known centroid.
 *
 * Size and opacity scale against the LARGEST value in this set, not a fixed constant:
 * prevalence spans four orders of magnitude across indications, so a constant scale
 * makes a rare disease invisible. Radius goes as sqrt(share) so marker AREA — what the
 * eye compares — is proportional to the value.
 *
 * Returning [] here is what an empty map looks like. It happens when `centroids` is
 * empty, which is why the caller must never pass `{}` as a default.
 */
export function markersFor(
  rows: ReadonlyArray<{ countryIso: string; prevalencePct: number | null }>,
  centroids: Readonly<Record<string, readonly [number, number]>>,
  breaks: number[],
): Marker[] {
  const peak = Math.max(0, ...rows.map((r) => r.prevalencePct ?? 0));
  const out: Marker[] = [];
  for (const row of rows) {
    const at = centroids[row.countryIso.toUpperCase()];
    if (!at) continue;
    const share = peak > 0 && row.prevalencePct != null
      ? Math.min(Math.max(row.prevalencePct / peak, 0), 1) : 0;
    out.push({
      iso: row.countryIso.toUpperCase(),
      at,
      radius: MIN_RADIUS + (MAX_RADIUS - MIN_RADIUS) * Math.sqrt(share),
      fillOpacity: 0.35 + 0.45 * share,
      colour: colourFor(row.prevalencePct, breaks),
    });
  }
  return out;
}
