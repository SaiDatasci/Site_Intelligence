import type { AreaResult } from "../../api/siteIntelligence";
import { titleCase } from "./format";

/** The cities of the shortlisted sites: activity, competition and sponsor presence. */
export function AreaPanel({ areas }: { areas: AreaResult[] }) {
  if (areas.length === 0) return null;
  return (
    <table className="si-grid si-areas">
      <thead>
        <tr>
          <th>City</th><th>Trials in window</th><th>Recruiting</th><th>Competing</th><th>Related</th>
          <th>Named sites</th><th>Masked</th><th>Leading sponsors</th>
        </tr>
      </thead>
      <tbody>
        {areas.map((a) => (
          <tr key={a.cityKey}>
            <td>{a.cityName ? titleCase(a.cityName) : "(city not specified)"}, {a.countryIso}</td>
            <td>{a.summary.distinctTrials}</td>
            <td>{a.summary.recruitingTrials}</td>
            <td title="Recruiting trials in the same or a narrower indication">{a.summary.competingTrials}</td>
            <td title="Recruiting trials in a related indication (same parent concept)">{a.summary.competingRelatedTrials}</td>
            <td>{a.summary.namedSiteCount}</td>
            <td>{a.summary.maskedLocationCount}</td>
            <td className="si-muted">{(a.summary.sponsors ?? []).slice(0, 3).map((s) => `${s.name} (${s.trialCount})`).join(", ")}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
