"""Collect and verify same-patch position removals without exporting their data."""
from datetime import datetime
import json

from scraper.lolalytics_build_probe import BuildScope, SourceValidationError
from scripts.kr_trial_dataset import read_json, replay_position_case, verified_body
from scripts.validate_kr_source import recover_cached_mismatches, run_round, tier_roster, tier_url

LANES = ("bottom", "support")
SCOPE = {"region": "kr", "tier": "emerald_plus", "queue": "ranked"}


def capture_removals(trial, manifest, catalog, previous):
    if not previous or any(previous["meta"].get(key) != manifest[key] for key in (*SCOPE, "patch")):
        return
    eligible = {(row["champion"], row["lane"]) for row in manifest["candidates"]}
    ids = {row["key"]: row["champion_id"] for row in catalog["champions"].values()}
    scopes = [BuildScope(name, ids[name], lane, manifest["patch"])
              for lane in LANES for name in previous["hero_stats"][lane]
              if (name, lane) not in eligible]
    if not scopes:
        return
    directory = trial / "position-removals"
    directory.mkdir()
    report = run_round(1, scopes, directory, manifest, 5)
    if report["summary"]["population_mismatches"] and not report["summary"]["failures"]:
        recover_cached_mismatches(report, scopes, directory, manifest, 5)


def _verified_roster(directory, manifest, catalog, patch):
    if manifest.get("patch") != patch or any(manifest.get(key) != value for key, value in SCOPE.items()):
        raise SourceValidationError("removal roster scope does not match the candidate")
    rows = []
    for lane in LANES:
        meta = manifest["sources"][lane]
        url = tier_url(patch, lane)
        if meta.get("url") != url or meta.get("final_url") != url:
            raise SourceValidationError("removal roster request scope mismatch")
        raw = verified_body(directory / "roster", f"{lane}.json", meta)
        eligible, _ = tier_roster(json.loads(raw), lane, catalog)
        rows.extend(eligible)
    if rows != manifest["candidates"]:
        raise SourceValidationError("removal roster differs from the original response")
    return {(row["champion"], row["lane"]) for row in rows}


def verified_removals(trial, catalog, dataset):
    directory = trial / "position-removals" / "round-1"
    if not directory.exists():
        return {}
    patch = dataset["meta"]["patch"]
    start = read_json(trial / "manifest.json")
    end_dir = trial / "end-roster-check"
    end = read_json(end_dir / "manifest.json")
    eligible = {(name, lane) for lane in LANES for name in dataset["tiers"][lane]}
    if not (_verified_roster(trial, start, catalog, patch)
            == _verified_roster(end_dir, end, catalog, patch) == eligible):
        raise SourceValidationError("removal requires matching start and end candidate rosters")

    start_at = datetime.fromisoformat(start["created_at_utc"])
    end_at = min(datetime.fromisoformat(meta["requested_at_utc"]) for meta in end["sources"].values())
    counts = {lane: {} for lane in LANES}
    by_id = {row["champion_id"]: row["key"] for row in catalog["champions"].values()}
    report = read_json(directory / "report.json")
    if not report.get("completed_at_utc") or not report["cases"]:
        raise SourceValidationError("missing position removal observations")
    for case in report["cases"]:
        lane = case["requested_scope"]["lane"]
        cid = case["requested_scope"]["champion_id"]
        name = by_id[cid]
        scope = BuildScope(name, cid, lane, patch)
        if (name, lane) in eligible or name in counts[lane]:
            raise SourceValidationError("duplicate observation or position still in roster")
        sources = case["sources"]
        for meta in sources.values():
            requested = datetime.fromisoformat(meta["requested_at_utc"])
            completed = datetime.fromisoformat(meta["completed_at_utc"])
            if not start_at <= requested <= completed <= end_at:
                raise SourceValidationError("position removal observation not between roster checks")
        raw_dir = directory / "after-cache-expiry" if case.get("previous_attempt") else directory
        bundle, _, _ = replay_position_case(raw_dir / f"{name}_{lane}", case, scope)
        counts[lane][name] = {
            "games": bundle["hero_stats"]["games"],
            "build_sha256": sources["build"]["sha256"],
            "team_sha256": sources["team"]["sha256"],
        }
    return counts
