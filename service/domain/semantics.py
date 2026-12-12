"""Rewrite studio fault terms against phase, temperature, and atmosphere clauses."""
from collections import defaultdict
from decimal import Decimal
from fractions import Fraction
import unicodedata

INVARIANT = 'kiln_rewrite_regions_do_not_prescribe_conflicting_actions'
PHASES = ('heat', 'soak', 'cool')
GASES = ('oxidation', 'reduction', 'any')


def scope(data):
    return data['scope']


def lexeme(value):
    from .intake import text
    raw = unicodedata.normalize('NFKC', text(value, 'fault term', 75)).casefold()
    terms = raw.replace('-', ' ').split()
    if not 1 <= len(terms) <= 5 or any(not token.isalpha() for token in terms):
        raise ValueError('fault term must contain 1–5 words')
    return ' '.join(terms)


def phase(value):
    if value not in PHASES:
        raise ValueError('phase must be heat, soak or cool')
    return value


def temperature(value, unit):
    from .intake import text
    raw = text(value, 'temperature', 10)
    if not raw.isascii() or not raw.replace('.', '', 1).isdigit():
        raise ValueError('temperature must be a positive decimal label')
    measured = Fraction(Decimal(raw))
    if unit == 'F':
        measured = (measured - 32) * Fraction(5, 9)
    elif unit != 'C':
        raise ValueError('temperature unit must be C or F')
    if not 0 <= measured <= 1550:
        raise ValueError('converted temperature outside the recording scale')
    return measured


def clean(data):
    from .intake import identifier, text
    atmosphere = data.get('atmosphere', 'any')
    if atmosphere not in GASES:
        raise ValueError('unknown firing atmosphere')
    first = temperature(data.get('first_c'), 'C')
    last = temperature(data.get('last_c'), 'C')
    if first >= last:
        raise ValueError('thermal interval is reversed or empty')
    return {'scope': identifier(data.get('scope'), 'kiln family'), 'term': lexeme(data.get('term')),
            'phase': phase(data.get('phase')), 'atmosphere': atmosphere, 'first_c': str(first), 'last_c': str(last),
            'meaning': identifier(data.get('meaning'), 'canonical defect'), 'action': identifier(data.get('action'), 'review action'),
            'reference': text(data.get('reference'), 'studio reference')}


def query(data):
    from .intake import identifier
    state = data.get('phase')
    atmosphere = data.get('atmosphere')
    if atmosphere is not None and atmosphere not in GASES[:-1]:
        raise ValueError('supply a specific observed atmosphere or omit it')
    return {'scope': identifier(data.get('scope'), 'kiln family'), 'term': lexeme(data.get('term')),
            'phase': phase(state) if state is not None else None, 'atmosphere': atmosphere,
            'temp': temperature(data['temperature'], data.get('unit', 'C')) if data.get('temperature') is not None else None}


def search(rows, q):
    direct = [row for row in rows if q['term'] == row['term'] and q['phase'] in (None, row['phase'])]
    observed = q['temp']
    scope_hits = [row for row in direct if (observed is None or Fraction(row['first_c']) <= observed < Fraction(row['last_c']))
                  and (q['atmosphere'] is None or row['atmosphere'] in ('any', q['atmosphere']))]
    meanings = {(row['meaning'], row['action']) for row in scope_hits}
    phases = sorted({row['phase'] for row in scope_hits})
    if not scope_hits:
        state = 'outside_temperature_or_atmosphere' if direct else 'kiln_term_unknown'
    elif len(meanings) == 1:
        state = 'fault_rewrite_confirmed'
    elif q['phase'] is None and len(phases) > 1:
        state = 'phase_context_needed'
    elif observed is None or (q['atmosphere'] is None and len({row['atmosphere'] for row in scope_hits}) > 1):
        state = 'firing_context_needed'
    else:
        state = 'conflicting_fault_rewrites'
    return {'outcome': state, 'matches': scope_hits, 'phases': phases, 'normalized_term': q['term'],
            'temperature_c': str(observed) if observed is not None else None}


def diagnose(rows):
    clauses = defaultdict(list)
    for row in rows:
        clauses[row['term'], row['phase']].append(row)
    problems, checked = [], 0
    for (term, state), entries in sorted(clauses.items()):
        for gas in GASES[:-1]:
            selected = [row for row in entries if row['atmosphere'] in ('any', gas)]
            boundaries = sorted({Fraction(row[key]) for row in selected for key in ('first_c', 'last_c')})
            for first, last in zip(boundaries, boundaries[1:]):
                live = [row for row in selected if Fraction(row['first_c']) <= first < Fraction(row['last_c'])]
                if not live:
                    continue
                checked += 1
                alternatives = sorted({f"{row['meaning']}/{row['action']}" for row in live})
                if len(alternatives) > 1:
                    problems.append({'location': f'{term}/{state}/{gas}/{first}', 'term': term, 'phase': state,
                                     'atmosphere': gas, 'from_c': str(first), 'until_c': str(last), 'alternatives': alternatives,
                                     'ids': [row['id'] for row in live], 'suspected_cause': 'overlapping_rewrite_clauses'})
    return checked, problems


def phase_vocabulary(db, data):
    from .projection import generation, view
    criteria = query(data)
    version = generation(db, data.get('generation'))
    entries = [row for row in view(db, version, criteria['scope']) if row['term'] == criteria['term']]
    grouped = defaultdict(list)
    for row in entries:
        grouped[row['phase']].append({'range_c': [row['first_c'], row['last_c']], 'atmosphere': row['atmosphere'],
                                      'canonical': row['meaning'], 'id': row['id']})
    return {'generation': version, 'term': criteria['term'], 'clauses': dict(sorted(grouped.items()))}


def thermo_clause_preview(db, data):
    from .projection import generation, view
    q = query(data)
    version = generation(db, data.get('generation'))
    rows = view(db, version, q['scope'])
    if q['temp'] is None:
        raise ValueError('supply temperature to compare firing context')
    alternatives = []
    for firing_phase in PHASES:
        for atmosphere in GASES[:-1]:
            observed = search(rows, dict(q, phase=firing_phase, atmosphere=atmosphere))
            identifiers = sorted({(value['meaning'], value['action']) for value in observed['matches']})
            if identifiers:
                alternatives.append({'phase': firing_phase, 'atmosphere': atmosphere, 'status': observed['outcome'],
                                     'readings': [{'fault': meaning, 'review_action': step} for meaning, step in identifiers]})
    return {'generation': version, 'temperature_c': str(q['temp']), 'readings_by_context': alternatives}
