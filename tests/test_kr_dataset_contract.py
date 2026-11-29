"""Synthetic corruption checks for the actual snapshot startup boundary."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts.kr_dataset_contract import validate_position_dataset
from scraper.chinese_getchampion.hero_id_mapping import HERO_ID_MAPPING
import app as service


def synthetic_dataset():
    names = list(HERO_ID_MAPPING)
    identities = {key: {'champion_id': value} for key, value in HERO_ID_MAPPING.items()}
    lanes = {'bottom': names[:25], 'support': names[25:60]}
    db = dict(meta=dict(positions_required=True, region='kr', tier='emerald_plus', queue='ranked',
                        patch='16.23', identity_version='16.23.1', min_relation_games=100,
                        fetch_errors_count=0, update_time='2026-11-25T13:00:00+00:00'),
              synergy={}, counter={}, tiers={}, hero_stats={}, synergy_by_lane={}, counter_by_lane={})
    stat = dict(win_rate=50.0, games=100)
    for lane, candidates in lanes.items():
        db['tiers'][lane] = {name: 'A' for name in candidates}
        db['hero_stats'][lane] = {name: dict(stat) for name in candidates}
        opposite = 'support' if lane == 'bottom' else 'bottom'
        db['synergy_by_lane'][lane] = {name: {other: dict(stat) for other in lanes[opposite]} for name in candidates}
        db['counter_by_lane'][lane] = {name: {field: {other: dict(stat) for other in lanes[enemy_lane]}
                                                for field, enemy_lane in (('vs_adc', 'bottom'), ('vs_sup', 'support'))}
                                        for name in candidates}
    return db, identities


class DatasetContractTests(unittest.TestCase):
    def test_qualified_contract_keeps_existing_coverage_floors(self):
        db, identities = synthetic_dataset()
        self.assertTrue(validate_position_dataset(db, identities)['passed'])

    def test_wrong_scope_naive_time_or_failed_capture_is_rejected(self):
        for key, value in (('region', 'all'), ('patch', None), ('fetch_errors_count', 1),
                           ('min_relation_games', 99), ('update_time', '2026-11-25 13:00:00')):
            with self.subTest(key=key):
                db, identities = synthetic_dataset()
                db['meta'][key] = value
                with self.assertRaises((ValueError, KeyError, TypeError)):
                    validate_position_dataset(db, identities)

    def test_bad_numbers_and_low_sample_cannot_enter_runtime(self):
        for games, wr in ((99, 50), (True, 50), (100, float('nan')), (100, 101)):
            db, identities = synthetic_dataset()
            first = next(iter(db['hero_stats']['support']))
            db['hero_stats']['support'][first] = dict(games=games, win_rate=wr)
            with self.assertRaises(ValueError):
                validate_position_dataset(db, identities)

    def test_missing_position_or_unknown_identity_is_rejected(self):
        db, identities = synthetic_dataset()
        del db['counter_by_lane']['bottom'][next(iter(db['tiers']['bottom']))]
        with self.assertRaises(ValueError):
            validate_position_dataset(db, identities)
        db, identities = synthetic_dataset()
        del identities[next(iter(db['tiers']['bottom']))]
        with self.assertRaises(ValueError):
            validate_position_dataset(db, identities)

    def test_old_flat_matrix_cannot_contaminate_position_snapshot(self):
        db, identities = synthetic_dataset()
        db['counter'] = {'unscoped': {'vs_adc': {}}}
        with self.assertRaises(ValueError):
            validate_position_dataset(db, identities)

    def test_actual_application_load_calls_contract_before_caching(self):
        db, identities = synthetic_dataset()
        db['meta']['region'] = 'all'
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'dataset.json'
            path.write_text(json.dumps(db))
            with patch.object(service, 'DB_PATH', str(path)), \
                    patch.object(service, 'DB', None), \
                    patch.object(service, 'load_champion_meta', return_value=identities):
                with self.assertRaises(ValueError):
                    service.get_db()
                self.assertIsNone(service.DB)


if __name__ == '__main__':
    unittest.main()
