"""Exercise the actual update CLI in a new disposable runtime; never deploy."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.prepare_kr_trial_runtime import prepare_runtime
from scripts.probe_kr_build_source import REPO_ROOT, create_output_dir, _utc_now
from scripts.check_kr_candidate_server import main as check_server


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', required=True)
    parser.add_argument('--source-capture-dir')
    parser.add_argument('--patch')
    parser.add_argument('--identity-version')
    args = parser.parse_args(argv)
    output = create_output_dir(args.output_dir)
    runtime = prepare_runtime(output/'runtime')
    active = runtime/'data/botlane_dataset.json'
    shutil.copyfile(REPO_ROOT/'data/botlane_dataset.json', active)
    report = dict(passed=False, deployed=False, production_accepted=False, started_at_utc=_utc_now(),
                  cloud_run_id=os.environ.get('GITHUB_RUN_ID'),
                  mode='saved_real_source_replay' if args.source_capture_dir else 'fresh_source_capture',
                  isolated_activation_test=True,
                  recommendation_accuracy='NOT TESTED')
    env = {**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'}

    def invoke(label, source=None, round_number=1):
        evidence = output/label
        command = [sys.executable, '-B', 'update_data.py', '--activate', '--evidence-dir', str(evidence)]
        if source:
            command += ['--source-capture-dir', str(source), '--round', str(round_number)]
        if args.patch:
            command += ['--patch', args.patch]
        if args.identity_version:
            command += ['--identity-version', args.identity_version]
        with (output/f'{label}.log').open('w') as log:
            process = subprocess.run(command, cwd=runtime, env=env, stdout=log, stderr=subprocess.STDOUT, timeout=6600)
        receipt = json.loads((evidence/'update-report.json').read_text())
        return process.returncode, receipt

    try:
        before = active.read_bytes()
        status, receipt = invoke('successful-update', args.source_capture_dir, 3 if args.source_capture_dir else 1)
        if status or not receipt['passed']:
            raise ValueError(f'actual update CLI failed: {receipt}')
        good = active.read_bytes()
        data = json.loads(good)
        assert data['champion_catalog']['version'] == data['meta']['identity_version']
        assert data['meta']['production_accepted'] is True and data['meta']['trial_only'] is False
        assert receipt['update_guard']['baseline_sha256'] == hashlib.sha256(before).hexdigest()
        api = json.loads((output/'successful-update/api-check.json').read_text())
        assert api['passed'] and api['recommendation_scenarios'] == 16
        report['successful_update'] = receipt
        report['api'] = api

        # A deliberately modified disposable baseline reproduces a drop of one.
        # Candidate raw source stays untouched. This is a fixture, not a natural source event.
        modified = json.loads(before)
        common = modified['hero_stats']['support'].keys() & data['hero_stats']['support'].keys()
        champion = 'brand' if 'brand' in common else min(common)
        modified['hero_stats']['support'][champion]['games'] = data['hero_stats']['support'][champion]['games'] + 1
        modified['meta']['synthetic_test_fixture'] = 'baseline count +1; not a real source observation'
        active.write_text(json.dumps(modified, ensure_ascii=False))
        negative_before = active.read_bytes()
        replay_source = Path(args.source_capture_dir) if args.source_capture_dir else output/'successful-update/capture'
        status, rejection = invoke('rejected-count-drop', replay_source, 3 if args.source_capture_dir else 1)
        assert status != 0 and rejection['passed'] is False
        assert rejection['rejection']['regressions'], rejection
        assert active.read_bytes() == negative_before
        report['rejected_count_drop'] = dict(fixture=True, original_bytes_preserved=True, receipt=rejection)
        # Restore the exact verified bytes and restart actual WSGI workers.
        active.write_bytes(good)
        assert check_server(['--runtime-dir', str(runtime), '--output-dir', str(output/'wsgi-recovery')]) == 0
        report['passed'] = True
    except Exception as exc:
        report['error'] = f'{type(exc).__name__}: {exc}'
    finally:
        report['completed_at_utc'] = _utc_now()
        (output/'production-path-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2)+'\n')
    print(json.dumps(report, ensure_ascii=False), flush=True)
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
