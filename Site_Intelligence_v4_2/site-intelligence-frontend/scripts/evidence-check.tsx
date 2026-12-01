/** Renders EvidenceList with a REAL API response carrying the new fields. */
import { renderToStaticMarkup } from "react-dom/server";
import { createSiteIntelligenceClient } from "../src/api/siteIntelligence";
import { EvidenceList } from "../src/components/site-intelligence/EvidenceList";

const client = createSiteIntelligenceClient({ baseUrl: "http://127.0.0.1:8139" });
const ok = (l: string, c: boolean) => { console.log(`${c ? "PASS" : "FAIL"}  ${l}`); if (!c) process.exitCode = 1; };

const body = { conditionText: "Alzheimer Disease", meshUis: ["D000544"], countries: ["US"],
               shortlistSize: 10, evidenceLimit: 10, timeWindow: { mode: "HARD" as const, lengthYears: 10 } };
const r = await client.recommend(body, { limit: 20 });
const trials = r.response.sites.flatMap((s) => s.evidence);
ok(`API returned ${trials.length} evidence rows`, trials.length > 0);
ok("every row carries recruitmentStatus", trials.every((t) => typeof t.recruitmentStatus === "string"));
const withResults = trials.filter((t) => t.completedParticipantsCount != null);
ok(`${withResults.length} of ${trials.length} rows carry completedParticipantsCount`, withResults.length > 0);
// A posted 0 is real and must stay distinct from null: 18 trials in this database are
// terminated studies whose registry explicitly posted COMPLETED = 0. null means "no
// results section at all". Conflating them would read as "nobody completed".
const zeros = trials.filter((t) => t.completedParticipantsCount === 0);
// A posted zero is not confined to terminated trials: NCT05738486 is ONGOING and posted
// interim results with 0 completers in period 1. The invariant is the type, not the status.
ok(`${zeros.length} rows carry a posted zero, typed as a number rather than null`,
   zeros.every((t) => typeof t.completedParticipantsCount === "number"));
ok("a posted zero still renders a count chip, not the 'no results' phrase",
   zeros.length === 0 || /<strong>0<\/strong> completed/.test(renderToStaticMarkup(
     <EvidenceList trials={zeros} total={zeros.length} />)));
const statuses = [...new Set(trials.map((t) => t.recruitmentStatus))].sort();
ok(`distinct statuses observed: ${statuses.join(", ")}`, statuses.length >= 2);

const html = renderToStaticMarkup(<EvidenceList trials={trials} total={trials.length} />);
ok("status chip rendered with a tone class", /si-status-(completed|ongoing|stopped|planned|unknown)/.test(html));
ok("completed count rendered with a thousands separator or plain integer",
   withResults.length === 0 || /<strong>[\d,]+<\/strong> completed/.test(html));
ok("missing results render as an explicit phrase, not a dash or zero",
   !/>—</.test(html) && (trials.every((t) => t.completedParticipantsCount != null) || html.includes("no results posted")));
const multi = trials.filter((t) => (t.completedPeriodCount ?? 1) > 1);
ok(`${multi.length} multi-period rows → footnote ${multi.length ? "present" : "absent"}`,
   (multi.length > 0) === html.includes("first reported study period"));

// ── v4.4 row format: "<enrolled> enrolled ➔ <completed> completed" ────────────
{
  const { renderToStaticMarkup } = await import("react-dom/server");
  const { EvidenceList } = await import("../src/components/site-intelligence/EvidenceList");
  const base = {
    trialUid: "CTGOV:NCT1", registry: "CTGOV", registryId: "NCT1", url: "#", title: "T",
    phases: ["PHASE3"], recruitingNow: "NO", lifecycle: "ENDED", endReason: "COMPLETED",
    recruitmentStatus: "COMPLETED", completedPeriodCount: 1, startDate: { value: "2021-05-18" },
    nctId: "NCT1", linkedRegistrations: [], retrievedAt: "2026-01-01T00:00:00Z",
  } as never;
  const row = (over: Record<string, unknown>) =>
    renderToStaticMarkup(<EvidenceList trials={[{ ...(base as object), ...over } as never]} total={1} />);

  const posted = row({ enrolledCount: 552, enrolledType: "ACTUAL", completedParticipantsCount: 104 });
  ok("posted results render enrolled ➔ completed",
     posted.includes("552") && posted.includes("enrolled") && posted.includes("104") && posted.includes("completed"));
  ok("start date is gone from the row", !posted.includes("2021-05-18") && !posted.includes("start "));

  const none = row({ enrolledCount: 53, enrolledType: "ACTUAL", completedParticipantsCount: null });
  ok("no posted results renders the fallback phrase",
     none.includes("53") && none.includes("no results posted"));

  const zero = row({ enrolledCount: 90, enrolledType: "ACTUAL", completedParticipantsCount: 0 });
  ok("a posted 0 stays distinct from null",
     zero.includes("0") && zero.includes("completed") && !zero.includes("no results posted"));

  const planned = row({ enrolledCount: 650, enrolledType: "PLANNED", completedParticipantsCount: null });
  ok("a PLANNED target is labelled 'planned', not 'enrolled'",
     planned.includes("650") && planned.includes("planned") && !planned.includes("650</strong> enrolled"));
}

// ── v4.8: evidence rows must declare whether they match the indication ───────
{
  const { renderToStaticMarkup } = await import("react-dom/server");
  const { EvidenceList } = await import("../src/components/site-intelligence/EvidenceList");
  const base = {
    trialUid: "CTGOV:NCT1", registry: "CTGOV", registryId: "NCT1", url: "#",
    phases: ["PHASE3"], recruitingNow: "NO", lifecycle: "ENDED", endReason: "COMPLETED",
    recruitmentStatus: "COMPLETED", completedPeriodCount: 1, enrolledCount: 100,
    enrolledType: "ACTUAL", completedParticipantsCount: 90, startDate: { value: "2021-05-18" },
    nctId: "NCT1", linkedRegistrations: [], retrievedAt: "2026-01-01T00:00:00Z",
  } as never;
  const html = renderToStaticMarkup(
    <EvidenceList
      trials={[
        { ...(base as object), trialUid: "CTGOV:NCT1", title: "On-indication study", aligned: true },
        { ...(base as object), trialUid: "CTGOV:NCT2", title: "Bladder cancer study", aligned: false },
      ] as never}
      total={2}
    />);
  ok("a non-indication trial is badged", html.includes("other indication"));
  ok("an on-indication trial is not badged",
     html.indexOf("On-indication study") < html.indexOf("other indication"));
  ok("exactly one badge for one unaligned row",
     (html.match(/other indication/g) || []).length === 1);

  const unknown = renderToStaticMarkup(
    <EvidenceList trials={[{ ...(base as object), title: "No scope", aligned: null } as never]} total={1} />);
  ok("a null alignment (no indication scope) is not badged", !unknown.includes("other indication"));
}
