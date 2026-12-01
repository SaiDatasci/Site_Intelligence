import type { CriterionId, CriterionValue, SiteResult, TrialRef } from "../../api/siteIntelligence";

export const CRITERION_LABELS: Record<CriterionId, string> = {
  C1_ALIGNMENT: "Indication experience",
  C2_VOLUME: "Trial volume",
  C3_COMPLETION: "Completion record",
  C4_CITY_COMPETITION: "City competition",
  C5_SITE_LOAD: "Current load",
  C6_SELECTION_MODEL: "Selection model (Model A)",
};

export const CRITERION_SHORT: Record<CriterionId, string> = {
  C1_ALIGNMENT: "Exp",
  C2_VOLUME: "Vol",
  C3_COMPLETION: "Compl",
  C4_CITY_COMPETITION: "Comp",
  C5_SITE_LOAD: "Load",
  C6_SELECTION_MODEL: "ML",
};

/** 0.5216 → "52%" */
export const pct = (value: number | null | undefined, digits = 0) =>
  value == null ? "—" : `${(value * 100).toFixed(digits)}%`;

/** Percentile in [0, 1] → 0–100 score for chips (100 = best; for competition/load, 100 = least). */
export const score = (c: CriterionValue) => (c.value == null ? null : Math.round(c.value * 100));

export function criterionTooltip(c: CriterionValue): string {
  const raw = c.rawValue == null ? "" : ` · ${c.criterionId === "C3_COMPLETION" ? pct(c.rawValue) : c.rawValue} ${c.rawUnit ?? ""}`;
  const interval = c.intervalLow != null && c.intervalHigh != null
    ? ` · 80% interval ${pct(c.intervalLow)}–${pct(c.intervalHigh)}` : "";
  const estimated = c.status === "ESTIMATED" ? " · estimated (no ended trials yet)" : "";
  return `${CRITERION_LABELS[c.criterionId]}${raw}${interval}${estimated}`;
}

/** The criterion a site's winning weights emphasise most ("favoured when …"). */
export function favouredCriterion(site: SiteResult): CriterionId | null {
  const weights = site.smaa.centralWeights;
  if (!weights) return null;
  const [best] = Object.entries(weights).sort((a, b) => b[1] - a[1]);
  return (best?.[0] as CriterionId | undefined) ?? null;
}

export const titleCase = (text: string) => text.replace(/\b\p{L}/gu, (c) => c.toUpperCase());


// ── Evidence-row fields ──────────────────────────────────────────────────────

/** Display label per recruitment state. Six states, because a binary Completed/Ongoing
 *  field would mislabel a quarter of the corpus (terminated, withdrawn, planned, unknown). */
export const RECRUITMENT_STATUS_LABELS: Record<TrialRef["recruitmentStatus"], string> = {
  NOT_YET_STARTED: "Not yet started",
  ONGOING: "Ongoing",
  COMPLETED: "Completed",
  TERMINATED: "Terminated",
  WITHDRAWN: "Withdrawn",
  UNKNOWN: "Status unknown",
};

/** CSS modifier so the chip colour matches the meaning: green done, blue running, red stopped. */
export const RECRUITMENT_STATUS_TONE: Record<TrialRef["recruitmentStatus"], string> = {
  NOT_YET_STARTED: "si-status-planned",
  ONGOING: "si-status-ongoing",
  COMPLETED: "si-status-completed",
  TERMINATED: "si-status-stopped",
  WITHDRAWN: "si-status-stopped",
  UNKNOWN: "si-status-unknown",
};

/** 14832 → "14,832"; null (no results posted) → null so the caller can omit the chip. */
export const formatParticipants = (value: number | null | undefined): string | null =>
  value == null ? null : value.toLocaleString();

/**
 * Why a participant count may be partial. CT.gov reports participant flow per period, and
 * for staged designs the first period is the main study — e.g. a double-blind phase with
 * 552 completers followed by an open-label extension only 154 of them entered. We publish
 * the first period and say so rather than silently reporting the extension's number.
 */
export function participantsTooltip(trial: TrialRef): string {
  if (trial.completedParticipantsCount == null) return "No results posted to the registry";
  const periods = trial.completedPeriodCount ?? 1;
  const base = `${trial.completedParticipantsCount.toLocaleString()} participants completed`;
  return periods > 1
    ? `${base} the first of ${periods} reported study periods — later periods are reported separately`
    : `${base} the study`;
}
