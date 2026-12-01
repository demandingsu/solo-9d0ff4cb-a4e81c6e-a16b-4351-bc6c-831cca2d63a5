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


# ---------------------------------------------------------------- 双标签页 / 身份与版本

def _ids(st, voice="A"):
    return [n["id"] for n in st["voices"][voice]["notes"]]


def test_split_then_stale_tab_edits_original_note_by_id(client):
    # 标签页 1、2 同时打开同一份谱
    create(client, lyrics="茉莉花",
           voiceA="C4:4 D4:4 E4:4 G4:4", voiceB="C3:4 G3:4 C3:4 G3:4")
    base = client.get("/api/state").get_json()["state"]
    sid = base["songId"]
    first_id = _ids(base)[0]  # 标签页 2 记住的目标音 ID

    # 标签页 1：把 #0 拆成两个同高音 → 序号整体后移，但旧目标音 ID 已失效
    r = client.post("/api/edit", json={
        "songId": sid, "baseVersion": base["version"],
        "voice": "A", "op": "split", "noteId": first_id, "offset": 2,
    })
    assert r.status_code == 200
    after_split = r.get_json()["state"]
    assert first_id not in _ids(after_split)
    assert len(_ids(after_split)) == 5
    assert r.get_json()["stale"] is False

    # 标签页 2：仍按原音符 ID 拆分（它现在"序号"是 0 的位置，但身份已不同）
    r = client.post("/api/edit", json={
        "songId": sid, "baseVersion": base["version"],
        "voice": "A", "op": "split", "noteId": first_id, "offset": 1,
    })
    body = r.get_json()
    assert r.status_code == 409 and "不存在" in body["error"]
    # 拒绝响应必须带当前谱面，供过期标签页直接渲染
    assert body["state"]["version"] == after_split["version"]
    # 谱面没有被二次修改
    assert client.get("/api/state").get_json()["state"] == after_split


def test_merge_by_id_survives_index_shift_in_other_tab(client):
    # 标签页 1 在前面拆了一音（序号 +1），标签页 2 合并原相邻两音：
    # 只要两音仍在且仍相邻，就按 ID 精确合并到原来的音
    create(client, lyrics="茉莉花",
           voiceA="C4:2 C4:2 D4:4 E4:4 G4:4",
           voiceB="C3:2 G3:2 C3:4 E3:4 G3:4")
    base = client.get("/api/state").get_json()["state"]
    sid = base["songId"]
    id0, id1 = _ids(base)[:2]

    # 标签页 1：拆末尾的 G4:4，不影响前两个 C4 的相邻关系
    last_id = _ids(base)[-1]
    r = client.post("/api/edit", json={
        "songId": sid, "baseVersion": base["version"],
        "voice": "A", "op": "split", "noteId": last_id, "offset": 2,
    })
    assert r.status_code == 200
    shifted = r.get_json()["state"]

    # 标签页 2：用旧版本号 + 两个原 ID 请求合并 → 成功，并标记 stale
    r = client.post("/api/edit", json={
        "songId": sid, "baseVersion": base["version"],
        "voice": "A", "op": "merge", "noteIds": [id0, id1],
    })
    body = r.get_json()
    assert r.status_code == 200 and body["stale"] is True
    notes = body["state"]["voices"]["A"]["notes"]
    assert [(n["pitch"], n["dur"]) for n in notes[:2]] == [("C4", 4), ("D4", 4)]
    assert id0 not in _ids(body["state"]) and id1 not in _ids(body["state"])
    # 锁定与对位仍在（重新对位基于最新谱面）
    assert len(body["state"]["alignment"]) == 3


def test_merge_rejected_when_pair_no_longer_adjacent(client):
    # 标签页 1 在两音之间拆出新音后，标签页 2 合并原两音：
    # 两个目标 ID 都还在，但中间被插入新音 → 不再相邻，拒绝
    create(client, lyrics="茉莉花",
           voiceA="C4:2 D4:4 E4:4 G4:4",
           voiceB="C3:2 G3:4 C3:4 G3:4")
    base = client.get("/api/state").get_json()["state"]
    sid = base["songId"]
    id_d, id_e = _ids(base)[1], _ids(base)[2]  # 相邻的 D4、E4

    # 标签页 1：拆 E4:4 → 2+2，新音插到 D4 与 E4 后半之间；D4 与 E4 前半 ID 都保留
    r = client.post("/api/edit", json={
        "songId": sid, "baseVersion": base["version"],
        "voice": "A", "op": "split", "noteId": id_e, "offset": 2,
    })
    assert r.status_code == 200
    split_state = r.get_json()["state"]
    assert id_d in _ids(split_state)      # D4 未受影响，ID 保留
    assert id_e not in _ids(split_state)  # E4 被拆，原 ID 失效

    # 标签页 2：原两 ID 的合并请求。E4 原 ID 已随拆分失效，先验证"不存在"分支；
    # 再用当前仍存在、但中间隔着新音的两个 ID 验证"不相邻"分支
    r = client.post("/api/edit", json={
        "songId": sid, "baseVersion": base["version"],
        "voice": "A", "op": "merge", "noteIds": [id_d, id_e],
    })
    assert r.status_code == 409 and "不存在" in r.get_json()["error"]

    cur_ids = _ids(split_state)
    i_d = cur_ids.index(id_d)
    across_left, across_right = cur_ids[i_d], cur_ids[i_d + 2]  # 中间 i_d+1 是拆出的新音
    r = client.post("/api/edit", json={
        "songId": sid, "baseVersion": split_state["version"],
        "voice": "A", "op": "merge", "noteIds": [across_left, across_right],
    })
    body = r.get_json()
    assert r.status_code == 409 and "不相邻" in body["error"]
    assert body["state"] is not None
    assert client.get("/api/state").get_json()["state"] == split_state


def test_re_entered_song_rejects_old_tab_even_if_notes_identical(client):
    # 重新录入一份音高时值完全相同的谱：音符 ID 与作品代号全部换新
    create(client, lyrics="你好", voiceA="C4:2 C4:2 E4:4", voiceB="C3:2 G3:2 C3:4")
    old = client.get("/api/state").get_json()["state"]
    old_sid, old_id = old["songId"], _ids(old)[0]

    create(client, lyrics="你好", voiceA="C4:2 C4:2 E4:4", voiceB="C3:2 G3:2 C3:4")
    new = client.get("/api/state").get_json()["state"]
    assert new["songId"] != old_sid
    assert [(n["pitch"], n["dur"]) for n in new["voices"]["A"]["notes"]] == \
           [(n["pitch"], n["dur"]) for n in old["voices"]["A"]["notes"]]
    assert old_id not in _ids(new)  # 哪怕音高时值一样，身份也不同

    # 旧标签页带着旧 songId + 旧 ID 改谱 → 拒绝并返回当前谱面
    r = client.post("/api/edit", json={
        "songId": old_sid, "baseVersion": old["version"],
        "voice": "A", "op": "split", "noteId": old_id, "offset": 1,
    })
    assert r.status_code == 409 and "重新录入" in r.get_json()["error"]
    assert r.get_json()["state"]["songId"] == new["songId"]
    # 旧标签页的锁定请求同样拒绝
    r = client.post("/api/lock", json={"songId": old_sid, "index": 0, "locked": True})
    assert r.status_code == 409 and "重新录入" in r.get_json()["error"]
    assert client.get("/api/state").get_json()["state"] == new


def test_failed_realign_keeps_voices_alignment_and_locks(client):
    # 排不出时：双声部、对位、锁定、版本全部保持试改前
    create(client, lyrics="茉莉花",
           voiceA="C4:2 C4:2 D4:4 E4:4 G4:4",
           voiceB="C3:2 G3:2 C3:4 E3:4 G3:4")
    client.post("/api/lock", json={"index": 1, "locked": True})
    before = client.get("/api/state").get_json()["state"]
    ids = _ids(before)
    r = client.post("/api/edit", json={
        "songId": before["songId"], "baseVersion": before["version"],
        "voice": "A", "op": "merge", "noteIds": [ids[0], ids[1]],
    })
    body = r.get_json()
    assert r.status_code == 409 and "保留原谱" in body["error"]
    assert body["state"] == before
    assert client.get("/api/state").get_json()["state"] == before


def test_version_increments_and_snapshot_carries_identity(client):
    r = create(client)
    st = r.get_json()["state"]
    assert st["version"] == 1 and len(st["songId"]) == 10
    assert all(n["id"] for n in st["voices"]["A"]["notes"])
    assert all(n["id"] for n in st["voices"]["B"]["notes"])
    sid = st["songId"]
    nid = _ids(st)[0]
    r = client.post("/api/edit", json={
        "songId": sid, "baseVersion": 1,
        "voice": "A", "op": "split", "noteId": nid, "offset": 1,
    })
    assert r.get_json()["state"]["version"] == 2
    r = client.post("/api/lock", json={"songId": sid, "index": 0, "locked": True})
    assert r.get_json()["state"]["version"] == 3
