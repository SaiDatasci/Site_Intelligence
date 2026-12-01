/**
 * Site Intelligence dashboard — POST /v1/recommendations, GET /v1/recommendations/{runId}/map.
 *
 * Field mapping (names exactly as in the generated contract types):
 *   grid  ← response.sites[]: name, city, countryIso, smaa.topKAcceptability, smaa.expectedRank,
 *           indicationTrials, generalVolume, confidence, evidence[]
 *   map   ← map.features[]: geometry.coordinates [lon, lat] → Leaflet [lat, lon]
 *   areas ← response.areas[]
 *
 * Countries are chosen by NAME through CountrySelect and sent as ISO alpha-2. All scoring —
 * normalisation, the Beta-Binomial completion posterior, the 10,000 SMAA draws — happens on
 * the backend; this component renders the ranked result and never recomputes a score.
 */
import { useMemo, useState } from "react";
import type { ConditionOption, RecommendRequest } from "../../api/siteIntelligence";
import { useConditionSearch, useRecommendations } from "../../hooks/useSiteIntelligence";
import { PrevalencePanel } from "../prevalence/PrevalencePanel";
import { AreaPanel } from "./AreaPanel";
import { CountrySelect } from "./CountrySelect";
import { countryName } from "./countries";
import { ResultsGrid } from "./ResultsGrid";
import { EmptyState, GridSkeleton } from "./Skeleton";
import { SiteMap } from "./SiteMap";
import "./site-intelligence.css";

/**
 * `years: null` selects TimeWindowMode.NONE — all history up to the anchor date.
 *
 * NONE needed no backend work: `TimeWindow.weight()` already returns 1.0 for every event
 * when the mode is NONE, the enum member has existed since the first migration, and
 * `ApiTimeWindow.mode` already accepts it. Verified against the live API, which answers
 * "all history to 2026-11-10 by start_date". `lengthYears` is ignored in that mode, so it
 * is omitted from the request rather than sent as a misleading number.
 */
const WINDOWS: ReadonlyArray<{ label: string; years: number | null }> = [
  { label: "Last 3 years", years: 3 },
  { label: "Last 5 years", years: 5 },
  { label: "Last 10 years", years: 10 },
  { label: "More than 10 years", years: null },
];

/** Sentinel for the <select> value, which must be a string. */
const ALL_HISTORY = "all";

export default function SiteIntelligence() {
  const [conditionText, setConditionText] = useState("");
  const [concept, setConcept] = useState<ConditionOption | null>(null);
  // Starts empty on purpose. A pre-seeded country silently scopes the first search and
  // makes the result look like a property of the indication rather than of the filter.
  const [countries, setCountries] = useState<string[]>([]);
  const [shortlistSize, setShortlistSize] = useState(10);
  const [windowYears, setWindowYears] = useState<number | null>(5);
  const [selectedSiteId, setSelectedSiteId] = useState<string | null>(null);

  const conditions = useConditionSearch(concept ? "" : conditionText);
  const recommendations = useRecommendations();
  const { status, data, map, cache, error } = recommendations;
  const loading = status === "loading";

  const ready = useMemo(
    () => (concept != null || conditionText.trim().length >= 2) && countries.length > 0,
    [concept, conditionText, countries],
  );

  const submit = () => {
    if (!ready) return;
    const request: RecommendRequest = {
      conditionText: concept?.label ?? conditionText,
      meshUis: concept ? [concept.meshUi] : [],
      countries,
      shortlistSize,
      // NONE carries no length; sending one would imply a cut-off that is not applied.
      timeWindow: windowYears === null
        ? { mode: "NONE" }
        : { mode: "HARD", lengthYears: windowYears },
      evidenceLimit: 10,
    };
    setSelectedSiteId(null);
    void recommendations.run(request, 50);
  };

  const topK = data?.sites[0]?.smaa.topK ?? shortlistSize;

  return (
    <div className="si-app">
      <header className="si-masthead">
        <div>
          <h1>Site Intelligence</h1>
          <p className="si-muted">Investigator-site feasibility across ClinicalTrials.gov and EU CTIS</p>
        </div>
        {data && (
          <div className="si-runchips">
            <span className={`si-chip-soft ${cache === "HIT" ? "is-hit" : "is-miss"}`}>
              {cache === "HIT" ? "cached run" : "fresh run"}
            </span>
            <span className="si-chip-soft" title="Quote this when reporting a result">run {data.run.runId}</span>
          </div>
        )}
      </header>

      <form className="si-card si-controls" onSubmit={(e) => { e.preventDefault(); submit(); }}>
        <div className="si-field si-field-grow">
          <label htmlFor="si-indication">Indication</label>
          <div className="si-country">
            <input
              id="si-indication"
              className="si-input"
              value={concept ? `${concept.label} (${concept.meshUi})` : conditionText}
              onChange={(e) => { setConcept(null); setConditionText(e.target.value); }}
              placeholder="e.g. Alzheimer disease, NSCLC, type 2 diabetes"
              aria-autocomplete="list"
            />
            {!concept && conditions.options.length > 0 && (
              <ul className="si-typeahead" role="listbox">
                {conditions.options.map((o) => (
                  <li key={o.meshUi} role="option" aria-selected={false} onMouseDown={() => setConcept(o)}>
                    <span>{o.label}</span>
                    <span className="si-muted">
                      {o.meshUi}{o.supplemental ? " · rare disease" : ""} ·{" "}
                      <span title={o.matchingTrials === o.storedTrials
                        ? `${o.storedTrials} trials`
                        : `${o.matchingTrials} trials match this concept, against ${o.storedTrials} carrying `
                          + `the tag. Matching counts descendants in the MeSH tree, and counts a trial only `
                          + `where its own stated conditions match — not where the registry merely derived `
                          + `the term from protocol text.`}>
                        {o.matchingTrials} trials
                      </span>
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>

        <div className="si-field si-field-grow">
          <label htmlFor="si-countries">Countries</label>
          <CountrySelect inputId="si-countries" value={countries} onChange={setCountries} disabled={loading} />
        </div>

        <div className="si-field si-field-narrow">
          <label htmlFor="si-k">Shortlist (K)</label>
          <input
            id="si-k" className="si-input" type="number" min={1} max={100} value={shortlistSize}
            onChange={(e) => setShortlistSize(Math.max(1, Math.min(100, Number(e.target.value) || 1)))}
          />
        </div>

        <div className="si-field si-field-narrow">
          <label htmlFor="si-window">Time window</label>
          <select id="si-window" className="si-input"
                  value={windowYears === null ? ALL_HISTORY : String(windowYears)}
                  onChange={(e) => setWindowYears(
                    e.target.value === ALL_HISTORY ? null : Number(e.target.value))}>
            {WINDOWS.map((w) => (
              <option key={w.label} value={w.years === null ? ALL_HISTORY : String(w.years)}>
                {w.label}
              </option>
            ))}
          </select>
        </div>

        <button type="submit" className="si-primary" disabled={loading || !ready}>
          {loading ? <><span className="si-spinner" aria-hidden="true" />Ranking…</> : "Rank sites"}
        </button>
      </form>

      {error && (
        <div className="si-card si-error" role="alert">
          <strong>{error.message}</strong>
          {Object.entries(error.details).map(([k, v]) => <div key={k} className="si-muted">{k}: {v}</div>)}
          {error.requestId && <div className="si-muted">Request ID: {error.requestId}</div>}
        </div>
      )}

      {loading && !data && <div className="si-card"><GridSkeleton /></div>}

      {status === "idle" && !data && (
        <EmptyState
          title="Choose an indication and one or more countries"
          hint="Scoring runs entirely on the server: 10,000 SMAA weight draws over five criteria."
        />
      )}

      {data && (
        <>
          <div className="si-runbar">
            <span><strong>{data.sites.length}</strong> sites · K = {topK}</span>
            <span>{data.run.timeWindowDescription}</span>
            <span>SMAA {data.run.smaaDraws.toLocaleString()} draws · seed {data.run.smaaSeed}</span>
            {data.run.meshVersion && <span>MeSH {data.run.meshVersion}</span>}
            <span className="si-muted">engine {data.run.engineVersion}</span>
          </div>

          {data.sites.length === 0 ? (
            <EmptyState title="No site meets the criteria"
                        hint="Try more countries, a longer time window, or a broader indication." />
          ) : (
            <div className="si-results">
              <ResultsGrid sites={data.sites} topK={topK}
                           selectedSiteId={selectedSiteId} onSelect={setSelectedSiteId} />
              {/* Twin-map column: candidate sites above, disease burden directly below,
                  both fed the same indication and countries so they cannot drift. */}
              <div className="si-mapstack">
                <div className="si-card si-map-card">
                  <SiteMap map={map} selectedSiteId={selectedSiteId} onSelect={setSelectedSiteId} />
                </div>
                <PrevalencePanel meshUi={concept?.meshUi ?? null} countries={countries}
                                 countryName={countryName} />
              </div>
            </div>
          )}

          <section className="si-section">
            <h2>Areas of the shortlisted sites</h2>
            <div className="si-card"><AreaPanel areas={data.areas ?? []} /></div>
          </section>

          <p className="si-attribution">
            Data: ClinicalTrials.gov and EU CTIS. MeSH courtesy of the U.S. National Library of Medicine.
          </p>
        </>
      )}
    </div>
  );
}
