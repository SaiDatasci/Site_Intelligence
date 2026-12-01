import { Fragment, useMemo, useState } from "react";
import type { SiteResult } from "../../api/siteIntelligence";
import { countryName } from "./countries";
import { EvidenceList } from "./EvidenceList";
import { pct, titleCase } from "./format";

interface Props {
  sites: SiteResult[];
  topK: number;
  selectedSiteId: string | null;
  onSelect: (siteId: string) => void;
}

/**
 * Ranked sites for clinical operations.
 *
 * The criterion percentile columns (Exp / Vol / Compl / Comp / Load) are deliberately NOT
 * rendered: they are normalised multi-criteria scores, not quantities an operations user can
 * act on, and showing them invited the reading that they are weights. Every transform, the
 * Beta-Binomial completion posterior and all 10,000 SMAA draws run server-side; the API still
 * returns `criteria[]` in full for audit and for the API client, it is simply not shown here.
 *
 * What is shown instead are two plain operational counts from `SiteRollup` / `TrialEvidence`:
 * distinct canonical trials at the site inside the request's time window, for the requested
 * indication and in total.
 *
 * Order is fixed to the API's: P(top K) descending, then expected rank ascending. It is not
 * user-sortable — re-sorting by expected rank alone produced the contradictory reading the
 * engine review called out, because the two statistics describe different features of the
 * same rank distribution.
 */
export function ResultsGrid({ sites, topK, selectedSiteId, onSelect }: Props) {
  const [expanded, setExpanded] = useState<string | null>(null);

  const rows = useMemo(
    () => [...sites].sort(
      (a, b) => b.smaa.topKAcceptability - a.smaa.topKAcceptability || a.smaa.expectedRank - b.smaa.expectedRank,
    ),
    [sites],
  );

  const strength = (p: number) => (p >= 0.5 ? "is-strong" : p >= 0.2 ? "is-moderate" : "is-weak");

  return (
    <div className="si-card si-grid-card">
      <table className="si-grid">
        <caption className="si-sr-only">
          Sites ranked by the probability of placing in the top {topK}, then by expected rank.
        </caption>
        <thead>
          <tr>
            <th scope="col" className="si-col-rank">#</th>
            <th scope="col">Site</th>
            <th scope="col" title={`Share of weight draws placing this site in the top ${topK}`}>
              P(top {topK})
            </th>
            <th scope="col" title="Mean rank across all weight draws (lower is better)">Expected rank</th>
            <th scope="col" className="si-col-num" title="Distinct canonical trials for this indication at this site, within the time window">
              Indication trials
            </th>
            <th scope="col" className="si-col-num" title="Distinct canonical trials across all indications at this site, within the time window">
              Clinical volume
            </th>
            <th scope="col">Confidence</th>
            <th scope="col" className="si-col-num">Evidence</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((site, i) => (
            <Fragment key={site.siteId}>
              <tr
                className={site.siteId === selectedSiteId ? "si-selected" : undefined}
                onClick={() => onSelect(site.siteId)}
                tabIndex={0}
                onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onSelect(site.siteId); } }}
              >
                <td className="si-col-rank"><span className="si-rank">{i + 1}</span></td>
                <td>
                  <div className="si-site-name">{site.name}</div>
                  <div className="si-muted">{titleCase(site.city)} · {countryName(site.countryIso)}</div>
                </td>
                <td>
                  <span className={`si-prob ${strength(site.smaa.topKAcceptability)}`}>
                    <span className="si-prob-track"><span className="si-prob-fill" style={{ width: pct(site.smaa.topKAcceptability) }} /></span>
                    <span className="si-prob-value">{pct(site.smaa.topKAcceptability, 1)}</span>
                  </span>
                </td>
                <td><span className="si-pill si-pill-rank">{site.smaa.expectedRank.toFixed(1)}</span></td>
                <td className="si-col-num"><span className="si-count">{site.indicationTrials.toLocaleString()}</span></td>
                <td className="si-col-num"><span className="si-count si-count-muted">{site.generalVolume.toLocaleString()}</span></td>
                <td><span className={`si-badge si-confidence-${site.confidence.toLowerCase()}`}>{titleCase(site.confidence.toLowerCase())}</span></td>
                <td className="si-col-num">
                  <button
                    type="button"
                    className="si-linkbtn"
                    aria-expanded={expanded === site.siteId}
                    onClick={(e) => { e.stopPropagation(); setExpanded(expanded === site.siteId ? null : site.siteId); }}
                  >
                    {site.evidence.length} of {site.evidenceTotal}
                  </button>
                </td>
              </tr>
              {expanded === site.siteId && (
                <tr className="si-expansion">
                  <td colSpan={8}>
                    {site.flags.length > 0 && <ul className="si-flags">{site.flags.map((f) => <li key={f}>{f}</li>)}</ul>}
                    <EvidenceList trials={site.evidence} total={site.evidenceTotal} />
                  </td>
                </tr>
              )}
            </Fragment>
          ))}
        </tbody>
      </table>
    </div>
  );
}
