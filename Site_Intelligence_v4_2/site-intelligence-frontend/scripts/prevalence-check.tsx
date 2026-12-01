/** Renders the Epidemiology module against the live staged layer. */
import { renderToStaticMarkup } from "react-dom/server";
import { PrevalenceStats } from "../src/components/prevalence/PrevalenceStats";
import { colourFor, markersFor, quantileBreaks } from "../src/components/prevalence/scale";
import { COUNTRY_CENTROIDS, centroidOf } from "../src/components/prevalence/centroids";
import { COUNTRIES } from "../src/components/site-intelligence/countries";
import type { PrevalenceResponse } from "../src/components/prevalence/types";
import { countryName } from "../src/components/site-intelligence/countries";

const ok = (l: string, c: boolean) => { console.log(`${c ? "PASS" : "FAIL"}  ${l}`); if (!c) process.exitCode = 1; };
const get = async (p: string) => (await fetch(`http://127.0.0.1:8141${p}`)).json() as Promise<PrevalenceResponse>;

const d = await get("/v1/epidemiology/D000544?countries=ES&countries=US&countries=DE");
ok(`endpoint returned ${d.blocks.length} source blocks`, d.blocks.length === 2);
ok("blocks are grouped by sourceId", new Set(d.blocks.map((b) => b.source.sourceId)).size === d.blocks.length);
ok("each block carries its licence", d.blocks.every((b) => b.source.licence.length > 0));
ok("bounds survive to the client", d.blocks.every((b) => b.countries.every((c) => c.lowerBound != null)));
ok(`BROADER mapping is flagged (${d.blocks.filter((b) => b.matchTier !== "EXACT").length} block)`,
   d.blocks.some((b) => b.matchTier === "BROADER"));
ok("a missing country produces a note, not a zero row",
   d.notes.some((n) => n.includes("DE")) && !d.blocks.some((b) => b.countries.some((c) => c.countryIso === "DE")));

const unmapped = await get("/v1/epidemiology/D060825");
ok("unmapped descriptor → 0 blocks + an explicit note",
   unmapped.blocks.length === 0 && unmapped.notes[0].includes("not zero"));

const who = d.blocks.find((b) => b.source.sourceId === "WHO_GHE_2021")!;
const html = renderToStaticMarkup(<PrevalenceStats block={who} countryName={countryName} />);
ok("stats table renders full country names", html.includes("Spain") && html.includes("United States"));
const firstRow = who.countries[0];
ok("uncertainty interval is rendered",
   html.includes(firstRow.lowerBound!.toFixed(2)) && html.includes(firstRow.upperBound!.toFixed(2)));
ok("the source's own licence string is in the footnote", html.includes(who.source.licence));
ok("match tier shown", html.includes("EXACT"));

const pcts = who.countries.map((c) => c.prevalencePct!);
const breaks = quantileBreaks(pcts);
ok(`quantile breaks computed from observed values (${breaks.map((b) => b.toFixed(2)).join(", ")})`, breaks.length === 4);
ok("null prevalence shades as no-data, not as low",
   colourFor(null, breaks) !== colourFor(Math.min(...pcts), breaks));

// ── circle-marker fallback (no boundary GeoJSON is bundled) ────────────────────
const codes = COUNTRIES.map((c) => c.code);
const uncovered = codes.filter((c) => !centroidOf(c));
ok(`every selectable country has a centroid (${codes.length} countries, ${uncovered.length} gaps)`,
   uncovered.length === 0);
ok("centroids are plausible lat/lon",
   Object.values(COUNTRY_CENTROIDS).every(([lat, lon]) =>
     lat >= -90 && lat <= 90 && lon >= -180 && lon <= 180));
ok("Spain's centroid is on the Iberian peninsula",
   Math.abs(centroidOf("ES")![0] - 40.4) < 1.5 && Math.abs(centroidOf("ES")![1] + 3.7) < 1.5);
ok("every block country can be placed on the fallback map",
   d.blocks.every((b) => b.countries.every((c) => centroidOf(c.countryIso) !== null)));

// ── the fallback must actually emit markers (v4.5 regression) ────────────────
// PrevalencePanel used to declare `centroids = {}` and pass it down explicitly. A default
// parameter only fires on `undefined`, so the empty object beat PrevalenceMap's bundled
// default, every lookup missed and the map drew tiles with no data on them.
{
  const rows = who.countries;
  const bks = quantileBreaks(rows.map((c) => c.prevalencePct!));
  const drawn = markersFor(rows, COUNTRY_CENTROIDS, bks);
  ok(`every country with a value gets a marker (${drawn.length} of ${rows.length})`,
     drawn.length === rows.length);
  ok("markers carry a positive radius", drawn.every((m) => m.radius > 0));
  ok("the largest value gets the largest marker",
     drawn.reduce((a, b) => (a.radius >= b.radius ? a : b)).iso ===
     rows.reduce((a, b) => ((a.prevalencePct ?? 0) >= (b.prevalencePct ?? 0) ? a : b)).countryIso);
  ok("an empty centroid table yields no markers — the bug this pins",
     markersFor(rows, {}, bks).length === 0);
}
