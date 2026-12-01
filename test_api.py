#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
基础 API 回归测试。

运行:
  python3 test_api.py
"""

from app import app, get_db


def assert_ok(response, path):
    assert response.status_code == 200, f"{path} status={response.status_code}"
    data = response.get_json()
    assert data and data.get("ok") is True, f"{path} returned not ok: {data}"
    return data


def assert_bad_request(response, path):
    assert response.status_code == 400, f"{path} status={response.status_code}"
    data = response.get_json()
    assert data and data.get("ok") is False, f"{path} returned not error: {data}"
    return data


def test_health(client):
    data = assert_ok(client.get("/api/health"), "/api/health")
    assert data["service"] == "lol-botlane-bp"
    assert "update_time" in data["data_meta"]


def test_champions(client):
    data = assert_ok(client.get("/api/champions"), "/api/champions")
    assert data["bottom"], "bottom champion list is empty"
    assert data["support"], "support champion list is empty"
    assert all(champion["tier"] != "?" for champion in data["bottom"])
    assert any("日女" in champion["search_text"] for champion in data["support"])


def test_recommend(client):
    payload = {
        "role": "support",
        "top_n": 5,
        "bp_state": {
            "ally_ad": "lucian",
            "ally_sup": None,
            "enemy_ad": "jinx",
            "enemy_sup": "leona",
        },
    }
    data = assert_ok(client.post("/api/recommend", json=payload), "/api/recommend")
    assert data["state"] == "S8"
    assert data["state_info"]["label"] == "下路信息完整"
    assert len(data["results"]) == 5
    assert len(data["precise_results"]) == 7
    names = {row["name"] for row in data["results"]}
    assert not names.intersection({"lucian", "jinx", "leona"})
    first = data["results"][0]
    for key in ["display_name", "avatar", "evidence_label", "confidence_label"]:
        assert key in first, f"missing {key}"
    for key in [
        "final_rating",
        "display_winrate",
        "base_rating",
        "synergy_bonus",
        "counter_bonus",
        "duo_games",
        "matchup_games",
        "explanation",
    ]:
        assert key in first, f"missing {key}"
    precise = data["precise_results"][0]
    for key in [
        "precision_score",
        "precision_tags",
        "coach_summary",
        "coach_playstyle",
        "coach_risks",
        "precision_detail",
        "precision_tag_groups",
    ]:
        assert key in precise, f"missing precise {key}"
    assert {"combo", "hero", "data"}.issubset(precise["precision_tag_groups"])
    assert "timeline" in precise["precision_detail"]


def test_recommend_rejects_invalid_bp_champions(client):
    payload = {
        "role": "support",
        "top_n": 5,
        "bp_state": {
            "ally_ad": "notachamp",
            "enemy_ad": "jinx",
        },
    }
    data = assert_bad_request(
        client.post("/api/recommend", json=payload),
        "/api/recommend invalid champion",
    )
    assert "invalid_fields" in data
    assert data["invalid_fields"][0]["field"] == "ally_ad"


def test_recommend_rejects_wrong_lane_champions(client):
    payload = {
        "role": "support",
        "top_n": 5,
        "bp_state": {
            "ally_ad": "leona",
            "enemy_ad": "jinx",
        },
    }
    data = assert_bad_request(
        client.post("/api/recommend", json=payload),
        "/api/recommend wrong lane champion",
    )
    assert data["invalid_fields"][0]["field"] == "ally_ad"


def test_side_features(client):
    assert_ok(client.get("/api/synergy/jinx?top_n=3&lane=bottom"), "/api/synergy/jinx")
    assert_ok(client.get("/api/counter/jinx?top_n=3&lane=bottom"), "/api/counter/jinx")
    for lane in ('bottom', 'support'):
        path = f'/api/tier/{lane}'
        payload = assert_ok(client.get(path), path)
        rows = payload['results']
        assert rows, 'tier results are empty'
        board = get_db().get('tier_board', {}).get(lane)
        if board is None:
            assert payload['rank_source'] is None and all(row['rank'] is None for row in rows)
        else:
            assert payload['rank_source'] == 'lolalytics'
            assert [row['id'] for row in rows] == sorted(board, key=lambda name: board[name]['rank'])
            for row in rows:
                assert {key: row[key] for key in ('rank', 'win_rate', 'games')} == board[row['id']]


def main():
    client = app.test_client()
    test_health(client)
    test_champions(client)
    test_recommend(client)
    test_recommend_rejects_invalid_bp_champions(client)
    test_recommend_rejects_wrong_lane_champions(client)
    test_side_features(client)
    print("OK: API smoke tests passed")


if __name__ == "__main__":
    main()
