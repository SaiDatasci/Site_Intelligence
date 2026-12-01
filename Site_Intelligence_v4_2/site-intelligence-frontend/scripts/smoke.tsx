/** End-to-end: TypeScript client → live API → React components rendered with the real response. */
import { renderToStaticMarkup } from "react-dom/server";
import { createSiteIntelligenceClient, SiteIntelligenceError } from "../src/api/siteIntelligence";
import { ResultsGrid } from "../src/components/site-intelligence/ResultsGrid";
import { AreaPanel } from "../src/components/site-intelligence/AreaPanel";
import { EvidenceList } from "../src/components/site-intelligence/EvidenceList";

const client = createSiteIntelligenceClient({ baseUrl: "http://127.0.0.1:8124", headers: { "X-API-Key": "reader-key" } });
const ok = (label: string, cond: boolean) => { console.log(`${cond ? "PASS" : "FAIL"}  ${label}`); if (!cond) process.exitCode = 1; };

const meta = await client.meta();
ok(`meta: ${meta.counts.canonicalTrials} canonical trials, MeSH ${meta.meshVersion}`, meta.counts.canonicalTrials === 6);

const cond = await client.searchConditions("ovarian cancer");
ok(`condition search → ${cond.options[0].label} (${cond.options[0].meshUi})`, cond.options[0].meshUi === "D010051");

const body = { conditionText: "cancer", countries: ["ES"], shortlistSize: 3, evidenceLimit: 5,
               timeWindow: { mode: "HARD" as const, lengthYears: 5, anchorDate: "2026-10-26" } };
const first = await client.recommend(body, { limit: 10 });
const second = await client.recommend(body, { limit: 10 });
ok(`recommend: cache ${first.cache} → ${second.cache}, same run ${first.runId === second.runId}`,
   first.cache === "MISS" && second.cache === "HIT" && first.runId === second.runId);
const top = first.response.sites[0];
ok(`top site ${top.name}: P(top ${top.smaa.topK}) = ${(top.smaa.topKAcceptability * 100).toFixed(1)}%, E[rank] ${top.smaa.expectedRank.toFixed(1)}`,
   top.smaa.topKAcceptability > 0 && top.smaa.expectedRank >= 1);

const map = await client.runMap(first.runId);
const [lon, lat] = map.features[0].geometry.coordinates;
ok(`map: ${map.features.length} features; first at lat ${lat.toFixed(2)}, lon ${lon.toFixed(2)} (Spain → Leaflet [lat, lon])`,
   lat > 35 && lat < 45 && lon > -10 && lon < 5);

const site = await client.site(top.siteId);
ok(`site profile: ${site.name}, ${site.trialsTotal} trials, registries ${site.registries.join("+")}`, site.siteId === top.siteId);

const trial = await client.trial("2023-510525-15-00");
ok(`trial by EU CT number → ${trial.trial.trialUid}, linked ${trial.trial.linkedRegistrations.map((r) => r.registryId).join(", ")}`,
   trial.trial.linkedRegistrations.some((r) => r.registryId === "NCT06388941"));

try {
  await client.recommend({ conditionText: "x", shortlistSize: 0 });
  ok("validation error raised", false);
} catch (e) {
  ok(`errors arrive as SiteIntelligenceError: ${(e as SiteIntelligenceError).code} (${(e as SiteIntelligenceError).status})`,
     e instanceof SiteIntelligenceError && e.code === "validation_error" && e.status === 422);
}

const grid = renderToStaticMarkup(<ResultsGrid sites={first.response.sites} topK={top.smaa.topK} selectedSiteId={null} onSelect={() => {}} />);
ok(`grid renders ${first.response.sites.length} rows with names and P(top K)`,
   grid.includes(top.name) && grid.includes(`P(top ${top.smaa.topK})`) && (grid.match(/<tr/g) ?? []).length === first.response.sites.length + 1);

const withEvidence = first.response.sites.find((s) => s.evidence.length > 0)!;
const evidence = renderToStaticMarkup(<EvidenceList trials={withEvidence.evidence} total={withEvidence.evidenceTotal} />);
ok(`evidence links: ${(evidence.match(/href="https:\/\/[^"]+"/g) ?? []).length} registry hyperlinks (incl. linked registrations)`,
   evidence.includes("https://clinicaltrials.gov/study/") || evidence.includes("https://euclinicaltrials.eu/"));

const areas = renderToStaticMarkup(<AreaPanel areas={first.response.areas} />);
ok(`area panel renders ${first.response.areas.length} cities`, first.response.areas.every((a) => areas.includes(a.countryIso)));
