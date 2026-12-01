/**
 * Sidebar: per-country figures with their uncertainty interval, plus the source footnote.
 *
 * The interval is not decoration. GBD figures are modelled posteriors whose intervals are
 * frequently ±40% in low-data countries; a point estimate shown alone beside a hard trial
 * count invites a reader to treat both as measurements.
 */
import type { PrevalenceSourceBlock } from "./types";

const TIER_NOTE: Record<string, string> = {
  EXACT: "Cause maps exactly to this indication.",
  BROADER: "Mapped cause is BROADER than the indication — the figure overstates it.",
  NARROWER: "Mapped cause is NARROWER than the indication — the figure understates it.",
  MANUAL: "Mapping was assigned by hand; check it before quoting the figure.",
};

const fmt = (v: number | null | undefined, metric: string) =>
  v == null ? "—"
    : metric === "PERCENT" ? `${v.toFixed(2)}%`
    : metric === "RATE_PER_100K" ? `${v.toLocaleString(undefined, { maximumFractionDigits: 0 })}/100k`
    : v.toLocaleString();

export function PrevalenceStats({ block, countryName }:
    { block: PrevalenceSourceBlock | null; countryName: (iso: string) => string }) {
  if (!block) return <p className="si-muted">No source selected.</p>;
  const { source } = block;
  return (
    <div className="si-prev-stats">
      <table className="si-prev-table">
        <thead>
          <tr><th scope="col">Country</th><th scope="col">Estimate</th><th scope="col">Interval</th><th scope="col">Year</th></tr>
        </thead>
        <tbody>
          {block.countries.length === 0 && (
            <tr><td colSpan={4} className="si-muted">No staged estimate for the selected countries.</td></tr>
          )}
          {block.countries.map((c) => (
            <tr key={`${c.countryIso}-${c.metric}`}>
              <td>{countryName(c.countryIso)}</td>
              <td className="si-prev-value">{fmt(c.value, c.metric)}</td>
              <td className="si-muted">
                {c.lowerBound == null || c.upperBound == null
                  ? <span title="The publisher did not report an interval">not reported</span>
                  : `${fmt(c.lowerBound, c.metric)} – ${fmt(c.upperBound, c.metric)}`}
              </td>
              <td className="si-muted">{c.year}</td>
            </tr>
          ))}
        </tbody>
      </table>

      <div className={`si-prev-tier si-tier-${block.matchTier.toLowerCase()}`}>
        <strong>{block.matchTier}</strong> — {TIER_NOTE[block.matchTier] ?? ""} Cause {block.causeCode}
        {block.icd11Code && <> · ICD-11 {block.icd11Code}</>}
      </div>

      <p className="si-prev-footnote">
        <span className="si-badge si-prev-sourcebadge">{source.sourceName}</span>
        release {source.releaseVintage} · retrieved {source.retrievedAt.slice(0, 10)} ·{" "}
        <a href={source.sourceUrl} target="_blank" rel="noopener noreferrer">source</a>
        <br /><span className="si-muted">Licence: {source.licence}</span>
      </p>
    </div>
  );
}
