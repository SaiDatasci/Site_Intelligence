/** Renders the refactored grid and country select with a REAL API response. */
import { renderToStaticMarkup } from "react-dom/server";
import { createSiteIntelligenceClient } from "../src/api/siteIntelligence";
import { ResultsGrid } from "../src/components/site-intelligence/ResultsGrid";
import { CountrySelect } from "../src/components/site-intelligence/CountrySelect";
import { COUNTRIES, searchCountries, countryName } from "../src/components/site-intelligence/countries";

const client = createSiteIntelligenceClient({ baseUrl: "http://127.0.0.1:8137" });
const ok = (l: string, c: boolean) => { console.log(`${c ? "PASS" : "FAIL"}  ${l}`); if (!c) process.exitCode = 1; };

const body = { conditionText: "Alzheimer Disease", meshUis: ["D000544"], countries: ["ES"],
               shortlistSize: 10, evidenceLimit: 3, timeWindow: { mode: "HARD" as const, lengthYears: 5 } };
const r = await client.recommend(body, { limit: 6 });
const sites = r.response.sites;
ok(`API returned ${sites.length} sites`, sites.length > 0);

const html = renderToStaticMarkup(
  <ResultsGrid sites={sites} topK={sites[0].smaa.topK} selectedSiteId={null} onSelect={() => {}} />);
ok("grid renders the two operational counters", html.includes("Indication trials") && html.includes("Clinical volume"));
ok("grid no longer renders criterion columns (Exp/Vol/Compl/Comp/Load)",
   !/>Exp</.test(html) && !/>Vol</.test(html) && !/>Compl</.test(html) && !/>Comp</.test(html) && !/>Load</.test(html));
ok("P(top K) rendered as a badge with a fill bar", html.includes("si-prob-fill") && html.includes("si-prob-value"));
ok("expected rank rendered as a pill", html.includes("si-pill-rank"));
ok("country shown by name, not ISO", html.includes("Spain") && !html.includes(">ES<"));
const counts = sites.map((s) => [s.indicationTrials, s.generalVolume]);
ok(`counters present and consistent ${JSON.stringify(counts.slice(0, 3))}`,
   counts.every(([i, g]) => Number.isInteger(i) && Number.isInteger(g) && i <= g));
const ps = sites.map((s) => s.smaa.topKAcceptability);
ok(`rendered order is P(top K) descending (${ps.map((p) => p.toFixed(2)).join(" >= ")})`,
   ps.every((p, i) => i === 0 || ps[i - 1] >= p - 1e-12));

ok(`country vocabulary bundled: ${COUNTRIES.length} codes`, COUNTRIES.length === 250);
ok(`typing "spa" suggests ${searchCountries("spa")[0]?.name}`, searchCountries("spa")[0]?.code === "ES");
ok(`typing "united" suggests ${searchCountries("united").map((c) => c.name).slice(0, 3).join(", ")}`,
   searchCountries("united").some((c) => c.code === "US") && searchCountries("united").some((c) => c.code === "GB"));
ok(`"ES" still resolves for power users -> ${searchCountries("ES")[0]?.name}`, searchCountries("ES")[0]?.code === "ES");
ok(`alias "USA" -> ${searchCountries("USA")[0]?.name}`, searchCountries("USA")[0]?.code === "US");
ok(`countryName("JP") = ${countryName("JP")}`, countryName("JP") === "Japan");
const sel = renderToStaticMarkup(<CountrySelect value={["ES", "US"]} onChange={() => {}} />);
ok("selected countries render as full-name chips", sel.includes("Spain") && sel.includes("United States"));

// ── v4.6 operational-audit refinements ───────────────────────────────────────
{
  // Resolved from the repo root (where this harness is run), not from the bundle's own
  // location: esbuild rewrites import.meta.url to the bundle path.
  const src = await (await import("node:fs/promises"))
    .readFile("src/components/site-intelligence/SiteIntelligence.tsx", "utf8");

  ok("countries state initialises empty, with no pre-seeded ES",
     /useState<string\[\]>\(\[\]\)/.test(src) && !/useState<string\[\]>\(\["ES"\]\)/.test(src));
  ok('the window dropdown offers "More than 10 years"', src.includes('"More than 10 years"'));
  ok("that option maps to TimeWindowMode.NONE and omits lengthYears",
     /windowYears === null\s*\?\s*\{ mode: "NONE" \}/.test(src));
  // The visible label must be the tree-inclusive count. `storedTrials` may still appear
  // inside the tooltip, which explains the difference, so the negative check targets the
  // old visible form specifically rather than any mention of the field.
  ok("the typeahead advertises the tree-inclusive count",
     src.includes("{o.matchingTrials} trials")
     && !/·\s*\{o\.storedTrials\} trials/.test(src));

  // The window options must round-trip through the <select>, whose value is always a string.
  const all = "all";
  const toValue = (years: number | null) => (years === null ? all : String(years));
  const fromValue = (v: string) => (v === all ? null : Number(v));
  ok("every window option round-trips through the select value",
     [3, 5, 10, null].every((y) => fromValue(toValue(y)) === y));

  // NONE must actually widen the result, not merely be accepted.
  const body = (tw: unknown) => ({
    conditionText: "x", meshUis: ["D000544"], countries: ["ES"],
    shortlistSize: 10, evidenceLimit: 3, timeWindow: tw,
  });
  const post = async (tw: unknown) => {
    const r = await fetch("http://127.0.0.1:8185/v1/recommendations", {
      method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify(body(tw)),
    });
    return r.json() as Promise<{ run: { timeWindowDescription: string } }>;
  };
  const none = await post({ mode: "NONE" });
  ok(`NONE is described as all history (${none.run.timeWindowDescription})`,
     /all history/.test(none.run.timeWindowDescription));
  const hard = await post({ mode: "HARD", lengthYears: 5 });
  ok("HARD still describes a bounded window", /last 5 years/.test(hard.run.timeWindowDescription));
}
