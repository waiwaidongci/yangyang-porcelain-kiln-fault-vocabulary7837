from fractions import Fraction
import unittest

from service.domain import semantics


def clause(identity, **values):
    default = {'scope': 'north', 'term': 'frost marks', 'phase': 'heat', 'atmosphere': 'any',
               'first_c': '900', 'last_c': '1050', 'meaning': 'mark', 'action': 'review-ramp', 'reference': 'Studio 12'}
    return dict(semantics.clean(default | values), id=identity)


class FiringClauses(unittest.TestCase):
    def test_fahrenheit_decimal_is_converted_without_roundoff(self):
        self.assertEqual(semantics.temperature('1832', 'F'), Fraction(1000))

    def test_upper_temperature_is_exclusive(self):
        conditions = semantics.query({'scope': 'north', 'term': 'frost marks', 'temperature': '1050'})
        self.assertEqual(semantics.search([clause('first')], conditions)['outcome'], 'outside_temperature_or_atmosphere')

    def test_phases_only_conflict_if_the_search_lacks_phase(self):
        query = semantics.query({'scope': 'north', 'term': 'frost marks', 'temperature': '1000'})
        rows = [clause('warm'), clause('cool', phase='cool', meaning='cool-frost')]
        self.assertEqual(semantics.search(rows, query)['outcome'], 'phase_context_needed')
        self.assertEqual(semantics.diagnose(rows)[1], [])

    def test_conflicting_actions_count_even_when_canonical_meaning_is_same(self):
        _, issues = semantics.diagnose([clause('first', atmosphere='oxidation'), clause('second', atmosphere='oxidation', action='hold-lot')])
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]['alternatives'], ['mark/hold-lot', 'mark/review-ramp'])

    def test_any_atmosphere_rule_overlaps_specific_rule(self):
        _, issues = semantics.diagnose([clause('first'), clause('second', atmosphere='reduction', meaning='changed')])
        self.assertEqual([row['atmosphere'] for row in issues], ['reduction'])

    def test_fullwidth_labels_retain_word_boundaries(self):
        self.assertEqual(semantics.lexeme('ＦＲＯＳＴ－ＭＡＲＫＳ'), 'frost marks')
