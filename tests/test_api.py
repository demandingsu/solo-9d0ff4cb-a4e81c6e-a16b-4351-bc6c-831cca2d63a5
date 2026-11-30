"""Flask 接口自测：录入、锁定、改谱重对位、失败保留原谱。"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))

import server


@pytest.fixture()
def client():
    server.STATE = None
    server.app.config["TESTING"] = True
    with server.app.test_client() as c:
        yield c


def create(client, **kw):
    payload = {
        "lyrics": "茉莉花开的时节",
        "voiceA": "C4:2 D4:2 E4:2 C4:2 G4:2 A4:2 E4:2 G4:2",
        "voiceB": "C3:2 E3:2 G3:2 C3:2 E3:2 G3:2 C3:2 G3:2",
    }
    payload.update(kw)
    return client.post("/api/song", json=payload)


def test_create_and_initial_alignment(client):
    r = create(client)
    assert r.status_code == 200
    st = r.get_json()["state"]
    assert st["totalGrids"] == 16
    assert st["sharedOnsets"] == [0, 2, 4, 6, 8, 10, 12, 14]
    assert st["alignment"] == [0, 2, 4, 6, 8, 10, 12]  # 7 字取前 7 个共有起拍


def test_create_rejects_unequal_voices(client):
    r = create(client, voiceB="C3:4 E3:4")
    assert r.status_code == 400 and "等长" in r.get_json()["error"]


def test_create_rejects_too_few_shared_onsets(client):
    r = create(client, lyrics="太多字了装不下", voiceA="C4:8", voiceB="C3:8")
    assert r.status_code == 400 and "少于唱词字数" in r.get_json()["error"]


def test_full_edit_flow(client):
    # 7 个字，4 个共有起拍不够 → 用更短的词
    r = create(client, lyrics="茉莉花", voiceA="C4:4 D4:4 E4:4 G4:4",
               voiceB="C3:4 G3:4 C3:4 G3:4")
    assert r.status_code == 200
    st = r.get_json()["state"]
    assert st["alignment"] == [0, 4, 8]       # 共有起拍 [0,4,8,12]

    # 锁定第 2 字「莉」在第 4 格
    r = client.post("/api/lock", json={"index": 1, "locked": True})
    assert r.get_json()["state"]["locked"] == [False, True, False]

    # 拆分高声部第 0 音 C4:4 → 2+2，新增第 2 格起拍；锁定字不动，总挪动 0
    r = client.post("/api/edit", json={"voice": "A", "op": "split", "index": 0, "offset": 2})
    body = r.get_json()
    assert r.status_code == 200 and body["moved"] == 0
    assert body["state"]["alignment"] == [0, 4, 8]
    assert [n["dur"] for n in body["state"]["voices"]["A"]["notes"]] == [2, 2, 4, 4, 4]

    # 合并高声部第 1、2 音（C4 + D4 不同高）→ 400
    r = client.post("/api/edit", json={"voice": "A", "op": "merge", "index": 1})
    assert r.status_code == 400 and "同高" in r.get_json()["error"]


def test_failed_edit_keeps_original(client):
    create(client, lyrics="茉莉花", voiceA="C4:2 C4:2 D4:4 E4:4 G4:4",
           voiceB="C3:2 G3:2 C3:4 E3:4 G3:4")
    # 锁定第 2 字在第 2 格，再合并 A 的前两个 C4 → 第 2 格起拍消失 → 409
    client.post("/api/lock", json={"index": 1, "locked": True})
    before = client.get("/api/state").get_json()["state"]
    assert before["alignment"] == [0, 2, 4]
    r = client.post("/api/edit", json={"voice": "A", "op": "merge", "index": 0})
    assert r.status_code == 409
    assert "保留原谱" in r.get_json()["error"]
    after = client.get("/api/state").get_json()["state"]
    assert after == before                     # 原谱与对位原封不动


def test_merge_forces_minimal_movement(client):
    create(client, lyrics="你好", voiceA="C4:2 C4:2 E4:4", voiceB="C3:2 G3:2 C3:4")
    r = client.post("/api/edit", json={"voice": "A", "op": "merge", "index": 0})
    body = r.get_json()
    assert r.status_code == 200
    assert body["state"]["alignment"] == [0, 4]  # 第2字 2→4
    assert body["moved"] == 2


def test_edit_requires_song(client):
    r = client.post("/api/edit", json={"voice": "A", "op": "merge", "index": 0})
    assert r.status_code == 409
