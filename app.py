#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
app.py - LoL 下路 BP 助手 API 服务

本地开发启动:
  python3 app.py

主要接口:
  GET  /api/health
  GET  /api/champions
  POST /api/recommend
  GET  /api/counter/<champion>
"""

import json
import os

from flask import Flask, jsonify, render_template, request

try:
    from pypinyin import Style, lazy_pinyin
except ImportError:
    Style = None
    lazy_pinyin = None

from bp_engine import (
    TIER_SCORES,
    VALID_KEYS,
    extract_stat,
    find_counter_picks,
    new_bp_state,
    run_recommend,
)
from champion_aliases import CHAMPION_ALIASES
from scraper.chinese_getchampion.hero_id_mapping import HERO_ID_MAPPING

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("BOTLANE_DATA_PATH") or os.path.join(BASE_DIR, "data", "botlane_dataset.json")
CN_NAMES_PATH = os.path.join(BASE_DIR, "scraper", "chinese_getchampion", "英雄名字.txt")

app = Flask(__name__)
DB = None
CHAMPION_META = None

BP_SLOT_LANES = {
    "ally_ad": "bottom",
    "enemy_ad": "bottom",
    "ally_sup": "support",
    "enemy_sup": "support",
}

BP_SLOT_LABELS = {
    "ally_ad": "己方 ADC",
    "enemy_ad": "敌方 ADC",
    "ally_sup": "己方辅助",
    "enemy_sup": "敌方辅助",
}


def has_chinese(text):
    return any("\u4e00" <= char <= "\u9fff" for char in text)


def token_value(value, token_type, label=None):
    value = str(value).strip().lower()
    if not value:
        return None
    return {
        "value": value,
        "compact": "".join(value.split()),
        "type": token_type,
        "label": label or value,
    }


def add_token(tokens, seen, value, token_type, label=None):
    token = token_value(value, token_type, label)
    if not token:
        return
    key = (token["value"], token["type"])
    if key in seen:
        return
    seen.add(key)
    tokens.append(token)


def pinyin_tokens(text):
    if not lazy_pinyin or not Style or not has_chinese(text):
        return []
    syllables = [item for item in lazy_pinyin(text, errors="ignore") if item]
    initials = [
        item for item in lazy_pinyin(text, style=Style.FIRST_LETTER, errors="ignore") if item
    ]
    if not syllables:
        return []
    values = [
        ("".join(syllables), "pinyin", text),
        (" ".join(syllables), "pinyin", text),
    ]
    if initials:
        values.append(("".join(initials), "initials", text))
    return values


def build_search_tokens(cn_name, key, champion_id, aliases):
    tokens = []
    seen = set()
    add_token(tokens, seen, cn_name, "cn_name", cn_name)
    add_token(tokens, seen, key, "id", key)
    add_token(tokens, seen, key.title(), "english", key.title())
    add_token(tokens, seen, champion_id, "champion_id", str(champion_id))
    for alias in aliases:
        add_token(tokens, seen, alias, "alias", alias)
    for source in [cn_name, *aliases]:
        for value, token_type, label in pinyin_tokens(source):
            add_token(tokens, seen, value, token_type, label)
    return tokens


def has_chinese(text):
    return any("\u4e00" <= char <= "\u9fff" for char in text)


def token_value(value, token_type, label=None):
    value = str(value).strip().lower()
    if not value:
        return None
    return {
        "value": value,
        "compact": "".join(value.split()),
        "type": token_type,
        "label": label or value,
    }


def add_token(tokens, seen, value, token_type, label=None):
    token = token_value(value, token_type, label)
    if not token:
        return
    key = (token["value"], token["type"])
    if key in seen:
        return
    seen.add(key)
    tokens.append(token)


def pinyin_tokens(text):
    if not lazy_pinyin or not Style or not has_chinese(text):
        return []
    syllables = [item for item in lazy_pinyin(text, errors="ignore") if item]
    initials = [
        item for item in lazy_pinyin(text, style=Style.FIRST_LETTER, errors="ignore") if item
    ]
    if not syllables:
        return []
    values = [
        ("".join(syllables), "pinyin", text),
        (" ".join(syllables), "pinyin", text),
    ]
    if initials:
        values.append(("".join(initials), "initials", text))
    return values


def build_search_tokens(cn_name, key, champion_id, aliases):
    tokens = []
    seen = set()
    add_token(tokens, seen, cn_name, "cn_name", cn_name)
    add_token(tokens, seen, key, "id", key)
    add_token(tokens, seen, key.title(), "english", key.title())
    add_token(tokens, seen, champion_id, "champion_id", str(champion_id))
    for alias in aliases:
        add_token(tokens, seen, alias, "alias", alias)
    for source in [cn_name, *aliases]:
        for value, token_type, label in pinyin_tokens(source):
            add_token(tokens, seen, value, token_type, label)
    return tokens


def load_db():
    if not os.path.exists(DB_PATH):
        raise FileNotFoundError(
            "找不到 data/botlane_dataset.json，请先准备已验收快照并运行 python3 update_data.py"
        )
    with open(DB_PATH, "r", encoding="utf-8") as file:
        db = json.load(file)
    if db.get("meta", {}).get("positions_required"):
        from scripts.kr_dataset_contract import validate_position_dataset
        validate_position_dataset(db, load_champion_meta(db))
    return db


def get_db():
    global DB
    if DB is None:
        DB = load_db()
    return DB


def load_champion_meta(db=None):
    from scripts.kr_trial_catalog import app_metadata
    snapshot = db if db is not None else get_db()
    data_meta = snapshot.get("meta", {})
    catalog = snapshot.get("champion_catalog")
    catalog_path = (os.environ.get("BOTLANE_CATALOG_PATH") or
                    os.path.join(os.path.dirname(DB_PATH), "champion_catalog.json"))
    if 'champion_catalog' not in snapshot and os.path.exists(catalog_path):
        with open(catalog_path, encoding="utf-8") as file:
            catalog = json.load(file)
    if 'champion_catalog' in snapshot or catalog is not None:
        if not isinstance(catalog, dict) or not isinstance(catalog.get('champions'), dict) or not catalog['champions']:
            raise ValueError("英雄身份资料无效")
        if data_meta.get("positions_required"):
            if (catalog.get("version") != data_meta.get("identity_version") or
                    not str(catalog.get("version", "")).startswith(str(data_meta.get("patch")) + ".")):
                raise ValueError("英雄身份资料与数据版本不一致")
        return app_metadata(catalog, CHAMPION_ALIASES, build_search_tokens)
    if data_meta.get("positions_required"):
        raise ValueError("按位置数据缺少配套英雄身份资料")

    # Legacy snapshots remain readable for rollback. Join the two explicit
    # name files by English key, never by the mapping's insertion order.
    names_dir = os.path.dirname(CN_NAMES_PATH)
    with open(os.path.join(names_dir, "hero_names.txt"), encoding="utf-8") as file:
        english = [line.strip().lower() for line in file if line.strip()]
    with open(CN_NAMES_PATH, encoding="utf-8") as file:
        chinese = [line.strip() for line in file if line.strip()]
    if len(english) != len(chinese) or len(set(english)) != len(english) or set(english) != set(HERO_ID_MAPPING):
        raise ValueError("旧版英雄名称资料缺失或身份不一致")
    labels = dict(zip(english, chinese))
    meta = {}
    for key, champion_id in HERO_ID_MAPPING.items():
        aliases = CHAMPION_ALIASES.get(key, [])
        tokens = build_search_tokens(labels[key], key, champion_id, aliases)
        meta[key] = dict(id=key, name=key.title(), cn_name=labels[key], aliases=aliases,
                         champion_id=champion_id, avatar=f"/static/avatars/{champion_id}.png",
                         search_tokens=tokens, search_text=" ".join(token["value"] for token in tokens).lower())
    return meta


def query_lane(db, champion):
    requested = request.args.get("lane", "").strip().lower()
    eligible = [lane for lane in ("bottom", "support")
                if db["tiers"].get(lane, {}).get(champion) not in (None, "?")]
    if requested:
        if requested not in eligible:
            return None, api_error("该英雄在所选位置没有可用数据", eligible_lanes=eligible)
        return requested, None
    if len(eligible) != 1:
        return None, api_error("请指定英雄的位置：ADC 或辅助", eligible_lanes=eligible)
    return eligible[0], None


def get_champion_meta():
    global CHAMPION_META
    if CHAMPION_META is None:
        CHAMPION_META = load_champion_meta()
    return CHAMPION_META


def enrich_champion(champion_id, fallback_tier=None):
    meta = get_champion_meta().get(champion_id, {})
    return {
        "id": champion_id,
        "name": meta.get("name", champion_id.title()),
        "cn_name": meta.get("cn_name", champion_id.title()),
        "aliases": meta.get("aliases", []),
        "champion_id": meta.get("champion_id"),
        "tier": fallback_tier,
        "avatar": meta.get("avatar", f"/static/avatars/{champion_id}.png"),
        "search_tokens": meta.get("search_tokens", []),
        "search_text": meta.get("search_text", champion_id),
    }


def enrich_recommendation_rows(rows):
    for row in rows:
        meta = enrich_champion(row["name"], row.get("tier"))
        row["display_name"] = meta["cn_name"]
        row["english_name"] = meta["name"]
        row["champion_id"] = meta["champion_id"]
        row["avatar"] = meta["avatar"]
    return rows


def build_bp_display(bp_state):
    labels = {
        "ally_ad": "己方 ADC",
        "ally_sup": "己方辅助",
        "enemy_ad": "敌方 ADC",
        "enemy_sup": "敌方辅助",
    }
    display = {}
    for key, value in bp_state.items():
        champion = enrich_champion(value) if value else None
        display[key] = {
            "label": labels[key],
            "id": value,
            "display_name": champion["cn_name"] if champion else "未知",
            "avatar": champion["avatar"] if champion else None,
        }
    return display


def build_result_summary(results):
    confidence_counts = {"high": 0, "medium": 0, "low": 0, "very_low": 0}
    for row in results:
        level = row.get("confidence_level")
        if level in confidence_counts:
            confidence_counts[level] += 1
    return {
        "total": len(results),
        "confidence_counts": confidence_counts,
        "complete_data_count": confidence_counts["high"],
    }


def build_score_rows(score_map, db, lane=None, top_n=20):
    rows = []
    for champion_id, raw_value in score_map.items():
        tier = None
        if lane:
            tier = db["tiers"].get(lane, {}).get(champion_id)
        if tier == "?":
            continue
        stat = extract_stat(raw_value, legacy_games=300)
        row = {
            "name": champion_id,
            "tier": tier,
            "win_rate": round(stat["winrate"] * 100, 2) if stat["winrate"] else 0,
            "games": int(stat["games"]),
        }
        rows.append(row)
    rows.sort(key=lambda item: item["win_rate"], reverse=True)
    return enrich_recommendation_rows(rows[:top_n])


def api_error(message, status_code=400, **extra):
    payload = {"ok": False, "error": message}
    payload.update(extra)
    return jsonify(payload), status_code


def normalize_top_n(value, default=10, minimum=1, maximum=50):
    if value is None:
        return default
    if str(value).strip().lower() == "all":
        return None
    try:
        top_n = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, top_n))


def validate_bp_state(db, bp_state):
    invalid_fields = []
    for key, champion in bp_state.items():
        if not champion:
            continue
        lane = BP_SLOT_LANES[key]
        tier = db.get("tiers", {}).get(lane, {}).get(champion)
        if tier and tier != "?":
            continue
        invalid_fields.append(
            {
                "field": key,
                "label": BP_SLOT_LABELS[key],
                "value": champion,
                "expected_lane": lane,
            }
        )
    return invalid_fields


def build_champion_list(db, lane):
    champions = []
    for name, tier in db["tiers"].get(lane, {}).items():
        if tier == "?":
            continue
        champion = enrich_champion(name, tier)
        stat = extract_stat(db.get("hero_stats", {}).get(lane, {}).get(name), legacy_games=0)
        champion["win_rate"] = round(stat["winrate"] * 100, 2) if stat["winrate"] else 0
        champion["games"] = int(stat["games"])
        champions.append(champion)
    return champions


@app.get("/api/health")
def health():
    db = get_db()
    return jsonify(
        {
            "ok": True,
            "service": "lol-botlane-bp",
            "data_meta": db.get("meta", {}),
        }
    )


@app.get("/")
def index():
    return render_template("index.html", trial_only=get_db().get("meta", {}).get("trial_only") is True)


@app.get("/api/champions")
def champions():
    db = get_db()
    return jsonify(
        {
            "ok": True,
            "data_meta": db.get("meta", {}),
            "bottom": build_champion_list(db, "bottom"),
            "support": build_champion_list(db, "support"),
        }
    )


@app.post("/api/recommend")
def recommend():
    db = get_db()
    payload = request.get_json(silent=True) or {}

    role = str(payload.get("role", "")).strip().lower()
    if role not in ("support", "adc"):
        return api_error("role 必须是 support 或 adc")

    raw_bp_state = payload.get("bp_state") or {}
    if not isinstance(raw_bp_state, dict):
        return api_error("bp_state 必须是对象")

    bp_state = new_bp_state()
    for key in VALID_KEYS:
        value = raw_bp_state.get(key)
        bp_state[key] = str(value).strip().lower() if value else None

    invalid_fields = validate_bp_state(db, bp_state)
    if invalid_fields:
        labels = [
            f"{item['label']}={item['value']}"
            for item in invalid_fields
        ]
        return api_error(
            "BP 槽位包含无效英雄或位置不匹配: " + "，".join(labels),
            invalid_fields=invalid_fields,
        )

    top_n = normalize_top_n(payload.get("top_n"))
    result = run_recommend(role, bp_state, db, top_n=top_n)
    enrich_recommendation_rows(result["results"])
    enrich_recommendation_rows(result.get("precise_results", []))
    result["bp_display"] = build_bp_display(result["bp_state"])
    result["summary"] = build_result_summary(result["results"])
    result["ok"] = True
    return jsonify(result)


@app.get("/api/counter/<champion>")
def counter(champion):
    db = get_db()
    top_n = normalize_top_n(request.args.get("top_n"), default=5)
    champion = champion.strip().lower()
    if not champion:
        return api_error("champion 不能为空")
    lane, error = query_lane(db, champion)
    if error is not None:
        return error

    return jsonify(
        {
            "ok": True,
            "lane": lane,
            "champion": champion,
            "data_meta": db.get("meta", {}),
            "adc": enrich_recommendation_rows(
                find_counter_picks(champion, "adc", db, top_n=top_n, enemy_lane=lane)
            ),
            "support": enrich_recommendation_rows(
                find_counter_picks(champion, "support", db, top_n=top_n, enemy_lane=lane)
            ),
        }
    )


@app.get("/api/synergy/<champion>")
def synergy(champion):
    db = get_db()
    top_n = normalize_top_n(request.args.get("top_n"), default=20)
    champion = champion.strip().lower()
    if not champion:
        return api_error("champion 不能为空")
    lane, error = query_lane(db, champion)
    if error is not None:
        return error

    rows = []
    partner_lane = "support" if lane == "bottom" else "bottom"
    for partner, raw_value in db["synergy_by_lane"][lane].get(champion, {}).items():
        tier = db["tiers"].get(partner_lane, {}).get(partner)
        if tier in (None, "?"):
            continue
        stat = extract_stat(raw_value, legacy_games=300)
        rows.append(
            {
                "name": partner,
                "tier": tier,
                "win_rate": round(stat["winrate"] * 100, 2) if stat["winrate"] else 0,
                "games": int(stat["games"]),
            }
        )
    rows.sort(key=lambda item: item["win_rate"], reverse=True)

    return jsonify(
        {
            "ok": True,
            "lane": lane,
            "champion": enrich_champion(champion),
            "data_meta": db.get("meta", {}),
            "results": enrich_recommendation_rows(rows[:top_n]),
        }
    )


@app.get("/api/matchup/<champion>")
def matchup(champion):
    db = get_db()
    top_n = normalize_top_n(request.args.get("top_n"), default=20)
    champion = champion.strip().lower()
    if not champion:
        return api_error("champion 不能为空")
    lane, error = query_lane(db, champion)
    if error is not None:
        return error

    data = db["counter_by_lane"][lane].get(champion, {})
    return jsonify(
        {
            "ok": True,
            "lane": lane,
            "champion": enrich_champion(champion),
            "data_meta": db.get("meta", {}),
            "vs_adc": build_score_rows(
                data.get("vs_adc", {}), db, lane="bottom", top_n=top_n
            ),
            "vs_support": build_score_rows(
                data.get("vs_sup", {}), db, lane="support", top_n=top_n
            ),
        }
    )


@app.get("/api/tier/<lane>")
def tier(lane):
    db = get_db()
    lane = lane.strip().lower()
    if lane == "adc":
        lane = "bottom"
    if lane not in ("bottom", "support"):
        return api_error("lane 必须是 bottom/adc 或 support")

    results = build_champion_list(db, lane)
    board = db.get('tier_board', {}).get(lane)
    if board is not None:
        for row in results:
            row.update(board[row['id']])
        results.sort(key=lambda row: row['rank'])
    else:
        for row in results:
            row['rank'] = None
        results.sort(key=lambda row: (-TIER_SCORES.get(row['tier'], 0), row['id']))

    return jsonify(
        {
            "ok": True,
            "lane": lane,
            "data_meta": db.get("meta", {}),
            "rank_source": "lolalytics" if board is not None else None,
            "results": results,
        }
    )


if __name__ == "__main__":
    get_db()
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8000"))
    app.run(host=host, port=port, debug=False, use_reloader=False)
