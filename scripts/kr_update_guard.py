"""Compare consecutive qualified snapshots, never confuse patch resets with drops."""
import re


class SnapshotUpdateRejected(ValueError):
    def __init__(self, message, details):
        super().__init__(message)
        self.details = details


def compare_snapshots(previous, candidate):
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
    result = dict(policy='reject_same_scope_base_count_regression_v1',
                  scope={key: after[key] for key in scope}, baseline_patch=before['patch'],
                  candidate_patch=after['patch'], patch_changed=patches[0] != patches[1],
                  positions_compared=0, regressions=[], missing_previous_positions=[])
    if patches[1] < patches[0]:
        raise SnapshotUpdateRejected('自动更新不能退回旧版本', {**result, 'reason': 'patch_downgrade'})
    if patches[1] > patches[0]:
        return result  # A newly numbered patch starts its own counts, without old-data filling.
    for lane in ('bottom', 'support'):
        old = previous['hero_stats'][lane]
        new = candidate['hero_stats'][lane]
        for champion, record in old.items():
            if champion not in new:
                result['missing_previous_positions'].append(dict(champion=champion, lane=lane))
                continue
            first, second = record.get('games'), new[champion].get('games')
            if any(type(value) is not int or value < 100 for value in (first, second)):
                raise SnapshotUpdateRejected('基础场次不合法，停止更新', {**result, 'reason': 'invalid_base_count'})
            result['positions_compared'] += 1
            if second < first:
                result['regressions'].append(dict(champion=champion, lane=lane, previous=first, candidate=second))
    if result['regressions'] or result['missing_previous_positions']:
        # An absent old position is unknown, not zero; do not silently drop it to evade the guard.
        raise SnapshotUpdateRejected('同口径基础场次回落或旧位置无法核对，整批更新已拒绝', result)
    return result
