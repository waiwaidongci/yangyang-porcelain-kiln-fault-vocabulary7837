"""Benchmark the publication-coverage handover read under concurrency.

Shape required by the handover contract: six source editions, at most 120
rules per edition, 32 concurrent workers each reading the same report twenty
times.  Reads must land on one complete publication, and the P95 latency must
stay below 120 ms.
"""
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from service.application import Application  # noqa: E402
from service.domain import workflow  # noqa: E402


def clause(entity, edition, first, last, phase='soak'):
    return {
        'id': entity, 'revision': 1, 'scope': 'outbuilding-kiln',
        'term': 'white pepper', 'phase': phase, 'atmosphere': 'oxidation',
        'first_c': str(first), 'last_c': str(last),
        'action': 'inspect-hold-profile', 'meaning': 'pinhole',
        'reference': f'{edition} slab',
    }


def build(app):
    head = 0
    for index in range(6):
        start = 950 + index * 40
        entries = [
            clause(f's{index}-{offset}', f'source-{index}',
                   start + offset * 8, start + offset * 8 + 60)
            for offset in range(120)
        ]
        app.dispatch('stage-kiln-fault-sheet',
                     {'edition': f'source-{index}',
                      'source': f'North kiln sheet {index}', 'entries': entries})
        result = app.dispatch('publish-kiln-vocabulary',
                              {'edition': f'source-{index}',
                               'expected_generation': head})[0]
        head = result['generation']
    return head


def main():
    with TemporaryDirectory() as folder:
        app = Application(Path(folder) / 'bench.db', workflow.configure,
                          workflow.ACTIONS, workflow.REPLAY_ACTIONS,
                          workflow.READONLY_ACTIONS,
                          workflow.SNAPSHOT_READERS)
        head = build(app)
        print(f'published generations: {head}')

        # Warm the durable report once, as the first handover publication would.
        first = app.dispatch('publication-coverage',
                             {'scope': 'outbuilding-kiln'})[0]
        print(f"editions in report: {len(first['coverage'])}, "
              f"windows: {first['window_count']}")

        request = {'scope': 'outbuilding-kiln'}
        latencies = []
        fingerprints = set()

        def one_read(_):
            begin = time.perf_counter()
            result = app.dispatch('publication-coverage', request)[0]
            elapsed = (time.perf_counter() - begin) * 1000
            return elapsed, result['fingerprint'], result['generation']

        with ThreadPoolExecutor(max_workers=32) as pool:
            outcomes = list(pool.map(one_read, range(32 * 20)))

        for elapsed, fingerprint, generation in outcomes:
            latencies.append(elapsed)
            fingerprints.add(fingerprint)
            assert generation == head

        latencies.sort()
        p95 = latencies[round(0.95 * len(latencies)) - 1]
        print(f'reads: {len(latencies)}')
        print(f'min/median/p95/max ms: '
              f'{min(latencies):.2f} / {statistics.median(latencies):.2f} '
              f'/ {p95:.2f} / {max(latencies):.2f}')
        print(f'distinct fingerprints (must be 1): {len(fingerprints)}')
        assert len(fingerprints) == 1
        assert p95 <= 120, f'P95 {p95:.2f} ms exceeds 120 ms budget'
        print('P95 within 120 ms budget: OK')


if __name__ == '__main__':
    main()
