"""核心逻辑自测：解析、改谱、对位最优性（与暴力枚举对照）、锁定与失败回退。"""

import itertools
import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))

from core import (
    EditConflict,
    ParseError,
    initial_alignment,
    merge_notes,
    merge_notes_by_id,
    note_index,
    adjacent_pair_index,
    onset_set,
    parse_melody,
    parse_pitch,
    realign,
    shared_onsets,
    split_note,
    split_note_by_id,
    total_grids,
)


def mel(text):
    return parse_melody(text)


# ---------------------------------------------------------------- 解析

def test_parse_pitch_forms():
    assert parse_pitch("C4") == (60, "C4")
    assert parse_pitch("c4") == (60, "C4")
    assert parse_pitch("F#3") == (54, "F#3")
    assert parse_pitch("Bb3") == (58, "A#3")  # 等音规范为升号名
    assert parse_pitch("60") == (60, "C4")    # MIDI 整数
    with pytest.raises(ParseError):
        parse_pitch("H2")
    with pytest.raises(ParseError):
        parse_pitch("C")


def test_parse_melody_and_errors():
    ns = mel("C4:2, D4:2\nE4:4")
    assert [(n.pitch, n.dur) for n in ns] == [("C4", 2), ("D4", 2), ("E4", 4)]
    assert total_grids(ns) == 8
    with pytest.raises(ParseError):
        mel("C4")          # 缺时值
    with pytest.raises(ParseError):
        mel("C4:0")        # 时值非正
    with pytest.raises(ParseError):
        mel("")            # 空旋律


def test_onsets_and_shared():
    a = mel("C4:2 D4:2 E4:4")   # 起拍 {0,2,4}
    b = mel("C3:4 G3:4")        # 起拍 {0,4}
    assert onset_set(a) == {0, 2, 4}
    assert shared_onsets(a, b) == [0, 4]


# ---------------------------------------------------------------- 改谱

def test_split_keeps_total_and_pitch():
    ns = mel("C4:4 D4:4")
    out = split_note(ns, 0, 3)
    assert [(n.pitch, n.dur) for n in out] == [("C4", 3), ("C4", 1), ("D4", 4)]
    assert total_grids(out) == total_grids(ns)
    assert onset_set(out) == {0, 3, 4}
    with pytest.raises(ParseError):
        split_note(ns, 0, 0)
    with pytest.raises(ParseError):
        split_note(ns, 0, 4)
    with pytest.raises(ParseError):
        split_note(ns, 5, 1)


def test_merge_requires_same_pitch():
    ns = mel("C4:2 C4:2 D4:4")
    out = merge_notes(ns, 0)
    assert [(n.pitch, n.dur) for n in out] == [("C4", 4), ("D4", 4)]
    assert total_grids(out) == total_grids(ns)
    with pytest.raises(ParseError):
        merge_notes(ns, 1)   # C4 与 D4 不同高
    with pytest.raises(ParseError):
        merge_notes(ns, 2)   # 无后继


# ---------------------------------------------------------------- 音符身份

def _ids(notes):
    return [n.nid for n in notes]


def test_split_retires_old_id_and_mints_two_new():
    ns = mel("C4:4 D4:4")
    for i, n in enumerate(ns):
        n.nid = f"n{i}"
    out = split_note_by_id(ns, "n0", 2, ("s1", "s2"))
    assert _ids(out) == ["s1", "s2", "n1"]
    assert note_index(out, "s2") == 1
    # 旧 ID 已失效：哪怕新音音高时值恰好相同，也找不到
    with pytest.raises(EditConflict):
        note_index(out, "n0")


def test_merge_retires_both_ids_and_mints_one_new():
    ns = mel("C4:2 C4:2 D4:4")
    for i, n in enumerate(ns):
        n.nid = f"n{i}"
    out = merge_notes_by_id(ns, "n0", "n1", "m1")
    assert _ids(out) == ["m1", "n2"]
    with pytest.raises(EditConflict):
        note_index(out, "n0")
    with pytest.raises(EditConflict):
        note_index(out, "n1")
    # 顺序不限
    out2 = merge_notes_by_id(ns, "n1", "n0", "m2")
    assert _ids(out2) == ["m2", "n2"]


def test_split_by_unknown_id_conflicts_but_bad_offset_is_parse_error():
    ns = mel("C4:4")
    ns[0].nid = "x"
    with pytest.raises(EditConflict):
        split_note_by_id(ns, "gone", 1, ("a", "b"))
    with pytest.raises(ParseError):
        split_note_by_id(ns, "x", 4, ("a", "b"))  # ID 有效但拆分点非法


def test_merge_unknown_or_non_adjacent_ids_conflict():
    ns = mel("C4:2 D4:2 E4:2")
    for i, n in enumerate(ns):
        n.nid = f"n{i}"
    with pytest.raises(EditConflict):
        merge_notes_by_id(ns, "n0", "ghost", "m")  # 目标已不存在
    with pytest.raises(EditConflict):
        merge_notes_by_id(ns, "n0", "n2", "m")     # 存在但不相邻
    assert adjacent_pair_index(ns, "n1", "n2") == 1
    # 不同高仍是请求本身非法 → ParseError（400），不是过期冲突（409）
    with pytest.raises(ParseError):
        merge_notes_by_id(ns, "n0", "n1", "m")


# ---------------------------------------------------------------- 对位

def brute_force(n, old, locked, shared):
    """暴力枚举所有合法对位，返回最小总挪动（不可行为 None）。"""
    best = None
    for combo in itertools.combinations(shared, n):
        if any(locked[i] and combo[i] != old[i] for i in range(n)):
            continue
        cost = sum(abs(combo[i] - old[i]) for i in range(n))
        best = cost if best is None else min(best, cost)
    return best


def test_initial_alignment():
    assert initial_alignment(2, [0, 4, 8]) == [0, 4]
    assert initial_alignment(4, [0, 4, 8]) is None


def test_realign_minimal_movement_after_merge():
    # 两声部起拍都是 {0,2,4}；合并 A 前两个 C4 后，第 2 格不再是共有起拍
    a = mel("C4:2 C4:2 E4:4")
    b = mel("C3:2 G3:2 C3:4")
    lyrics = list("你好")
    old = initial_alignment(2, shared_onsets(a, b))   # [0, 2]
    locked = [False, False]
    a2 = merge_notes(a, 0)                            # A 起拍 {0,4}
    pos, reason, moved = realign(lyrics, old, locked, shared_onsets(a2, b))
    assert reason is None
    assert pos == [0, 4]                              # 第2字 2→4，共挪 2 格（最少）
    assert moved == 2


def test_realign_keeps_still_words_when_split_adds_onset():
    # 拆分只新增起拍，原有共有起拍都在：最优是不动任何字
    a = mel("C4:4 E4:4")
    b = mel("C3:2 G3:2 C3:4")
    lyrics = list("你好")
    old = initial_alignment(2, shared_onsets(a, b))   # [0, 4]
    a2 = split_note(a, 0, 2)
    pos, reason, moved = realign(lyrics, old, [False, False], shared_onsets(a2, b))
    assert reason is None and pos == [0, 4] and moved == 0


def test_realign_respects_lock_even_if_suboptimal():
    lyrics = list("三个字")
    old = [0, 4, 8]
    locked = [False, True, False]             # 「个」锁在第 4 格
    shared = [0, 2, 4, 6, 8]
    pos, reason, moved = realign(lyrics, old, locked, shared)
    assert reason is None and pos[1] == 4     # 锁定字不动
    assert moved == sum(abs(pos[i] - old[i]) for i in range(3))


def test_realign_fails_when_locked_onset_vanishes():
    # 合并 A 的两个 C4，第 2 格起拍消失；锁在第 2 格的字排不出
    a = mel("C4:2 C4:2 E4:4")
    b = mel("C3:2 G3:2 C3:4")
    lyrics = list("甲乙")
    old = initial_alignment(2, shared_onsets(a, b))   # [0, 2]
    locked = [False, True]
    a2 = merge_notes(a, 0)                            # A 起拍 {0,4}
    pos, reason, moved = realign(lyrics, old, locked, shared_onsets(a2, b))
    assert pos is None
    assert "乙" in reason and "第 2 格" in reason


def test_realign_fails_when_not_enough_shared():
    lyrics = list("甲乙丙丁")
    old = [0, 2, 4, 6]
    locked = [False] * 4
    pos, reason, _ = realign(lyrics, old, locked, [0, 4, 8])
    assert pos is None and "少于唱词字数" in reason


def test_realign_fails_when_segment_too_tight():
    # 改谱删掉了中间起拍：首尾锁定不动，中间两字只剩 1 个共有起拍
    lyrics = list("甲乙丙丁")
    old = [0, 4, 6, 12]                       # 改谱前的对位
    locked = [True, False, False, True]       # 首尾锁定
    pos, reason, _ = realign(lyrics, old, locked, [0, 4, 12, 14])
    assert pos is None and "之间" in reason


def test_realign_matches_brute_force_random():
    rng = random.Random(20261130)
    for _ in range(400):
        m = rng.randint(2, 8)
        shared = sorted(rng.sample(range(0, 24), m))
        n = rng.randint(1, m)
        old = sorted(rng.sample(shared, n))
        locked = [rng.random() < 0.4 for _ in range(n)]
        lyrics = [str(i) for i in range(n)]
        pos, reason, moved = realign(lyrics, old, locked, shared)
        best = brute_force(n, old, locked, shared)
        if best is None:
            assert pos is None, f"应不可行: {old=} {locked=} {shared=}"
        else:
            assert pos is not None, f"应可行: {old=} {locked=} {shared=} {reason=}"
            assert moved == best, f"非最优: {pos=} {moved=} {best=}"
            for i in range(n):  # 锁定字必须留在原格
                assert not locked[i] or pos[i] == old[i]
            assert list(pos) == sorted(pos) and len(set(pos)) == n
