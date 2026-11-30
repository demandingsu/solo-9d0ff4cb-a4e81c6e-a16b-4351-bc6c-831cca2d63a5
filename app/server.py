"""唱词对位台 —— Flask 服务端。

单首作品、内存态；接口：
  GET  /                对位页
  GET  /api/state       当前完整状态
  POST /api/song        录入唱词与两段旋律，生成首次对位
  POST /api/lock        锁定/解锁某个字的起拍
  POST /api/edit        改谱（拆分/合并）并重新对位；排不出则保留原谱原对位
  POST /api/reset       清空
"""

from __future__ import annotations

import threading

from flask import Flask, jsonify, render_template, request

from core import (
    ParseError,
    initial_alignment,
    merge_notes,
    onset_set,
    parse_melody,
    realign,
    shared_onsets,
    split_note,
    total_grids,
)

app = Flask(__name__)
_lock = threading.Lock()

# STATE: lyrics=[str], voices={"A":[Note], "B":[Note]}, alignment=[int], locked=[bool]
STATE: dict | None = None


def _snapshot() -> dict:
    assert STATE is not None
    a, b = STATE["voices"]["A"], STATE["voices"]["B"]
    shared = shared_onsets(a, b)
    return {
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


def _err(status: int, message: str):
    return jsonify({"ok": False, "error": message}), status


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
        STATE = {
            "lyrics": lyrics,
            "voices": {"A": va, "B": vb},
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
        idx = data.get("index")
        if not isinstance(idx, int) or not 0 <= idx < len(STATE["lyrics"]):
            return _err(400, "字序号无效")
        STATE["locked"][idx] = bool(data.get("locked"))
        return jsonify({"ok": True, "state": _snapshot()})


@app.post("/api/edit")
def edit():
    data = request.get_json(force=True)
    with _lock:
        if STATE is None:
            return _err(409, "尚未录入作品")
        voice = data.get("voice")
        if voice not in ("A", "B"):
            return _err(400, "声部须为 A（高）或 B（低）")
        op = data.get("op")
        idx = data.get("index")
        if not isinstance(idx, int):
            return _err(400, "音符序号无效")
        notes = STATE["voices"][voice]
        try:
            if op == "split":
                offset = data.get("offset")
                if not isinstance(offset, int):
                    return _err(400, "拆分点（格）须为整数")
                new_notes = split_note(notes, idx, offset)
            elif op == "merge":
                new_notes = merge_notes(notes, idx)
            else:
                return _err(400, "未知操作，须为 split 或 merge")
        except ParseError as e:
            return _err(400, str(e))

        shared = shared_onsets(new_notes, STATE["voices"]["B" if voice == "A" else "A"])
        new_align, reason, moved = realign(
            STATE["lyrics"], STATE["alignment"], STATE["locked"], shared
        )
        if new_align is None:
            # 排不出：两声部原谱与对位一律保留，只回原因
            return _err(409, f"改谱后无法重新对位，已保留原谱与原对位。原因：{reason}")

        STATE["voices"][voice] = new_notes
        STATE["alignment"] = new_align
        return jsonify({"ok": True, "moved": moved, "state": _snapshot()})


@app.post("/api/reset")
def reset():
    global STATE
    with _lock:
        STATE = None
    return jsonify({"ok": True})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
