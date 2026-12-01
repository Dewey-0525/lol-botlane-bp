import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from scraper.lolalytics_build_probe import SourceValidationError
from scripts.kr_position_removals import verified_removals
from scripts.validate_kr_source import tier_roster, tier_url
from test_kr_integration import make_catalog, make_trial


class RemovalEvidenceTests(unittest.TestCase):
    def test_raw_rosters_and_same_window_position_must_agree(self):
        with tempfile.TemporaryDirectory() as temp:
            trial = Path(temp)
            catalog = make_catalog()
            removal = trial / "position-removals"
            removal.mkdir()
            _, report = make_trial(removal)
            report["cases"] = [case for case in report["cases"] if case["requested_scope"]["champion"] == "ashe"]
            for source in report["cases"][0]["sources"].values():
                source.update(requested_at_utc="2026-11-03T11:59:30+00:00",
                              completed_at_utc="2026-11-03T12:00:00+00:00")
            path = removal / "round-1/report.json"
            path.write_text(json.dumps(report))
            dataset = {"meta": {"patch": "16.21"}, "tiers": {"bottom": {"karthus": "A"}, "support": {"leona": "A"}}}

            def roster(directory, stamp, bottom):
                (directory / "roster").mkdir(parents=True, exist_ok=True)
                manifest = dict(patch="16.21", region="kr", tier="emerald_plus", queue="ranked",
                                candidates=[], sources={}, created_at_utc=stamp)
                for lane, ids in (("bottom", bottom), ("support", ["89"])):
                    payload = dict(queue=420, response={"valid": True}, tier={"5": {"lane": {
                        lane: {"cid": {cid: {"games": 200, "wr": 50} for cid in ids}}
                    }}})
                    raw = json.dumps(payload).encode()
                    (directory / "roster" / f"{lane}.json").write_bytes(raw)
                    url = tier_url("16.21", lane)
                    manifest["sources"][lane] = dict(url=url, final_url=url, http_status=200,
                                                     sha256=hashlib.sha256(raw).hexdigest(), requested_at_utc=stamp)
                    manifest["candidates"].extend(tier_roster(payload, lane, catalog)[0])
                (directory / "manifest.json").write_text(json.dumps(manifest))

            end = trial / "end-roster-check"
            roster(trial, "2026-11-03T11:59:00+00:00", ["30"])
            roster(end, "2026-11-03T12:01:00+00:00", ["30"])
            verified = verified_removals(trial, catalog, dataset)
            self.assertEqual(verified["bottom"]["ashe"]["games"], 200)

            roster(end, "2026-11-03T12:01:00+00:00", ["22", "30"])
            with self.assertRaisesRegex(SourceValidationError, "matching start and end"):
                verified_removals(trial, catalog, dataset)

            roster(end, "2026-11-03T11:59:45+00:00", ["30"])
            with self.assertRaisesRegex(SourceValidationError, "not between"):
                verified_removals(trial, catalog, dataset)

            roster(end, "2026-11-03T12:01:00+00:00", ["30"])
            with (removal / "round-1/ashe_bottom/team.json").open("ab") as body:
                body.write(b" ")
            with self.assertRaisesRegex(SourceValidationError, "raw evidence failed"):
                verified_removals(trial, catalog, dataset)
