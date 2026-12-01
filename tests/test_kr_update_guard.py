import copy
import unittest

from scripts.kr_update_guard import compare_snapshots, SnapshotUpdateRejected


def snapshot(bottom=1171, support=200):
    return dict(meta=dict(region='kr', tier='emerald_plus', queue='ranked', patch='16.23'),
                hero_stats=dict(bottom={'brand': {'games': bottom}}, support={'brand': {'games': support}}))


class ConsecutiveSnapshotTests(unittest.TestCase):
    def test_real_reported_drop_pattern_rejects_the_whole_update(self):
        with self.assertRaises(SnapshotUpdateRejected) as error:
            compare_snapshots(snapshot(), snapshot(1164))
        self.assertEqual(error.exception.details['regressions'], [dict(champion='brand', lane='bottom', previous=1171, candidate=1164)])

    def test_growth_in_another_position_does_not_cancel_a_drop(self):
        with self.assertRaises(SnapshotUpdateRejected):
            compare_snapshots(snapshot(), snapshot(1170, 1000))

    def test_equal_or_growing_counts_are_allowed(self):
        self.assertEqual(compare_snapshots(snapshot(), snapshot(1172))['positions_compared'], 2)

    def test_missing_old_position_is_unknown_and_rejected(self):
        changed = snapshot()
        del changed['hero_stats']['support']['brand']
        with self.assertRaises(SnapshotUpdateRejected) as error:
            compare_snapshots(snapshot(), changed)
        self.assertEqual(error.exception.details['missing_previous_positions'], [dict(champion='brand', lane='support')])

    def test_verified_removal_carries_same_patch_count_until_position_returns(self):
        active = snapshot()
        removed = snapshot()
        del removed['hero_stats']['bottom']['brand']
        evidence = {'bottom': {'brand': dict(games=1180, build_sha256='1'*64, team_sha256='2'*64)}}
        removed['meta']['update_guard'] = compare_snapshots(active, removed, removals=evidence)
        self.assertEqual(removed['meta']['update_guard']['removed_positions'][0]['games'], 1180)
        still_absent = copy.deepcopy(removed)
        still_absent['meta']['update_guard'] = compare_snapshots(removed, still_absent)
        self.assertEqual(still_absent['meta']['update_guard']['retired_position_counts']['bottom'], {'brand': 1180})
        with self.assertRaises(SnapshotUpdateRejected) as error:
            compare_snapshots(still_absent, snapshot(1179))
        self.assertEqual(error.exception.details['regressions'][0]['previous'], 1180)
        returned = compare_snapshots(still_absent, snapshot(1180))
        self.assertEqual(returned['returned_positions'], [dict(champion='brand', lane='bottom')])
        self.assertEqual(returned['retired_position_counts']['bottom'], {})
        next_patch = snapshot(100)
        next_patch['meta']['patch'] = '16.24'
        self.assertEqual(compare_snapshots(still_absent, next_patch)['retired_position_counts']['bottom'], {})

    def test_verified_removal_still_rejects_drop(self):
        removed = snapshot()
        del removed['hero_stats']['bottom']['brand']
        evidence = {'bottom': {'brand': dict(games=1164, build_sha256='1'*64, team_sha256='2'*64)}}
        with self.assertRaises(SnapshotUpdateRejected) as error:
            compare_snapshots(snapshot(), removed, removals=evidence)
        self.assertEqual(error.exception.details['regressions'], [dict(champion='brand', lane='bottom', previous=1171, candidate=1164)])

    def test_patch_advance_can_start_lower_counts_but_downgrade_is_rejected(self):
        newer = snapshot(100, 100)
        newer['meta']['patch'] = '16.24'
        self.assertTrue(compare_snapshots(snapshot(), newer)['patch_changed'])
        with self.assertRaises(SnapshotUpdateRejected):
            compare_snapshots(newer, snapshot())

    def test_untraced_or_different_scope_cannot_be_compared(self):
        for key, value in (('patch', None), ('region', 'all'), ('tier', 'diamond_plus'), ('queue', 'normal')):
            changed = snapshot()
            changed['meta'][key] = value
            with self.assertRaises(SnapshotUpdateRejected):
                compare_snapshots(changed, snapshot())


if __name__ == '__main__':
    unittest.main()
