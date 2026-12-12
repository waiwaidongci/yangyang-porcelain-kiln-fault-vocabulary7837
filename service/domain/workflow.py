"""Expose publication, integrity checking, and contextual reading-room actions."""
from . import coverage, intake, locator, projection, semantics, verify


def configure(db):
    intake.setup(db)
    projection.setup(db)
    verify.setup(db)
    locator.setup(db)
    coverage.setup(db)


ACTIONS = {
    'stage-kiln-fault-sheet': intake.stage,
    'publish-kiln-vocabulary': projection.project,
    'resolve-kiln-fault': locator.search,
    'check-firing-clause-overlaps': verify.run,
    'record-kiln-rewrite': locator.keep,
    'show-kiln-phase-vocabulary': semantics.phase_vocabulary,
    'preview-firing-contexts': semantics.thermo_clause_preview,
    'source-rejections': intake.rejection_report,
    'read-source-line': intake.line_at,
    'delivery-manifest': intake.manifest,
    'restore-publication': projection.restore,
    'preview-source-correction': projection.preview,
    'publication-omissions': projection.omissions,
    'source-history': projection.timeline,
    'publication-coverage': coverage.report,
    'browse-source-scope': locator.browse,
    'read-reading-trace': locator.trace_details,
    'replay-reading-trace': locator.replay,
    'review-reading-trace': locator.review,
    'compare-lookup-window': locator.lookup_window,
    'open-reading-traces': locator.open_traces,
    'read-integrity-report': verify.inspect,
    'compare-integrity-reports': verify.compare,
    'list-integrity-reports': verify.listings,
    'open-repair-case': verify.open_case,
    'resolve-repair-case': verify.finish_case,
    'track-recurring-findings': verify.recurring_issues,
}

REPLAY_ACTIONS = {'publication-coverage'}

# Actions that never mutate the durable business state.  They run on deferred
# WAL snapshots so concurrent readers do not contend for the write lock.
# Actions that persist an idempotent report (integrity and coverage checks)
# are intentionally excluded: their first call writes a durable row.
READONLY_ACTIONS = {
    'resolve-kiln-fault',
    'show-kiln-phase-vocabulary',
    'preview-firing-contexts',
    'source-rejections',
    'read-source-line',
    'delivery-manifest',
    'preview-source-correction',
    'publication-omissions',
    'source-history',
    'browse-source-scope',
    'read-reading-trace',
    'replay-reading-trace',
    'compare-lookup-window',
    'open-reading-traces',
    'read-integrity-report',
    'compare-integrity-reports',
    'list-integrity-reports',
    'track-recurring-findings',
}

# Actions whose repeated reads can be served entirely from an already
# persisted result on a read-only snapshot.
SNAPSHOT_READERS = {
    'publication-coverage': coverage.stored_report,
}
