"""唱词对位台 —— Flask 服务端。

单首作品、内存态；接口：
  GET  /                对位页
  GET  /api/state       当前完整状态
  POST /api/song        录入唱词与两段旋律，生成首次对位（新作品代号，旧请求全部失效）
  POST /api/lock        锁定/解锁某个字的起拍
  POST /api/edit        改谱（拆分/合并）并重新对位；排不出或请求基于过期谱面则拒绝
  POST /api/reset       清空

并发模型：单作品内存态，两个标签页看到的是同一份 STATE。
- 每个音符有稳定 ID（nid）：拆分/合并产生新 ID，旧 ID 不复用。
  因此"音高时值恰好相同"也不会把两个标签页里不同身份的音误当成同一个。
- 每次录入生成新的作品代号 songId；每次成功变更递增 version。
  改谱按音符 ID 定位，序号仅作无 ID 旧请求的兜底。
"""

from __future__ import annotations

import threading
import uuid

from flask import Flask, jsonify, render_template, request

from core import (
    EditConflict,
    ParseError,
    initial_alignment,
    merge_notes,
    merge_notes_by_id,
    onset_set,
    parse_melody,
    realign,
    shared_onsets,
    split_note,
    split_note_by_id,
    total_grids,
)

app = Flask(__name__)
_lock = threading.Lock()

# STATE: songId, version, lyrics=[str], voices={"A":[Note], "B":[Note]},
#        alignment=[int], locked=[bool]
STATE: dict | None = None


def _new_id() -> str:
    return uuid.uuid4().hex[:10]


def _with_ids(notes) -> list:
    for n in notes:
        n.nid = _new_id()
    return notes


def _snapshot() -> dict:
    assert STATE is not None
    a, b = STATE["voices"]["A"], STATE["voices"]["B"]
    shared = shared_onsets(a, b)
    return {
        "songId": STATE["songId"],
        "version": STATE["version"],
        "lyrics": STATE["lyrics"],
        "totalGrids": total_grids(a),
        "voices": {
            name: {
                "notes": [n.to_dict() for n in notes],
                "onsets": sorted(onset_set(notes)),
            }
            for name, notes in STATE["voices"].items()
        },
        "sharedOnsets": shared,
        "alignment": STATE["alignment"],
        "locked": STATE["locked"],
    }


def _err(status: int, message: str, state: dict | None = None):
    payload: dict = {"ok": False, "error": message}
    if state is not None:
        # 409 一律附上当前谱面，前端可直接刷新到最新状态
        payload["state"] = state
    return jsonify(payload), status


def _check_song_id(data: dict):
    """作品代号不匹配 = 作品已重新录入，旧标签页的任何修改都拒绝。返回错误响应或 None。"""
    sid = data.get("songId")
    if sid is not None and sid != STATE["songId"]:
        return _err(
            409,
            "作品已重新录入：你看到的是旧谱面，本次修改未执行。以下为当前谱面，请在最新谱面上重新操作。",
            _snapshot(),
        )
    return None


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/api/state")
def get_state():
    with _lock:
        if STATE is None:
            return jsonify({"ok": True, "empty": True})
        return jsonify({"ok": True, "empty": False, "state": _snapshot()})


@app.post("/api/song")
def create_song():
    global STATE
    data = request.get_json(force=True)
    lyrics = [ch for ch in (data.get("lyrics") or "") if not ch.isspace()]
    if not lyrics:
        return _err(400, "唱词为空")
    try:
        va = parse_melody(data.get("voiceA") or "")
        vb = parse_melody(data.get("voiceB") or "")
    except ParseError as e:
        return _err(400, str(e))
    if total_grids(va) != total_grids(vb):
        return _err(
            400,
            f"两段旋律须等长：高声部 {total_grids(va)} 格，低声部 {total_grids(vb)} 格",
        )
    shared = shared_onsets(va, vb)
    align = initial_alignment(len(lyrics), shared)
    if align is None:
        return _err(
            400,
            f"共有起拍只有 {len(shared)} 个，少于唱词字数 {len(lyrics)}，无法逐字落拍",
        )
    with _lock:
        # 重新录入 = 全新作品：新 songId、全新音符 ID、版本归零，旧标签页请求自此全部失效
        STATE = {
            "songId": _new_id(),
            "version": 1,
            "lyrics": lyrics,
            "voices": {"A": _with_ids(va), "B": _with_ids(vb)},
            "alignment": align,
            "locked": [False] * len(lyrics),
        }
        return jsonify({"ok": True, "state": _snapshot()})


@app.post("/api/lock")
def toggle_lock():
    data = request.get_json(force=True)
    with _lock:
        if STATE is None:
            return _err(409, "尚未录入作品")
        sid_err = _check_song_id(data)
        if sid_err is not None:
            return sid_err
        idx = data.get("index")
        if not isinstance(idx, int) or not 0 <= idx < len(STATE["lyrics"]):
            return _err(400, "字序号无效")
        STATE["locked"][idx] = bool(data.get("locked"))
        STATE["version"] += 1
        return jsonify({"ok": True, "state": _snapshot()})


@app.post("/api/edit")
def edit():
    data = request.get_json(force=True)
    with _lock:
        if STATE is None:
            return _err(409, "尚未录入作品")
        sid_err = _check_song_id(data)
        if sid_err is not None:
            return sid_err

        voice = data.get("voice")
        if voice not in ("A", "B"):
            return _err(400, "声部须为 A（高）或 B（低）")
        op = data.get("op")
        notes = STATE["voices"][voice]
        base_version = data.get("baseVersion")
        stale = isinstance(base_version, int) and base_version != STATE["version"]

        try:
            if op == "split":
                offset = data.get("offset")
                if not isinstance(offset, int):
                    return _err(400, "拆分点（格）须为整数")
                nid = data.get("noteId")
                if isinstance(nid, str) and nid:
                    # 主路径：按稳定 ID 定位，序号已变也不影响
                    new_notes = split_note_by_id(
                        notes, nid, offset, (_new_id(), _new_id())
                    )
                else:
                    # 兼容无 ID 的旧请求：仅按序号
                    idx = data.get("index")
                    if not isinstance(idx, int):
                        return _err(400, "音符序号无效")
                    new_notes = split_note(notes, idx, offset, (_new_id(), _new_id()))
            elif op == "merge":
                ids = data.get("noteIds")
                if isinstance(ids, list) and len(ids) == 2 and all(isinstance(x, str) for x in ids):
                    # 主路径：按两个稳定 ID 定位，并校验仍相邻
                    if ids[0] == ids[1]:
                        return _err(400, "合并需要两个不同的音符")
                    new_notes = merge_notes_by_id(notes, ids[0], ids[1], _new_id())
                else:
                    # 兼容无 ID 的旧请求：仅按序号
                    idx = data.get("index")
                    if not isinstance(idx, int):
                        return _err(400, "音符序号无效")
                    new_notes = merge_notes(notes, idx, _new_id())
            else:
                return _err(400, "未知操作，须为 split 或 merge")
        except EditConflict as e:
            # 目标音已被拆/合、合并两音不再相邻：拒绝并返回当前谱面
            return _err(409, f"本次改谱基于过期谱面，已拒绝。原因：{e}", _snapshot())
        except ParseError as e:
            return _err(400, str(e))

        other = STATE["voices"]["B" if voice == "A" else "A"]
        shared = shared_onsets(new_notes, other)
        new_align, reason, moved = realign(
            STATE["lyrics"], STATE["alignment"], STATE["locked"], shared
        )
        if new_align is None:
            # 排不出：两声部原谱、对位与锁定一律保留，只回原因并附当前谱面
            return _err(
                409,
                f"改谱后无法重新对位，已保留原谱与原对位。原因：{reason}",
                _snapshot(),
            )

        STATE["voices"][voice] = new_notes
        STATE["alignment"] = new_align
        STATE["version"] += 1
        return jsonify({"ok": True, "moved": moved, "stale": stale, "state": _snapshot()})


@app.post("/api/reset")
def reset():
    global STATE
    with _lock:
        STATE = None
    return jsonify({"ok": True})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
