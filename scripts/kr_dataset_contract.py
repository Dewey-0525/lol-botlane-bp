"""Startup contract for position-specific KR snapshots; no network or release approval."""
from datetime import datetime
import math
import re

from scripts.kr_trial_dataset import existing_admission_checks
from bp_engine import TIER_SCORES


def _number(value, minimum, maximum=None):
    return (not isinstance(value, bool) and isinstance(value, (int, float))
            and math.isfinite(value) and value >= minimum
            and (maximum is None or value <= maximum))


def validate_position_dataset(db, identities):
    """Reject malformed deployed snapshots before the application caches them."""
    meta = db.get('meta', {})
    if (meta.get('region') != 'kr' or meta.get('tier') != 'emerald_plus'
            or meta.get('queue') != 'ranked' or meta.get('min_relation_games') != 100
            or not re.fullmatch(r'\d+\.\d+', str(meta.get('patch', '')))
            or not str(meta.get('identity_version', '')).startswith(meta['patch'] + '.')
            or type(meta.get('fetch_errors_count')) is not int or meta['fetch_errors_count'] != 0):
        raise ValueError('数据地区、版本、排位范围或采集状态不合格')
    stamp = datetime.fromisoformat(meta['update_time'])
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise ValueError('数据更新时间缺少时区')
    if db.get('synergy') != {} or db.get('counter') != {}:
        raise ValueError('按位置数据不能夹带无位置矩阵')
    if 'tier_board' in db and (not isinstance(db['tier_board'], dict) or db['tier_board'].keys() != {'bottom', 'support'}):
        raise ValueError('梯队榜位置无效')

    def relation(record):
        if (not isinstance(record, dict) or type(record.get('games')) is not int
                or record['games'] < 100 or not _number(record.get('win_rate'), 0, 100)):
            raise ValueError('关系样本不足或数字无效')

    for lane in ('bottom', 'support'):
        tiers = db['tiers'][lane]
        if not isinstance(tiers, dict) or not tiers or any(not isinstance(label, str) or label not in TIER_SCORES for label in tiers.values()):
            raise ValueError('英雄位置候选为空或资格无效')
        for key in ('hero_stats', 'synergy_by_lane', 'counter_by_lane'):
            if not isinstance(db[key][lane], dict) or set(db[key][lane]) != set(tiers):
                raise ValueError('按位置数据覆盖不完整')
        if 'tier_board' in db:
            board = db['tier_board'].get(lane)
            if not isinstance(board, dict) or board.keys() != tiers.keys():
                raise ValueError('梯队榜覆盖不完整')
            ranks = set()
            for row in board.values():
                relation(row)
                rank = row.get('rank')
                if type(rank) is not int or rank < 1 or rank in ranks:
                    raise ValueError('梯队榜源排名无效')
                ranks.add(rank)
        for champion in tiers:
            if champion not in identities:
                raise ValueError('候选英雄缺少已核对身份')
            relation(db['hero_stats'][lane][champion])
            partners = db['synergy_by_lane'][lane][champion]
            matchups = db['counter_by_lane'][lane][champion]
            if not isinstance(partners, dict) or not isinstance(matchups, dict) or set(matchups) != {'vs_adc', 'vs_sup'}:
                raise ValueError('关系位置结构无效')
            for target, record in partners.items():
                if target not in identities:
                    raise ValueError('配合关系存在未知身份')
                relation(record)
            for field, enemy_lane in (('vs_adc', 'bottom'), ('vs_sup', 'support')):
                rows = matchups[field]
                if not isinstance(rows, dict):
                    raise ValueError('对位关系结构无效')
                for target, record in rows.items():
                    if target not in db['tiers'][enemy_lane] or target not in identities:
                        raise ValueError('对位关系存在未知身份或错误位置')
                    relation(record)
    admission = existing_admission_checks(db)
    if not admission['passed']:
        raise ValueError('数据未达到原有完整性底线')
    return admission
