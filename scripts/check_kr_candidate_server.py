"""Check real two-worker WSGI startup and recovery against an isolated snapshot."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import itertools
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.probe_kr_build_source import REPO_ROOT, create_output_dir, _utc_now


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime-dir', required=True)
    parser.add_argument('--output-dir', required=True)
    args = parser.parse_args(argv)
    runtime = Path(args.runtime_dir).resolve()
    if runtime == REPO_ROOT or REPO_ROOT in runtime.parents:
        raise ValueError('server check may only use an isolated runtime')
    output = create_output_dir(args.output_dir)
    snapshot = runtime/'data/botlane_dataset.json'
    catalog = runtime/'data/champion_catalog.json'
    raw = snapshot.read_bytes()
    db = json.loads(raw)
    if (db['meta'].get('trial_only'), db['meta'].get('production_accepted')) not in ((True, False), (False, True)):
        raise ValueError('server checker requires an explicit snapshot acceptance state')
    report = dict(started_at_utc=_utc_now(), passed=False, production_accepted=False,
                  mode='REAL_LOOPBACK_TWO_WORKER_GUNICORN',
                  source_capture_mode=db['meta'].get('source_capture_mode', 'saved_real_source_replay'),
                  snapshot_sha256=hashlib.sha256(raw).hexdigest(),
                  snapshot_time=db['meta']['update_time'],
                  snapshot_marked_active=db['meta']['production_accepted'],
                  cloud_run_id=os.environ.get('GITHUB_RUN_ID'),
                  recommendation_accuracy='NOT TESTED',
                  limitation='Local runner WSGI recovery; not a Render deployment or platform rollback')

    def request(base, path, payload=None):
        body = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(base+path, data=body,
                                     headers={'Content-Type': 'application/json', 'Connection': 'close'})
        try:
            response = urllib.request.urlopen(req, timeout=10)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            return response.status, json.loads(response.read())

    @contextmanager
    def server(label, data_path=snapshot, expect_boot_failure=False):
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            port = listener.getsockname()[1]
        env = os.environ.copy()
        env.update(BOTLANE_DATA_PATH=str(data_path), BOTLANE_CATALOG_PATH=str(catalog), PYTHONDONTWRITEBYTECODE='1')
        access = output/f'{label}.access.log'
        errors = output/f'{label}.error.log'
        process = subprocess.Popen(
            [sys.executable, '-m', 'gunicorn', '--workers', '2', '--bind', f'127.0.0.1:{port}',
             '--access-logfile', str(access), '--error-logfile', str(errors),
             '--access-logformat', '%(p)s %(m)s %(U)s %(s)s', 'wsgi:app'],
            cwd=runtime, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            base = f'http://127.0.0.1:{port}'
            if expect_boot_failure:
                code = process.wait(timeout=15)
                if code == 0 or '数据地区、版本、排位范围或采集状态不合格' not in errors.read_text():
                    raise ValueError('invalid snapshot was not rejected by the startup contract')
                report['invalid_snapshot_worker_boot_rejected'] = True
                yield None
            else:
                deadline = time.monotonic()+20
                while True:
                    if process.poll() is not None:
                        raise ValueError('WSGI exited before readiness: '+errors.read_text()[-1000:])
                    try:
                        status, health = request(base, '/api/health')
                        if status == 200 and health['ok'] and health['data_meta'] == db['meta']:
                            break
                    except (OSError, ValueError):
                        pass
                    if time.monotonic() >= deadline:
                        raise TimeoutError('WSGI did not become ready')
                    time.sleep(.1)
                yield base
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait(timeout=5)

    try:
        payloads = []
        for role in ('adc', 'support'):
            for ally, enemy_ad, enemy_sup in itertools.product((False, True), repeat=3):
                payloads.append(dict(role=role, top_n=5, bp_state=dict(
                    ally_ad='ashe' if role == 'support' and ally else None,
                    ally_sup='leona' if role == 'adc' and ally else None,
                    enemy_ad='jinx' if enemy_ad else None, enemy_sup='lulu' if enemy_sup else None)))
        with server('before') as base:
            status, champions = request(base, '/api/champions')
            if status != 200 or any(len(champions[lane]) != len(db['tiers'][lane]) for lane in ('bottom', 'support')):
                raise ValueError('WSGI champion roster differs from the validated snapshot')
            with ThreadPoolExecutor(max_workers=8) as pool:
                original = list(pool.map(lambda payload: request(base, '/api/recommend', payload), payloads))
            if any(status != 200 or not body['ok'] or not body['results'] for status, body in original):
                raise ValueError('real WSGI recommendation failed')
            status, _ = request(base, '/api/recommend', dict(role='support', bp_state={'enemy_ad': 'invalidhero'}))
            if status != 400:
                raise ValueError('invalid selection did not fail correctly')
        workers = sorted(set(re.findall(r'^<(\d+)> ', (output/'before.access.log').read_text(), re.M)))
        if len(workers) != 2:
            raise ValueError('actual requests did not verify both WSGI workers')
        report.update(worker_pids_observed=workers, http_recommendation_states=len(original), invalid_selection_rejected=True)

        bad = json.loads(raw)
        bad['meta'].update(region='all', source='SYNTHETIC_STARTUP_FAILURE_FIXTURE')
        bad_path = output/'synthetic-invalid-snapshot.json'
        bad_path.write_text(json.dumps(bad))
        with server('rejected', bad_path, expect_boot_failure=True):
            pass
        with server('recovered') as base:
            with ThreadPoolExecutor(max_workers=8) as pool:
                recovered = list(pool.map(lambda payload: request(base, '/api/recommend', payload), payloads))
            if recovered != original:
                raise ValueError('recommendations changed after restarting the original code/data pair')
        report['all_recovered_responses_equal_before_failure'] = True
        report['snapshot_unchanged'] = snapshot.read_bytes() == raw
        report['passed'] = report['snapshot_unchanged']
    except (OSError, ValueError, TimeoutError, KeyError, subprocess.SubprocessError) as exc:
        report['error'] = f'{type(exc).__name__}: {exc}'
    finally:
        report['completed_at_utc'] = _utc_now()
        (output/'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2)+'\n')
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
