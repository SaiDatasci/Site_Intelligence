"""
Ingestion pipeline: raw payloads → raw store → SourceRecord → TrialRecord → repository.

One call to ``run`` = one ``ingestion_run`` row.

* Every payload is stored raw first (so it can be re-parsed later).
* A record that cannot be extracted or normalised is logged as an issue and
  skipped; it never stops the run.
* Trials are written in batches; a trial that fails to write is rolled back
  alone (repository savepoints) and logged.
* If fetching itself fails (network, HTTP error), everything already
  processed is kept, the run is marked FAILED and the watermark does NOT
  advance — the next run re-fetches from the same point (writes are idempotent).
"""
from __future__ import annotations

import json
import logging
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from ..linkage.site_resolution import ResolutionOutcome, resolve_and_store
from ..models.enums import SiteResolution
from ..models.trial_record import TrialRecord
from ..normalization.normalizer import normalize_record
from ..normalization.terminology.matcher import MeshMatcher
from ..registries.base import RegistryAdapter
from ..storage.repository import (
    BatchResult,
    IngestionRun,
    LinkageResult,
    QualityIssue,
    RawPayload,
    RunStatus,
    TrialRepository,
    UpsertOutcome,
)

log = logging.getLogger(__name__)

EXTRACT_FAILED = "EXTRACT_FAILED"
WRITE_FAILED = "WRITE_FAILED"
LINK_CONFLICT = "LINK_CONFLICT"


@dataclass
class RunSummary:
    run: IngestionRun
    fetched: int = 0
    raw_new: int = 0
    batch: BatchResult = field(default_factory=BatchResult)
    issues: Counter[str] = field(default_factory=Counter)
    error: str | None = None
    linkage: LinkageResult | None = None
    sites: ResolutionOutcome | None = None

    @property
    def succeeded(self) -> bool:
        return self.run.status == RunStatus.SUCCEEDED.value

    def describe(self) -> str:
        b = self.batch
        lines = [
            f"run {self.run.run_id[:8]} · {self.run.registry} · {self.run.status}",
            f"  fetched {self.fetched:,} (raw new {self.raw_new:,}) · new {b.new:,} · updated {b.updated:,} "
            f"· unchanged {b.unchanged:,} · failed {len(b.failed):,}",
            f"  watermark {self.run.watermark_before or '—'} → {self.run.watermark_after or '(unchanged)'}",
        ]
        if self.sites is not None:
            st = self.sites
            lines.append(f"  sites: {len(st.canonical):,} records → {st.canonical_count:,} canonical sites "
                         f"({st.count(SiteResolution.AUTO_NAME):,} name merges, "
                         f"{st.count(SiteResolution.AUTO_INSTITUTE):,} institute links, "
                         f"{st.count(SiteResolution.MANUAL):,} manual; {len(st.candidates):,} pairs to review)")
        if self.linkage is not None:
            lk = self.linkage
            lines.append(f"  linkage: {lk.trials:,} registrations → {lk.groups:,} trials "
                         f"({lk.multi_registry_groups:,} registered in more than one registry"
                         + (f", {len(lk.conflicts)} conflicting link(s) refused" if lk.conflicts else "") + ")")
        if self.issues:
            lines.append("  issues: " + ", ".join(f"{k} {v:,}" for k, v in self.issues.most_common()))
        if self.error:
            lines.append(f"  error: {self.error}")
        return "\n".join(lines)


def _merge(total: BatchResult, part: BatchResult) -> None:
    total.new += part.new
    total.updated += part.updated
    total.unchanged += part.unchanged
    total.failed.extend(part.failed)
    total.outcomes.update(part.outcomes)


class IngestionPipeline:
    def __init__(
        self,
        repository: TrialRepository,
        adapter: RegistryAdapter,
        *,
        matcher: MeshMatcher | None = None,
        batch_size: int = 200,
        progress: Callable[[int], None] | None = None,
    ) -> None:
        self.repo = repository
        self.adapter = adapter
        self.matcher = matcher
        self.batch_size = max(1, batch_size)
        self.progress = progress

    def run(
        self, payloads: Iterable[RawPayload], *, scope: str = "", advance_watermark: bool = False
    ) -> RunSummary:
        """
        ``advance_watermark`` is True only for complete incremental runs (``updates``):
        importing files or single records must never move the watermark, or the next
        incremental run would skip everything older than the imported records.
        """
        run = self.repo.start_run(self.adapter.registry, scope)
        summary = RunSummary(run=run)
        batch: list[TrialRecord] = []
        issues: list[QualityIssue] = []          # always recorded (extract / write failures)
        trial_issues: list[QualityIssue] = []    # recorded unless the trial turned out UNCHANGED
        newest_update: str | None = None

        def flush() -> None:
            if batch:
                result = self.repo.upsert_trials(list(batch))
                _merge(summary.batch, result)
                for uid, error in result.failed:
                    issues.append(QualityIssue(registry=self.adapter.registry, issue_type=WRITE_FAILED,
                                               trial_uid=uid, detail=error))
                # unchanged trials already had these issues logged when their content last changed
                issues.extend(i for i in trial_issues
                              if result.outcomes.get(i.trial_uid or "") is not UpsertOutcome.UNCHANGED)
                trial_issues.clear()
                batch.clear()
            if issues:
                self.repo.record_issues(list(issues), run.run_id)
                summary.issues.update(i.issue_type for i in issues)
                issues.clear()

        try:
            for raw in payloads:
                summary.fetched += 1
                if self.repo.store_raw(raw):
                    summary.raw_new += 1
                payload = json.loads(raw.canonical_json)
                updated = self.adapter.last_updated(payload)
                if updated and (newest_update is None or updated > newest_update):
                    newest_update = updated
                try:
                    source = self.adapter.extract(payload, raw)
                    result = normalize_record(source, self.adapter.vocabulary,
                                              adapter_version=self.adapter.adapter_version, matcher=self.matcher,
                                              capabilities=self.adapter.capabilities)
                except Exception as exc:  # one bad record must not stop the run
                    log.warning("extract/normalise failed for %s: %s", raw.registry_id, exc)
                    issues.append(QualityIssue(registry=self.adapter.registry, issue_type=EXTRACT_FAILED,
                                               registry_id=raw.registry_id, detail=f"{type(exc).__name__}: {exc}"))
                    continue
                batch.append(result.trial)
                trial_issues.extend(
                    QualityIssue(registry=self.adapter.registry, issue_type=n.issue_type,
                                 registry_id=raw.registry_id, trial_uid=result.trial.trial_uid,
                                 field=n.field, detail=n.detail)
                    for n in result.issues
                )
                if len(batch) >= self.batch_size:
                    flush()
                if self.progress and summary.fetched % 100 == 0:
                    self.progress(summary.fetched)
        except Exception as exc:  # acquisition failed: keep what we have, do not advance the watermark
            flush()
            summary.sites, summary.linkage = self._resolve_sites(), self._link(run.run_id)
            summary.error = f"{type(exc).__name__}: {exc}"
            summary.run = self.repo.finish_run(run.run_id, status=RunStatus.FAILED, fetched=summary.fetched,
                                               batch=summary.batch, error_summary=summary.error[:1000])
            return summary

        flush()
        summary.sites, summary.linkage = self._resolve_sites(), self._link(run.run_id)
        watermark = (newest_update or run.watermark_before) if advance_watermark else None
        summary.run = self.repo.finish_run(run.run_id, status=RunStatus.SUCCEEDED, watermark_after=watermark,
                                           fetched=summary.fetched, batch=summary.batch)
        return summary

    def _resolve_sites(self) -> ResolutionOutcome:
        self.repo.prune_orphan_sites()
        return resolve_and_store(self.repo)

    def _link(self, run_id: str) -> LinkageResult:
        result = self.repo.assign_canonical_ids()
        if result.conflicts:
            known = self.repo.known_issue_details(LINK_CONFLICT)  # log each conflict once, not every run
            fresh = [c for c in result.conflicts if c not in known]
            self.repo.record_issues(
                [QualityIssue(registry=self.adapter.registry, issue_type=LINK_CONFLICT, detail=c) for c in fresh],
                run_id)
        return result
