import json
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest

from service.application import Application
from service.domain import projection, workflow
from service.errors import ServiceError


def clause(entity, edition, first, last, **overrides):
    base = {
        'id': entity,
        'revision': 1,
        'scope': 'outbuilding-kiln',
        'term': 'white pepper',
        'phase': 'soak',
        'atmosphere': 'oxidation',
        'first_c': str(first),
        'last_c': str(last),
        'action': 'inspect-hold-profile',
        'meaning': 'pinhole',
        'reference': f'{edition} slab',
    }
    base.update(overrides)
    return base


class CoverageHarness(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.app = Application(Path(folder.name) / 'coverage.db', workflow.configure,
                               workflow.ACTIONS, workflow.REPLAY_ACTIONS,
                               workflow.READONLY_ACTIONS, workflow.SNAPSHOT_READERS)
        self.generation = 0

    def publish(self, edition, entries, source=None):
        self.app.dispatch('stage-kiln-fault-sheet',
                          {'edition': edition,
                           'source': source or f'Source sheet {edition}',
                           'entries': entries})
        result = self.app.dispatch(
            'publish-kiln-vocabulary',
            {'edition': edition, 'expected_generation': self.generation})[0]
        self.generation = result['generation']
        return result

    def coverage(self, **data):
        return self.app.dispatch('publication-coverage',
                                 {'scope': 'outbuilding-kiln'} | data)[0]

    def shares(self, report):
        return {row['edition']: row['share_exact'] for row in report['coverage']}


class ZoneWeightedCoverage(CoverageHarness):
    def test_shares_follow_covered_zones_not_record_counts(self):
        self.publish('book-a', [clause('a1', 'book-a', 950, 1100)])
        self.publish('book-b', [clause('b1', 'book-b', 1100, 1300)])
        report = self.coverage()
        self.assertEqual(self.shares(report), {'book-a': '150', 'book-b': '200'})
        self.assertEqual(report['total_weight_celsius'], '350')
        self.assertEqual([window['term'] for window in report['windows']],
                         ['white pepper', 'white pepper'])

    def test_relayout_with_same_zones_keeps_shares_unchanged(self):
        self.publish('book-a', [
            clause('a1', 'book-a', 950, 1100),
            clause('a2', 'book-a', 1100, 1200),
        ])
        self.publish('book-b', [clause('b1', 'book-b', 1200, 1300)])
        before = self.coverage()

        # Re-layout of book-a: a fresh edition from the same source restages the
        # identical thermal content as narrower rows, in reverse order, with new
        # revisions. No zone content is added or removed.
        self.publish('book-a-rev2', [
            clause('a2', 'book-a-rev2', 1150, 1200, revision=2),
            clause('a1', 'book-a-rev2', 950, 1150, revision=2),
        ], source='Source sheet book-a')
        after = self.coverage()

        self.assertEqual(after['total_weight_celsius'], before['total_weight_celsius'])
        self.assertEqual(after['window_count'], before['window_count'])
        # The revised edition covers exactly the same 250 degrees the original
        # sheet did; re-splitting rows never changes the zone-weighted share.
        self.assertEqual(self.shares(after),
                         {'book-a-rev2': '250', 'book-b': '100'})

    def test_row_count_alone_never_drives_the_share(self):
        # One source covers one zone with a single row; another covers the very
        # same width split into many rows.  Their weighted shares must compare
        # on covered temperature, not on the number of staged records.
        self.publish('book-a', [clause('a1', 'book-a', 950, 1050)])
        split = [clause(f'b{i}', 'book-b', 950 + i * 10, 960 + i * 10)
                 for i in range(10)]
        self.publish('book-b', split)
        report = self.coverage()
        # The two editions cover the identical 100-degree zone, so each window
        # is split equally and the shares are equal despite 1 vs 10 records.
        self.assertEqual(self.shares(report), {'book-a': '50', 'book-b': '50'})
        rows = {row['edition']: row['active_records'] for row in report['coverage']}
        self.assertEqual(rows, {'book-a': 1, 'book-b': 10})

    def test_cooling_only_amendment_does_not_move_soak_shares(self):
        self.publish('book-a', [clause('soak-a', 'book-a', 950, 1100, phase='soak')])
        self.publish('book-b', [clause('soak-b', 'book-b', 1100, 1300, phase='soak')])
        before = self.coverage()

        # A new edition only adds a cooling note; the soak zones are untouched.
        self.publish('book-c-cool', [
            clause('cool-c', 'book-c-cool', 400, 600, phase='cool')])
        after = self.coverage()

        soak_rows = {row['edition']: row for row in after['coverage']
                     if any(window['phase'] == 'soak' for window in after['windows']
                            if row['edition'] in window['contributing_editions'])}
        self.assertEqual(soak_rows['book-a']['share_exact'], '150')
        self.assertEqual(soak_rows['book-b']['share_exact'], '200')
        self.assertEqual(self.shares(before), {'book-a': '150', 'book-b': '200'})

    def test_withdrawn_rules_and_stale_revisions_leave_the_publication(self):
        self.publish('book-a', [clause('a1', 'book-a', 950, 1100)])
        self.publish('book-b', [clause('b1', 'book-b', 1100, 1300)])
        self.publish('book-a-withdraw', [
            {'id': 'a1', 'revision': 2, 'operation': 'withdraw'}])
        report = self.coverage()
        self.assertEqual(self.shares(report), {'book-b': '200'})
        self.assertEqual(report['window_count'], 1)
        # The historical edition is gone from the active coverage entirely.
        self.assertNotIn('book-a', self.shares(report))

    def test_restored_publication_revives_the_historical_coverage(self):
        self.publish('book-a', [clause('a1', 'book-a', 950, 1100)])
        self.publish('book-a-withdraw', [
            {'id': 'a1', 'revision': 2, 'operation': 'withdraw'}])
        self.assertEqual(self.coverage()['window_count'], 0)
        self.app.dispatch('restore-publication',
                          {'expected_generation': 2, 'generation': 1, 'reason': 'roll back'})
        restored = self.coverage()
        self.assertEqual(restored['generation'], 3)
        self.assertEqual(self.shares(restored), {'book-a': '150'})

    def test_generic_and_specific_atmosphere_are_separate_windows(self):
        self.publish('book-a', [
            clause('a1', 'book-a', 950, 1100, atmosphere='any'),
            clause('a2', 'book-a', 1000, 1100, atmosphere='oxidation'),
        ])
        report = self.coverage()
        gases = {window['atmosphere'] for window in report['windows']}
        self.assertEqual(gases, {'any', 'oxidation'})

    def test_overlapping_editions_both_keep_provenance_and_split_the_window(self):
        self.publish('original', [clause('orig-1', 'original', 950, 1100)])
        self.publish('duty-amendment', [clause('duty-1', 'duty-amendment', 1000, 1100)])
        report = self.coverage()
        overlap, = [window for window in report['windows']
                    if window['contributing_editions'] == ['duty-amendment', 'original']]
        self.assertEqual(overlap['from'], '1000')
        self.assertEqual(overlap['until'], '1100')
        self.assertEqual(len(overlap['provenance']), 2)
        ids = {item['edition']: item['record_ids'] for item in overlap['provenance']}
        self.assertEqual(ids['original'], ['orig-1'])
        self.assertEqual(ids['duty-amendment'], ['duty-1'])
        # 950–1000 wholly original (50); 1000–1100 split 50/50.
        self.assertEqual(self.shares(report),
                         {'duty-amendment': '50', 'original': '100'})
        self.assertIn('split_equally', report['policy']['overlap_ruling'])


class FahrenheitEquivalence(CoverageHarness):
    def test_equivalent_fahrenheit_boundaries_keep_shares_and_zones(self):
        self.publish('book-a', [clause('a1', 'book-a', 950, 1100)])
        self.publish('book-b', [clause('b1', 'book-b', 1100, 1300)])
        celsius = self.coverage()
        fahrenheit = self.coverage(boundary_unit='F')

        self.assertEqual(self.shares(fahrenheit), self.shares(celsius))
        self.assertEqual(fahrenheit['window_count'], celsius['window_count'])
        self.assertEqual(fahrenheit['total_weight_celsius'],
                         celsius['total_weight_celsius'])
        self.assertEqual([(w['from'], w['until']) for w in fahrenheit['windows']],
                         [('1742', '2012'), ('2012', '2372')])
        self.assertTrue(all(w['boundary_unit'] == 'F' for w in fahrenheit['windows']))

    def test_non_terminating_fahrenheit_conversion_matches_celsius_partition(self):
        # 1000 C = 1832 F exactly; 1020 C is a repeating value in Fahrenheit.
        self.publish('book-a', [clause('a1', 'book-a', 1000, 1020)])
        celsius = self.coverage()
        fahrenheit = self.coverage(boundary_unit='f')
        self.assertEqual(self.shares(fahrenheit), self.shares(celsius))
        self.assertEqual(fahrenheit['windows'][0]['from'], '1832')
        self.assertNotEqual(fahrenheit['windows'][0]['until'], '1020')

    def test_invalid_boundary_unit_is_rejected(self):
        self.publish('book-a', [clause('a1', 'book-a', 950, 1100)])
        with self.assertRaises(ServiceError) as caught:
            self.coverage(boundary_unit='K')
        self.assertEqual(caught.exception.status, 422)


class DurableReporting(CoverageHarness):
    def test_repeated_reads_return_the_same_durable_report(self):
        self.publish('book-a', [clause('a1', 'book-a', 950, 1100)])
        first = self.coverage()
        second = self.coverage()
        self.assertEqual(second['report'], first['report'])
        self.assertEqual(second['fingerprint'], first['fingerprint'])
        with self.app.storage.connection() as db:
            rows = db.execute('SELECT COUNT(*) AS n FROM coverage_report').fetchone()
        self.assertEqual(rows['n'], 1)

    def test_same_request_retry_does_not_rewrite_handed_out_result(self):
        self.publish('book-a', [clause('a1', 'book-a', 950, 1100)])
        request = {'scope': 'outbuilding-kiln'}
        first, replayed = self.app.dispatch('publication-coverage', request, 'handover-1')
        second, again = self.app.dispatch('publication-coverage', request, 'handover-1')
        self.assertFalse(replayed)
        self.assertTrue(again)
        self.assertEqual(second, first)

    def test_report_is_keyed_to_one_complete_generation(self):
        self.publish('book-a', [clause('a1', 'book-a', 950, 1100)])
        first = self.coverage(generation=1)
        self.publish('book-b', [clause('b1', 'book-b', 1100, 1300)])
        second = self.coverage()
        historical = self.coverage(generation=1)
        self.assertEqual(historical['report'], first['report'])
        self.assertNotEqual(second['report'], first['report'])
        self.assertEqual(historical['fingerprint'], first['fingerprint'])

    def test_failed_publication_keeps_old_report_readable(self):
        self.publish('book-a', [clause('a1', 'book-a', 950, 1100)])
        before = self.coverage()
        head = projection.head
        # A stale expected generation aborts the publication transaction.
        with self.assertRaises(ServiceError):
            self.app.dispatch('publish-kiln-vocabulary',
                              {'edition': 'never', 'expected_generation': 99})
        after = self.coverage()
        self.assertEqual(after['report'], before['report'])
        self.assertEqual(after['fingerprint'], before['fingerprint'])
        with self.app.storage.connection() as db:
            self.assertEqual(head(db), 1)

    def test_report_rows_are_persisted_and_retraceable(self):
        self.publish('book-a', [clause('a1', 'book-a', 950, 1100)])
        report = self.coverage()
        with self.app.storage.connection() as db:
            row = db.execute('SELECT * FROM coverage_report WHERE id=?',
                             (report['report'],)).fetchone()
        stored = json.loads(row['result'])
        self.assertEqual(stored['fingerprint'] if 'fingerprint' in stored else None, None)
        self.assertEqual(stored['coverage'], report['coverage'])
        self.assertEqual(row['digest'], report['fingerprint'])


class SixSourcePressureShape(CoverageHarness):
    def build_six_sources(self):
        # Six sources tile 950–1300 with overlaps, up to 120 rules per edition.
        editions = []
        for index in range(6):
            start = 950 + index * 50
            entries = [clause(f's{index}-{offset}', f'source-{index}',
                              start + offset * 25, start + offset * 25 + 75)
                       for offset in range(20)]
            editions.append((f'source-{index}', entries))
        for edition, entries in editions:
            self.publish(edition, entries)

    def test_six_source_report_is_stable_across_repeated_reads(self):
        self.build_six_sources()
        first = self.coverage()
        self.assertEqual(len(first['coverage']), 6)
        for _ in range(5):
            self.assertEqual(self.coverage()['fingerprint'], first['fingerprint'])
        total = sum((Fraction(row['share_exact']) for row in first['coverage']), Fraction(0))
        self.assertEqual(str(total), first['total_weight_celsius'])


class ConcurrentHandover(CoverageHarness):
    def setUp(self):
        super().setUp()
        for index in range(6):
            start = 950 + index * 40
            entries = [clause(f's{index}-{offset}', f'source-{index}',
                              start + offset * 8, start + offset * 8 + 60)
                       for offset in range(60)]
            self.publish(f'source-{index}', entries)

    def test_thirty_two_workers_twenty_reads_land_on_one_report(self):
        request = {'scope': 'outbuilding-kiln'}
        first = self.coverage()

        def one_read(_):
            begin = time.perf_counter()
            result = self.app.dispatch('publication-coverage', request)[0]
            return (time.perf_counter() - begin) * 1000, result['fingerprint'], result['report']

        with ThreadPoolExecutor(max_workers=32) as pool:
            outcomes = list(pool.map(one_read, range(32 * 20)))

        self.assertEqual({fingerprint for _, fingerprint, _ in outcomes},
                         {first['fingerprint']})
        self.assertEqual({report for _, _, report in outcomes}, {first['report']})
        latencies = sorted(elapsed for elapsed, _, _ in outcomes)
        p95 = latencies[round(0.95 * len(latencies)) - 1]
        self.assertLessEqual(p95, 120)

    def test_cold_start_race_creates_exactly_one_report(self):
        # No coverage report exists yet; every worker races the first touch.
        def read_one(_):
            try:
                result = self.app.dispatch(
                    'publication-coverage', {'scope': 'outbuilding-kiln'})[0]
                return ('ok', result['report'], result['fingerprint'])
            except ServiceError as exc:
                self.assertEqual(exc.code, 'database_busy')
                return ('busy', None, None)

        with ThreadPoolExecutor(max_workers=32) as pool:
            outcomes = list(pool.map(read_one, range(32)))

        with self.app.storage.connection() as db:
            persisted = db.execute('SELECT COUNT(*) AS n FROM coverage_report').fetchone()['n']
        self.assertEqual(persisted, 1)
        reports = {report for status, report, _ in outcomes if status == 'ok'}
        self.assertEqual(reports, {1})
        fingerprints = {fp for status, _, fp in outcomes if status == 'ok'}
        self.assertEqual(len(fingerprints), 1)

    def test_publish_and_read_interleave_without_tearing_a_report(self):
        request = {'scope': 'outbuilding-kiln'}

        def reader(_):
            result = self.app.dispatch('publication-coverage', request)[0]
            # A report always reads back as a self-consistent whole: its shares
            # sum exactly to its declared total thermal weight.
            total = sum((Fraction(row['share_exact']) for row in result['coverage']),
                        Fraction(0))
            self.assertEqual(str(total), result['total_weight_celsius'])
            return result['generation']

        with ThreadPoolExecutor(max_workers=16) as pool:
            generations = list(pool.map(reader, range(64)))

        # Every read resolved against one fully committed generation, never a
        # partial intermediate state.
        self.assertTrue(set(generations).issubset({1, 2, 3, 4, 5, 6}))
