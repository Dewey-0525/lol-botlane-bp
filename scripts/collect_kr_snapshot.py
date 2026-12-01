"""Produce a complete guarded KR candidate; never replace the active dataset."""
import argparse
import copy
import hashlib
import json
from pathlib import Path
import re
import shutil
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.probe_kr_build_source import REPO_ROOT, create_output_dir, fetch_evidence, _utc_now
from scripts.kr_trial_catalog import build_catalog
from scripts.kr_trial_dataset import build_dataset, read_json
from scripts.kr_position_removals import capture_removals, verified_removals
from scripts.kr_update_guard import UPDATE_POLICY
from scripts.kr_dataset_contract import validate_position_dataset
from scripts.prepare_kr_identity import main as capture_identity
from scripts.check_kr_roster_stability import main as check_end_roster
from scripts.validate_kr_source import fetch_manifest, run_round, recover_cached_mismatches, save
from scraper.lolalytics_build_probe import BuildScope
from scraper.chinese_getchampion.hero_id_mapping import HERO_ID_MAPPING


def verified_catalog(source):
    locales = []
    for locale in ('en_US', 'zh_CN'):
        path = source/f'champion-{locale}.json'
        raw = path.read_bytes()
        meta = read_json(path.with_suffix('.json.request.json'))
        payload = json.loads(raw)
        url = f"https://ddragon.leagueoflegends.com/cdn/{payload['version']}/data/{locale}/champion.json"
        if meta.get('http_status') != 200 or meta.get('url') != url or meta.get('final_url') != url or meta.get('sha256') != hashlib.sha256(raw).hexdigest():
            raise ValueError('official identity evidence failed verification')
        locales.append(payload)
    names = REPO_ROOT/'scraper/chinese_getchampion'
    result = build_catalog(*locales, HERO_ID_MAPPING, (names/'hero_names.txt').read_text().splitlines(),
                           (names/'英雄名字.txt').read_text().splitlines())
    if result != read_json(source/'catalog.json'):
        raise ValueError('stored catalog differs from verified official identities')
    return result


def emit_candidate(trial, identity, number, output, mode='saved_real_source_replay'):
    catalog = verified_catalog(identity)
    dataset, audit = build_dataset(trial, number, catalog)
    embedded = copy.deepcopy(catalog)
    embedded.pop('production_accepted', None)
    dataset['champion_catalog'] = embedded
    dataset['meta'].update(
        source='Lolalytics KR Emerald+ ranked; explicit patch; guarded build capture',
        source_capture_mode=mode,
        source_manifest_sha256=audit['manifest_sha256'],
        historical_source_issue='16.22 Brand support 1171->1164: cause remains unconfirmed',
        source_admission_policy=UPDATE_POLICY)
    removals = verified_removals(trial, catalog, dataset)
    if removals:
        dataset['meta']['position_removal_observations'] = removals
    validate_position_dataset(dataset, {row['key']: row for row in catalog['champions'].values()})
    assets = output.with_suffix('.assets')
    assets.mkdir(exist_ok=False)
    manifest = {}
    for row in catalog['champions'].values():
        name = f"{row['champion_id']}.png"
        if (REPO_ROOT/'static/avatars'/name).is_file():
            continue
        source = identity/'avatars'/name
        raw = source.read_bytes()
        meta = read_json(source.with_suffix('.png.request.json'))
        url = f"https://ddragon.leagueoflegends.com/cdn/{catalog['version']}/img/champion/{row['asset_id']}.png"
        digest = hashlib.sha256(raw).hexdigest()
        if (meta.get('http_status') != 200 or meta.get('url') != url or meta.get('final_url') != url
                or meta.get('sha256') != digest or not raw.startswith(b'\x89PNG\r\n\x1a\n')):
            raise ValueError('official portrait evidence failed verification')
        shutil.copyfile(source, assets/name)
        manifest[name] = digest
    save(assets/'manifest.json', manifest)
    save(output, dataset)
    return dataset, audit


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True)
    parser.add_argument('--evidence-dir')
    parser.add_argument('--source-capture-dir', help='Isolated saved-source replay only; never claims to be fresh')
    parser.add_argument('--baseline', help='Active snapshot for same-patch removal checks during live collection')
    parser.add_argument('--round', type=int, default=1)
    parser.add_argument('--patch')
    parser.add_argument('--identity-version')
    parser.add_argument('--with-timeline', action='store_true', help='Compatibility: guarded build capture already includes available time buckets')
    args = parser.parse_args(argv)
    output = Path(args.output).resolve()
    if output == REPO_ROOT/'data/botlane_dataset.json' or output.exists():
        parser.error('collector requires a new candidate path; use update_data.py for publication')
    output.parent.mkdir(parents=True, exist_ok=True)
    evidence = create_output_dir(args.evidence_dir)
    report = dict(started_at_utc=_utc_now(), passed=False, production_accepted=False,
                  mode='saved_real_source_replay' if args.source_capture_dir else 'fresh_source_capture')
    try:
        if args.source_capture_dir:
            root = Path(args.source_capture_dir).resolve()
            trial, identity = root/'full', root/'identity'
            source = read_json(trial/'report.json')
            roster = read_json(trial/'roster-stability.json')
            if source.get('exit_code') != 0 or not source.get('all_planned_rounds_completed') or source.get('source_count_regression_detected') or not roster.get('pool_unchanged'):
                raise ValueError('saved source did not pass complete capture and end-roster checks')
            if not 1 <= args.round <= len(source['rounds']):
                raise ValueError('requested source round was not completed')
            number = args.round
            manifest = read_json(trial/'manifest.json')
            catalog = read_json(identity/'catalog.json')
            if args.patch and args.patch != manifest['patch']:
                raise ValueError('requested patch differs from saved capture')
            if args.identity_version and args.identity_version != catalog['version']:
                raise ValueError('requested identity version differs from saved capture')
        else:
            body, meta = fetch_evidence('https://ddragon.leagueoflegends.com/api/versions.json', evidence/'versions.json')
            if body is None or meta.get('http_status') != 200:
                raise ValueError('official version discovery failed; no old-patch fallback')
            versions = json.loads(body)
            version = args.identity_version or versions[0]
            if not re.fullmatch(r'\d+\.\d+\.\d+', str(version)) or version not in versions:
                raise ValueError('official identity version is not available')
            patch = args.patch or '.'.join(version.split('.')[:2])
            if not version.startswith(patch+'.'):
                raise ValueError('source and official identity patches differ')
            identity = evidence/'identity'
            capture_identity(['--version', version, '--output-dir', str(identity)])
            catalog = verified_catalog(identity)
            trial = evidence/'full'
            trial.mkdir()
            manifest = fetch_manifest(patch, trial, catalog)
            scopes = [BuildScope(row['champion'], row['champion_id'], row['lane'], patch) for row in manifest['candidates']]
            observed = run_round(1, scopes, trial, manifest, 5)
            if observed['summary']['population_mismatches'] and not observed['summary']['failures']:
                observed = recover_cached_mismatches(observed, scopes, trial, manifest, 5)
            summary = observed['summary']
            if not summary['complete'] or summary['failures'] or summary['population_mismatches']:
                raise ValueError('complete KR capture failed; no global, older or partial fallback')
            if args.baseline:
                capture_removals(trial, manifest, catalog, read_json(args.baseline))
            if check_end_roster(['--trial-dir', str(trial), '--catalog-file', str(identity/'catalog.json')]):
                raise ValueError('source candidate roster changed during capture')
            save(trial/'report.json', dict(exit_code=0, all_planned_rounds_completed=True, source_count_regression_detected=False,
                                           count_comparison='Single capture only; cross-update comparison is mandatory in update_data.py',
                                           rounds=[observed], mode='fresh_single_full_pool_capture'))
            number = 1
        dataset, audit = emit_candidate(trial, identity, number, output, report['mode'])
        report.update(passed=True, patch=dataset['meta']['patch'], identity_version=dataset['meta']['identity_version'],
                      candidate_positions=audit['case_count'], raw_responses_verified=audit['raw_responses_verified'])
    except (ValueError, OSError, KeyError, TypeError) as exc:
        report['error'] = f'{type(exc).__name__}: {exc}'
        output.unlink(missing_ok=True)
    finally:
        report['completed_at_utc'] = _utc_now()
        save(evidence/'collector-report.json', report)
    print(json.dumps(report, ensure_ascii=False), flush=True)
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
