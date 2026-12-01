import type { TrialRef } from "../../api/siteIntelligence";
import {
  formatParticipants,
  participantsTooltip,
  RECRUITMENT_STATUS_LABELS,
  RECRUITMENT_STATUS_TONE,
} from "./format";

/**
 * Trials behind a site or area. Each links to its registry record (`url`) and to every
 * linked registration in other registries (`linkedRegistrations[].url`), e.g. a
 * ClinicalTrials.gov trial with its EU CT (CTIS) and EudraCT numbers.
 *
 * Two fields come from the registry's posted results rather than its protocol:
 *   recruitmentStatus          — crosswalk of (lifecycle, endReason); always present
 *   completedParticipantsCount — null unless the sponsor has posted a results section
 *                                (403 of 2,551 stored CT.gov trials here, 15.8%)
 *
 * A null participant count renders as an explicit "no results posted" chip rather than
 * a dash or a zero: absent is not the same as none, and an operations reader must not
 * read a blank as poor retention. A posted 0 renders as "0 completed" and stays visibly
 * distinct from the null case.
 *
 * The row reads "<enrolled> enrolled ➔ <completed> completed". The left number is
 * labelled "planned" instead of "enrolled" when `enrolledType` is PLANNED, because that
 * figure is a protocol target rather than accrual — printing a target as an enrolment
 * overstates throughput at exactly the sites that have not finished recruiting, which is
 * the population a feasibility reader is trying to discriminate.
 *
 * Start date is intentionally not shown: the time window is already stated in the run
 * bar, and the per-row date added a column of noise without changing any decision.
 *
 * Rows are the site's trial RECORD, not its on-indication trials, because C2 scores general
 * clinical volume. Trials outside the requested indication are ordered last and carry an
 * "other indication" badge — without it, a bladder-cancer study listed under a diabetes
 * query reads as a matching failure when it is really the site's other work.
 */
export function EvidenceList({ trials, total }: { trials: TrialRef[]; total: number }) {
  if (trials.length === 0) return <p className="si-muted">No trials to show.</p>;
  return (
    <div className="si-evidence">
      <ul>
        {trials.map((t) => {
          const completed = formatParticipants(t.completedParticipantsCount);
          const enrolled = formatParticipants(t.enrolledCount);
          const partial = (t.completedPeriodCount ?? 1) > 1;
          return (
            <li key={t.trialUid} className={t.aligned === false ? "si-evidence-other" : undefined}>
              <a href={t.url} target="_blank" rel="noopener noreferrer" className="si-evidence-title">
                <span className={`si-badge si-registry-${t.registry.toLowerCase()}`}>{t.registryId}</span>
                {t.title ?? "Untitled trial"}
              </a>
              <div className="si-evidence-meta">
                {t.aligned === false && (
                  <span className="si-badge si-other-indication"
                        title="Counts toward this site's general clinical volume (C2), not toward
 its experience in the requested indication (C1)">
                    other indication
                  </span>
                )}
                <span className={`si-badge si-status ${RECRUITMENT_STATUS_TONE[t.recruitmentStatus]}`}>
                  {RECRUITMENT_STATUS_LABELS[t.recruitmentStatus]}
                </span>
                {t.recruitingNow === "YES" && <span className="si-badge si-status si-status-recruiting">Recruiting</span>}
                <span className="si-evidence-flow" title={participantsTooltip(t)}>
                  {enrolled !== null ? (
                    <>
                      <strong>{enrolled}</strong>{" "}
                      {t.enrolledType === "PLANNED" ? "planned" : "enrolled"}
                    </>
                  ) : (
                    <span className="si-muted">enrolment not stated</span>
                  )}
                  <span className="si-evidence-arrow" aria-label="leading to">&#10140;</span>
                  {completed !== null ? (
                    <>
                      <strong>{completed}</strong> completed
                      {partial && <span className="si-partial" aria-label="first study period only">*</span>}
                    </>
                  ) : (
                    <span className="si-muted">no results posted</span>
                  )}
                </span>
                <span>{t.phases.join(" / ")}</span>
                {t.linkedRegistrations.map((r) =>
                  r.url ? (
                    <a key={`${r.idType}:${r.registryId}`} href={r.url} target="_blank" rel="noopener noreferrer"
                       className="si-badge si-linked">{r.idType} {r.registryId}</a>
                  ) : (
                    <span key={`${r.idType}:${r.registryId}`} className="si-badge si-linked">{r.idType} {r.registryId}</span>
                  ),
                )}
              </div>
            </li>
          );
        })}
      </ul>
      {trials.some((t) => (t.completedPeriodCount ?? 1) > 1) && (
        <p className="si-muted si-evidence-footnote">
          * completers of the first reported study period; later periods are reported separately by the registry.
        </p>
      )}
      {total > trials.length && <p className="si-muted">Showing {trials.length} of {total} trials.</p>}
    </div>
  );
}
