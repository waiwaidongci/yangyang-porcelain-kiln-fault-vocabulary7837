"""Source coverage of the published kiln zones, weighted by thermal windows.

Coverage is measured against the thermal zones that are actually live in one
published generation, never against the number of staged rows.  The clauses
of every active source are split into a disjoint partition at the clause
boundaries; each partition window is then attributed to every source edition
whose clause covers it, splitting the window weight equally among them.  This
keeps the result invariant under source sheet re-layouts (reordering rows or
re-homing an entity onto another edition does not move a covered zone) and
under equivalent Celsius/Fahrenheit boundary statements.
"""
from collections import defaultdict
from fractions import Fraction
import json

from ..codec import encode, payload_hash
from ..errors import ServiceError
from . import intake, projection

# Fixed-point rendering for the human-readable share.  Exact rationals are
# always returned alongside it, so no precision is ever lost in the ruling.
SHARE_DECIMALS = 6
BOUNDARY_UNITS = ('C', 'F')

POLICY = {
    'basis': 'thermal_window_weight',
    'window_rule': 'half_open_celsius_intervals_include_lower_bound_exclude_upper',
    'overlap_ruling': 'each_disjoint_window_is_split_equally_between_every_edition_whose_live_clause_covers_it',
    'share_ruling': 'shares_are_exact_rational_window_weights_summed_per_edition',
    'boundary_ruling': 'fahrenheit_boundaries_are_converted_by_the_exact_celsius_ratio_before_partitioning',
}


def setup(db):
    db.execute('''CREATE TABLE IF NOT EXISTS coverage_report(
        id INTEGER PRIMARY KEY, generation INTEGER NOT NULL,
        scope TEXT NOT NULL, boundary_unit TEXT NOT NULL,
        result TEXT NOT NULL, digest TEXT NOT NULL,
        recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(generation,scope,boundary_unit)
    )''')
    db.execute('CREATE INDEX IF NOT EXISTS coverage_report_lookup ON coverage_report(scope,generation)')


def boundary_unit(value):
    unit = 'C' if value is None else value
    if not isinstance(unit, str) or unit.upper() not in BOUNDARY_UNITS:
        raise ValueError('boundary_unit must be C or F')
    return unit.upper()


def _decimal(measured):
    """Render a Fraction without float round-off."""
    if measured.denominator == 1:
        return str(measured.numerator)
    return f'{float(measured):.10f}'.rstrip('0').rstrip('.')


def display_boundary(measured_celsius, unit):
    """Render a canonical Celsius boundary in the requested unit, stably."""
    if unit == 'F':
        return _decimal(measured_celsius * Fraction(9, 5) + 32)
    return _decimal(measured_celsius)


def zone_windows(rows, unit):
    """Partition the live clauses of a scope into disjoint covered windows."""
    groups = defaultdict(list)
    for row in rows:
        groups[(row['term'], row['phase'], row['atmosphere'])].append(row)

    windows = []
    for term, phase, atmosphere in sorted(groups):
        entries = groups[(term, phase, atmosphere)]
        bounds = sorted({Fraction(value)
                         for row in entries for value in (row['first_c'], row['last_c'])})
        for lower, upper in zip(bounds, bounds[1:]):
            live = [row for row in entries
                    if Fraction(row['first_c']) <= lower < Fraction(row['last_c'])]
            if not live:
                continue
            weight = upper - lower
            editions = sorted({row['edition'] for row in live})
            provenance = [{
                'edition': edition,
                'record_ids': sorted(row['id'] for row in live if row['edition'] == edition),
                'window_weight': _decimal(weight / len(editions)),
            } for edition in editions]
            windows.append({
                'term': term,
                'phase': phase,
                'atmosphere': atmosphere,
                'from': display_boundary(lower, unit),
                'until': display_boundary(upper, unit),
                'boundary_unit': unit,
                'weight_celsius': _decimal(weight),
                'contributing_editions': editions,
                'provenance': provenance,
                '_lower': lower,
                '_weight': weight,
            })
    windows.sort(key=lambda item: (item['term'], item['phase'], item['atmosphere'], item['_lower']))
    return windows


def compute(db, number, scope, unit):
    rows = projection.view(db, number, scope)
    windows = zone_windows(rows, unit)
    total_weight = sum((window['_weight'] for window in windows), Fraction(0))

    totals = defaultdict(Fraction)
    record_sets = defaultdict(set)
    covered = defaultdict(int)
    for window in windows:
        per_edition = window['_weight'] / len(window['contributing_editions'])
        for edition in window['contributing_editions']:
            totals[edition] += per_edition
            covered[edition] += 1
        for source in window['provenance']:
            record_sets[source['edition']].update(source['record_ids'])

    coverage = []
    for edition in sorted(totals):
        exact = totals[edition]
        share_exact = str(exact.numerator) if exact.denominator == 1 \
            else f'{exact.numerator}/{exact.denominator}'
        coverage.append({
            'edition': edition,
            'source': intake.lookup(db, edition)['source'],
            'active_records': len(record_sets[edition]),
            'covered_windows': covered[edition],
            'share_exact': share_exact,
            'share_decimal': f'{float(exact):.{SHARE_DECIMALS}f}',
        })

    public_windows = [{key: value for key, value in window.items()
                       if not key.startswith('_')} for window in windows]
    return {
        'scope': scope,
        'generation': number,
        'boundary_unit': unit,
        'policy': dict(POLICY),
        'window_count': len(windows),
        'total_weight_celsius': _decimal(total_weight),
        'coverage': coverage,
        'windows': public_windows,
    }


def stored_report(db, data):
    """Return the persisted report for a publication if it already exists.

    This is a pure snapshot read: it never creates state and never takes the
    write lock, so concurrent handover reads do not serialize.
    """
    generation = data.get('generation')
    if generation is None:
        number = projection.head(db)
        if number == 0:
            return None
    else:
        number = generation
    try:
        scope = intake.identifier(data.get('scope'), 'scope')
        unit = boundary_unit(data.get('boundary_unit'))
    except ValueError:
        return None
    row = db.execute('''SELECT id,digest,result FROM coverage_report
        WHERE generation=? AND scope=? AND boundary_unit=?''',
                     (number, scope, unit)).fetchone()
    if row is None:
        return None
    result = json.loads(row['result'])
    result['report'] = row['id']
    result['fingerprint'] = row['digest']
    return result


def report(db, data):
    """Return the durable, retraceable coverage report for a publication."""
    number = projection.generation(db, data.get('generation'))
    scope = intake.identifier(data.get('scope'), 'scope')
    unit = boundary_unit(data.get('boundary_unit'))

    result = compute(db, number, scope, unit)
    digest = payload_hash(result)

    db.execute('''INSERT OR IGNORE INTO coverage_report(generation,scope,boundary_unit,result,digest)
        VALUES(?,?,?,?,?)''', (number, scope, unit, encode(result), digest))
    stored = db.execute('''SELECT id,digest FROM coverage_report
        WHERE generation=? AND scope=? AND boundary_unit=?''',
                        (number, scope, unit)).fetchone()
    if stored['digest'] != digest:
        raise ServiceError(409, 'coverage_definition_changed',
                           'The stored coverage report for this publication was built by another rule set')
    return dict(result, report=stored['id'], fingerprint=digest)
