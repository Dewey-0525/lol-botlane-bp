#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
安全数据更新脚本。

常用命令:
  python3 update_data.py                 # 运行 pre_fetch.py 更新数据
  python3 update_data.py --with-timeline # 兼容参数；新版已读取本轮 build 页时间趋势
  python3 update_data.py --check-only    # 只校验当前数据和 API

策略:
  1. 独占更新锁，在独立候选路径运行 pre_fetch.py
  2. 校验候选数据结构和覆盖率
  3. 新进程针对候选文件运行 API 回归
  4. 备份原数据，再原子替换正式文件
  5. 发布前失败或进程中断均不改动正式文件
"""

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import tempfile
from pathlib import Path
import re

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_PATH = os.path.join(BASE_DIR, "data", "botlane_dataset.json")
BACKUP_DIR = os.path.join(BASE_DIR, "data", "backups")
MIN_BOTTOM_CHAMPIONS = 25
MIN_SUPPORT_CHAMPIONS = 35
MIN_HERO_STATS_RATIO = 0.9
MIN_SYNERGY_ROWS = 10
MIN_COUNTER_ADC_ROWS = 50
MIN_COUNTER_SUP_ROWS = 30
MAX_FETCH_ERROR_RATIO = 0.25


def run_command(args, env=None):
    print(f"\n$ {' '.join(args)}")
    return subprocess.run(args, cwd=BASE_DIR, check=True, env=env)


def validate_dataset(path=None, require_guarded=False):
    path = path or DATA_PATH
    if not os.path.exists(path):
        raise FileNotFoundError(f"数据库不存在: {path}")

    with open(path, "r", encoding="utf-8") as file:
        data = json.load(file)
    if data.get('meta', {}).get('positions_required') is True:
        if require_guarded and not data.get('champion_catalog'):
            raise ValueError('新快照必须内含配套身份资料，不能分开更新')
        from app import load_champion_meta
        from scripts.kr_dataset_contract import validate_position_dataset
        validate_position_dataset(data, load_champion_meta(data))
        return data
    if require_guarded:
        raise ValueError('新更新必须使用可追溯的韩服按位置快照，拒绝旧采集格式')

    for key in [
        "meta",
        "tiers",
        "hero_stats",
        "synergy",
        "counter",
        "synergy_by_lane",
        "counter_by_lane",
    ]:
        if key not in data:
            raise ValueError(f"数据库缺少字段: {key}")

    tiers = data["tiers"]
    bottom_count = sum(
        1 for tier in tiers.get("bottom", {}).values() if tier and tier != "?"
    )
    support_count = sum(
        1 for tier in tiers.get("support", {}).values() if tier and tier != "?"
    )
    if bottom_count < MIN_BOTTOM_CHAMPIONS or support_count < MIN_SUPPORT_CHAMPIONS:
        raise ValueError(
            f"梯队数据过少: bottom={bottom_count}, support={support_count}"
        )

    hero_stats = data["hero_stats"]
    bottom_stats_count = len(hero_stats.get("bottom", {}))
    support_stats_count = len(hero_stats.get("support", {}))
    bottom_stats_ratio = bottom_stats_count / bottom_count if bottom_count else 0
    support_stats_ratio = support_stats_count / support_count if support_count else 0
    if (
        bottom_stats_ratio < MIN_HERO_STATS_RATIO
        or support_stats_ratio < MIN_HERO_STATS_RATIO
    ):
        raise ValueError(
            "基础英雄数据覆盖不足: "
            f"bottom={bottom_stats_count}/{bottom_count}, "
            f"support={support_stats_count}/{support_count}"
        )

    synergy_rows = sum(len(value) for value in data["synergy"].values())
    counter_adc_rows = sum(
        len(value.get("vs_adc", {})) for value in data["counter"].values()
    )
    counter_sup_rows = sum(
        len(value.get("vs_sup", {})) for value in data["counter"].values()
    )
    if (
        synergy_rows < MIN_SYNERGY_ROWS
        or counter_adc_rows < MIN_COUNTER_ADC_ROWS
        or counter_sup_rows < MIN_COUNTER_SUP_ROWS
    ):
        raise ValueError(
            "协同/克制数据覆盖不足: "
            f"synergy={synergy_rows}, "
            f"counter_adc={counter_adc_rows}, "
            f"counter_sup={counter_sup_rows}"
        )

    for lane in ("bottom", "support"):
        if lane not in data["synergy_by_lane"] or lane not in data["counter_by_lane"]:
            raise ValueError(f"按位置矩阵缺少 lane: {lane}")
        if not data["synergy_by_lane"][lane] or not data["counter_by_lane"][lane]:
            raise ValueError(f"按位置矩阵为空: {lane}")

    meta = data.get("meta", {})
    fetch_errors_count = int(meta.get("fetch_errors_count") or 0)
    coverage = meta.get("coverage") or {}
    fetch_attempts = int(coverage.get("fetch_attempts") or 0)
    if fetch_attempts and fetch_errors_count / fetch_attempts > MAX_FETCH_ERROR_RATIO:
        raise ValueError(
            "抓取失败比例过高: "
            f"errors={fetch_errors_count}, attempts={fetch_attempts}"
        )

    print(
        "数据校验通过: "
        f"bottom={bottom_count}, support={support_count}, "
        f"hero_stats={bottom_stats_count + support_stats_count}, "
        f"synergy={synergy_rows}, "
        f"counter_adc={counter_adc_rows}, "
        f"counter_sup={counter_sup_rows}, "
        f"fetch_errors={fetch_errors_count}"
    )
    return data


def backup_dataset():
    if not os.path.exists(DATA_PATH):
        return None
    os.makedirs(BACKUP_DIR, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S") + f".{time.time_ns()}"
    backup_path = os.path.join(BACKUP_DIR, f"botlane_dataset.{stamp}.json")
    shutil.copy2(DATA_PATH, backup_path)
    print(f"已备份旧数据: {backup_path}")
    return backup_path


def restore_backup(backup_path):
    if not backup_path:
        return
    with dataset_lock(), tempfile.TemporaryDirectory(prefix=".botlane-restore-", dir=os.path.dirname(DATA_PATH)) as directory:
        candidate = os.path.join(directory, "restored.json")
        shutil.copy2(backup_path, candidate)
        validate_dataset(candidate)
        run_api_tests(candidate)
        os.replace(candidate, DATA_PATH)
    print(f"已恢复旧数据: {backup_path}")


@contextmanager
def dataset_lock():
    """Serialize cooperative updates and restores on supported macOS/Linux hosts."""
    os.makedirs(os.path.dirname(DATA_PATH), exist_ok=True)
    with open(DATA_PATH + ".update.lock", "a+b") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("已有数据更新或回退正在执行") from exc
        try:
            yield
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def file_digest(path):
    if not os.path.exists(path):
        return None
    with open(path, "rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def run_api_tests(dataset_path=None):
    env = os.environ.copy()
    env["BOTLANE_DATA_PATH"] = os.path.abspath(dataset_path or DATA_PATH)
    run_command([sys.executable, "test_api.py"], env=env)
    snapshot = json.loads(Path(env['BOTLANE_DATA_PATH']).read_text())
    if snapshot.get('meta', {}).get('positions_required') is True:
        with tempfile.TemporaryDirectory(prefix='lol-kr-api-check-') as directory:
            report = str(Path(dataset_path).with_suffix('.api-check.json')) if dataset_path else str(Path(directory)/'api-check.json')
            run_command([sys.executable, 'scripts/check_kr_trial_runtime.py', '--output', report], env=env)


def install_candidate_avatars(candidate, dataset):
    assets = Path(candidate).with_suffix('.assets')
    target = Path(BASE_DIR)/'static/avatars'
    target.mkdir(parents=True, exist_ok=True)
    catalog = dataset['champion_catalog']['champions']
    if assets.is_dir():
        manifest = json.loads((assets/'manifest.json').read_text())
        for name, digest in manifest.items():
            if not re.fullmatch(r'[1-9]\d*\.png', name) or name[:-4] not in catalog:
                raise ValueError('候选头像身份或文件名无效')
            source = assets/name
            raw = source.read_bytes()
            if source.is_symlink() or not raw.startswith(b'\x89PNG\r\n\x1a\n') or hashlib.sha256(raw).hexdigest() != digest:
                raise ValueError('候选头像证据不匹配')
            destination = target/name
            if destination.exists():
                if destination.read_bytes() != raw:
                    raise ValueError('已有头像与候选文件冲突，不覆盖原文件')
                continue
            with tempfile.NamedTemporaryFile(dir=target, prefix='.avatar-', delete=False) as file:
                temporary = Path(file.name)
                file.write(raw)
            try:
                os.link(temporary, destination)  # Never overwrite an existing ID, even if another writer races.
            finally:
                temporary.unlink(missing_ok=True)
    for lane in ('bottom', 'support'):
        for name in dataset['tiers'][lane]:
            identity = next((row for row in catalog.values() if row['key'] == name), None)
            if identity is None or not (target/f"{identity['champion_id']}.png").is_file():
                raise ValueError('候选英雄缺少可用头像，停止更新')


def update_data(with_timeline=False, timeline_limit=None, timeline_headed=False, *, source_capture_dir=None,
                round_number=1, evidence_dir=None, activate=False, patch=None, identity_version=None):
    if timeline_limit is not None or timeline_headed:
        raise ValueError('正式更新必须完整采集，不支持局部采集或浏览器兜底')
    from scripts.kr_update_guard import compare_snapshots, SnapshotUpdateRejected
    evidence = Path(evidence_dir or tempfile.mkdtemp(prefix='lol-kr-update-')).resolve()
    if evidence == Path(BASE_DIR) or Path(BASE_DIR) in evidence.parents:
        raise ValueError('更新证据必须写在仓库外')
    evidence.mkdir(parents=True, exist_ok=True)
    receipt = dict(passed=False, deployed=False, activation_requested=activate, activated=False)
    with dataset_lock(), tempfile.TemporaryDirectory(prefix=".botlane-update-", dir=os.path.dirname(DATA_PATH)) as directory:
        original_digest = file_digest(DATA_PATH)
        candidate = os.path.join(directory, "botlane_dataset.json")
        args = [sys.executable, "pre_fetch.py", "--output", candidate, '--evidence-dir', str(evidence/'capture')]
        if with_timeline:
            args.append("--with-timeline")
        if source_capture_dir:
            args.extend(['--source-capture-dir', str(source_capture_dir), '--round', str(round_number)])
        else:
            args.extend(['--baseline', str(Path(DATA_PATH).resolve())])
        if patch:
            args.extend(['--patch', patch])
        if identity_version:
            args.extend(['--identity-version', identity_version])
        try:
            previous = validate_dataset(DATA_PATH, require_guarded=True)
            run_command(args)
            data = validate_dataset(candidate, require_guarded=True)
            removals = data['meta'].pop('position_removal_observations', {})
            guard = compare_snapshots(previous, data, removals=removals)
            guard['baseline_sha256'] = original_digest
            data['meta']['update_guard'] = guard
            data['meta']['trial_only'] = not activate
            data['meta']['production_accepted'] = activate
            Path(candidate).write_text(json.dumps(data, ensure_ascii=False))
            install_candidate_avatars(candidate, data)
            run_api_tests(candidate)
            api_report = Path(candidate).with_suffix('.api-check.json')
            if api_report.exists():
                shutil.copyfile(api_report, evidence/'api-check.json')
            if file_digest(DATA_PATH) != original_digest:
                raise RuntimeError("验证期间正式数据被其他程序修改，停止发布")
            backup_dataset()
            with open(candidate, "rb") as file:
                os.fsync(file.fileno())
            os.replace(candidate, DATA_PATH)
            receipt.update(passed=True, activated=activate, update_guard=guard, snapshot_sha256=file_digest(DATA_PATH),
                           source_capture_mode=data['meta'].get('source_capture_mode'))
        except Exception as exc:
            receipt['error'] = f'{type(exc).__name__}: {exc}'
            if isinstance(exc, SnapshotUpdateRejected):
                receipt['rejection'] = exc.details
            raise
        finally:
            (evidence/'update-report.json').write_text(json.dumps(receipt, ensure_ascii=False, indent=2)+'\n')

    print("\n数据文件更新完成；运行中的网页需重新部署以加载新快照。")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--evidence-dir')
    parser.add_argument('--source-capture-dir', help='仅用于隔离真实响应回放，不代表现场更新')
    parser.add_argument('--round', type=int, default=1)
    parser.add_argument('--patch')
    parser.add_argument('--identity-version')
    parser.add_argument('--activate', action='store_true', help='正式发布批准后使用；将通过校验的新快照标为正式数据')
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="只校验当前数据和 API，不运行 pre_fetch.py",
    )
    parser.add_argument(
        "--with-timeline",
        action="store_true",
        help="兼容参数；新版已读取本轮 build 页时间趋势。",
    )
    parser.add_argument(
        "--timeline-limit",
        type=int,
        default=None,
        help="已禁用：新版必须完整采集。",
    )
    parser.add_argument(
        "--timeline-headed",
        action="store_true",
        help="已禁用：新版不使用浏览器兜底。",
    )
    args = parser.parse_args()

    if args.check_only:
        validate_dataset()
        run_api_tests()
        print("\n当前数据可用。")
        return

    update_data(
        with_timeline=args.with_timeline,
        timeline_limit=args.timeline_limit,
        timeline_headed=args.timeline_headed,
        source_capture_dir=args.source_capture_dir, round_number=args.round,
        evidence_dir=args.evidence_dir, activate=args.activate,
        patch=args.patch, identity_version=args.identity_version,
    )


if __name__ == "__main__":
    main()
