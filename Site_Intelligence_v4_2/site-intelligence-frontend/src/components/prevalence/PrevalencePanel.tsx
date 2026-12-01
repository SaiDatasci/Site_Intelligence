/**
 * Epidemiology & Prevalence module — the twin map beneath the site map.
 *
 * Synchronisation is by PROPS, not by a second state manager: `meshUi` and `countries`
 * come straight from the master configuration bar that already drives the site map, so
 * the two maps cannot drift. Adding a store here would create exactly the dual-source-of-
 * truth problem the backend already suffers from in its duplicated `files/` tree.
 *
 * The panel renders one source at a time (WHO / IHME / Eurostat) because the sources use
 * different metrics and different cause mappings — overlaying them on one colour ramp
 * would compare a rate per 100,000 with a percentage.
 */
import { useEffect, useMemo, useState } from "react";
import type { LatLon } from "./centroids";
import { PrevalenceMap } from "./PrevalenceMap";
import { PrevalenceStats } from "./PrevalenceStats";
import { usePrevalence } from "./usePrevalence";
import "./prevalence.css";

interface Props {
  /** MeSH descriptor from the master bar; null until the user picks an indication. */
  meshUi: string | null;
  /** ISO alpha-2 codes from the same bar — identical array the site map is given. */
  countries: string[];
  countryName: (iso: string) => string;
  /**
   * Override the bundled country centroids. Leave it unset: the default must stay
   * `undefined` so `PrevalenceMap`'s own default applies. An `= {}` default here
   * silently shadowed it — a default parameter only fires on `undefined`, so passing an
   * explicit empty object won, every centroid lookup missed, every marker returned null,
   * and the map rendered as bare tiles with a legend and no data on it.
   */
  centroids?: Readonly<Record<string, LatLon>>;
}

export function PrevalencePanel({ meshUi, countries, countryName, centroids }: Props) {
  const { status, data, error } = usePrevalence(meshUi, countries);
  const [sourceId, setSourceId] = useState<string | null>(null);

  const blocks = useMemo(() => data?.blocks ?? [], [data]);

  // Keep the selected source valid as the indication changes; prefer an EXACT mapping.
  useEffect(() => {
    if (blocks.length === 0) { setSourceId(null); return; }
    if (sourceId && blocks.some((b) => b.source.sourceId === sourceId)) return;
    const exact = blocks.find((b) => b.matchTier === "EXACT");
    setSourceId((exact ?? blocks[0]).source.sourceId);
  }, [blocks, sourceId]);

  const active = blocks.find((b) => b.source.sourceId === sourceId) ?? null;

  return (
    <section className="si-card si-prev-panel" aria-labelledby="si-prev-heading">
      <header className="si-prev-header">
        <h2 id="si-prev-heading">Epidemiology &amp; prevalence</h2>
        {blocks.length > 1 && (
          <div className="si-prev-sources" role="tablist" aria-label="Data source">
            {blocks.map((b) => (
              <button key={b.source.sourceId} type="button" role="tab"
                      aria-selected={b.source.sourceId === sourceId}
                      className={`si-prev-sourcetab${b.source.sourceId === sourceId ? " is-active" : ""}`}
                      onClick={() => setSourceId(b.source.sourceId)}>
                {b.source.sourceName}
                {b.matchTier !== "EXACT" && <span className="si-prev-tierdot" title={`${b.matchTier} mapping`} />}
              </button>
            ))}
          </div>
        )}
      </header>

      {!meshUi && <p className="si-muted">Choose an indication above to see localized burden.</p>}
      {status === "loading" && <div className="si-prev-skeleton" aria-hidden="true" />}
      {status === "error" && <p className="si-error-inline" role="alert">{error}</p>}

      {status === "success" && blocks.length === 0 && (
        <div className="si-prev-unmapped">
          <p><strong>No prevalence data for this indication.</strong></p>
          {data?.notes.map((n) => <p key={n} className="si-muted">{n}</p>)}
          <p className="si-muted">
            This means <em>unknown</em>, not zero — the indication has no reviewed entry in
            <code> mesh_cause_map</code>.
          </p>
        </div>
      )}

      {status === "success" && blocks.length > 0 && (
        <>
          <div className="si-prev-body">
            <PrevalenceMap block={active} centroids={centroids} selectedCountries={countries} />
            <PrevalenceStats block={active} countryName={countryName} />
          </div>
          {(data?.notes.length ?? 0) > 0 && (
            <ul className="si-prev-notes">{data!.notes.map((n) => <li key={n}>{n}</li>)}</ul>
          )}
        </>
      )}
    </section>
  );
}
