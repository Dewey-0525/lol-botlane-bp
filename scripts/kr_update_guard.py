"""Compare consecutive qualified snapshots, never confuse patch resets with drops."""
import re


UPDATE_POLICY = "reject_same_scope_base_count_regression_verified_removals_v2"
LANES = ("bottom", "support")


class SnapshotUpdateRejected(ValueError):
    def __init__(self, message, details):
        super().__init__(message)
        self.details = details


def _valid_count(value):
    return type(value) is int and value >= 100


def _valid_observation(observation):
    return (isinstance(observation, dict) and _valid_count(observation.get('games'))
            and all(re.fullmatch(r'[0-9a-f]{64}', str(observation.get(key, '')))
                    for key in ('build_sha256', 'team_sha256')))


def compare_snapshots(previous, candidate, *, removals=None):
    scope = ('region', 'tier', 'queue')
    before, after = previous.get('meta', {}), candidate.get('meta', {})
    expected = dict(region='kr', tier='emerald_plus', queue='ranked')
    if any(before.get(key) != value or after.get(key) != value for key, value in expected.items()):
        raise SnapshotUpdateRejected('上次快照或候选数据口径不明，停止更新', {'reason': 'unverified_or_different_scope'})
    patches = []
    for meta in (before, after):
        if not re.fullmatch(r'\d+\.\d+', str(meta.get('patch', ''))):
            raise SnapshotUpdateRejected('缺少明确版本，停止更新', {'reason': 'missing_patch'})
        patches.append(tuple(map(int, meta['patch'].split('.'))))
    result = dict(policy=UPDATE_POLICY,
                  scope={key: after[key] for key in scope}, baseline_patch=before['patch'],
                  candidate_patch=after['patch'], patch_changed=patches[0] != patches[1],
                  positions_compared=0, regressions=[], missing_previous_positions=[],
                  removed_positions=[], returned_positions=[],
                  retired_position_counts={lane: {} for lane in LANES})
    if patches[1] < patches[0]:
        raise SnapshotUpdateRejected('自动更新不能退回旧版本', {**result, 'reason': 'patch_downgrade'})
    if patches[1] > patches[0]:
        return result  # A newly numbered patch starts its own counts, without old-data filling.

    retired = before.get('update_guard', {}).get('retired_position_counts', {})
    removals = removals or {}
    for lane in LANES:
        old = previous['hero_stats'][lane]
        new = candidate['hero_stats'][lane]
        historical = retired.get(lane, {})
        observed_removed = removals.get(lane, {})
        if (not isinstance(historical, dict) or historical.keys() & old.keys()
                or not all(_valid_count(value) for value in historical.values())):
            raise SnapshotUpdateRejected('历史下架场次记录无效', {**result, 'reason': 'invalid_retirement_history'})
        if observed_removed.keys() - (old.keys() - new.keys()):
            raise SnapshotUpdateRejected('下架证据不对应本次移除的位置', {**result, 'reason': 'unexpected_removal_evidence'})

        for name, first in {**historical, **{name: row.get('games') for name, row in old.items()}}.items():
            position = dict(champion=name, lane=lane)
            observation = observed_removed.get(name)
            if name in new:
                second = new[name].get('games')
                if name in historical:
                    result['returned_positions'].append(position)
            elif name in historical:
                result['retired_position_counts'][lane][name] = first
                continue
            elif _valid_observation(observation):
                second = observation['games']
                result['removed_positions'].append({**position, **observation})
                result['retired_position_counts'][lane][name] = second
            else:
                result['missing_previous_positions'].append(position)
                continue
            if not _valid_count(first) or not _valid_count(second):
                raise SnapshotUpdateRejected('基础场次不合法，停止更新', {**result, 'reason': 'invalid_base_count'})
            result['positions_compared'] += 1
            if second < first:
                result['regressions'].append(dict(**position, previous=first, candidate=second))

    if result['regressions'] or result['missing_previous_positions']:
        raise SnapshotUpdateRejected('同口径基础场次回落或旧位置无法核对，整批更新已拒绝', result)
    return result
