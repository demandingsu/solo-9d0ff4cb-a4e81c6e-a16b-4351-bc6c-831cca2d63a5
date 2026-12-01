"""唱词对位核心逻辑（纯函数，不依赖 Flask）。

约定：
- 时间以"格"为单位，每半拍一格，格号为非负整数。
- 旋律 = 音符列表，音符 = (音高, 时值格数)。两段旋律总格数必须相等。
- 音符起点（起拍）= 该音符第一格的格号；0 永远是起拍。
- 共有起拍 = 高低声部起拍集合的交集（升序）。
- 对位 = 按词序把每个字分配到不同的共有起拍上（严格递增）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

INF = float("inf")

# ---------------------------------------------------------------- 音高解析

_SEMITONE = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
_PITCH_RE = re.compile(r"^([A-Ga-g])([#bB]?)(-?\d{1,2})$")
_MIDI_RE = re.compile(r"^\d{1,3}$")
_SHARP_NAME = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]


class ParseError(ValueError):
    """输入解析错误，消息面向用户。"""


def parse_pitch(token: str) -> tuple[int, str]:
    """把 'C4' / 'F#3' / 'Bb5' / MIDI 整数 解析为 (midi, 规范名)。"""
    token = token.strip()
    if _MIDI_RE.match(token):
        midi = int(token)
        if not 0 <= midi <= 127:
            raise ParseError(f"MIDI 音高超出范围: {token}")
        return midi, f"{_SHARP_NAME[midi % 12]}{midi // 12 - 1}"
    m = _PITCH_RE.match(token)
    if not m:
        raise ParseError(f"无法识别的音高: {token!r}（应如 C4、F#3、Bb5 或 MIDI 整数）")
    name, acc, octave = m.group(1).upper(), m.group(2), int(m.group(3))
    semi = _SEMITONE[name] + (1 if acc == "#" else -1 if acc in ("b", "B") else 0)
    midi = (octave + 1) * 12 + semi
    if not 0 <= midi <= 127:
        raise ParseError(f"音高超出范围: {token}")
    return midi, f"{_SHARP_NAME[midi % 12]}{midi // 12 - 1}"


class EditConflict(Exception):
    """改谱请求基于过期谱面：目标音符已被拆分/合并、合并两音不再相邻等。

    与 ParseError 区分：ParseError = 请求本身不合法（400）；
    EditConflict = 请求在当前谱面上落不下去（409），调用方应展示当前谱面。
    """


@dataclass
class Note:
    midi: int
    pitch: str  # 规范音高名，用于展示
    dur: int    # 时值（格）
    nid: str = ""  # 稳定身份：拆分/合并产生的是新 ID，旧 ID 不会被复用

    def to_dict(self) -> dict:
        return {"id": self.nid, "midi": self.midi, "pitch": self.pitch, "dur": self.dur}


def parse_melody(text: str) -> list[Note]:
    """解析 'C4:2, D4:2 E4:4' 形式的旋律。分隔符：逗号/空白/换行。"""
    tokens = [t for t in re.split(r"[\s,，]+", text.strip()) if t]
    if not tokens:
        raise ParseError("旋律为空")
    notes: list[Note] = []
    for tok in tokens:
        if ":" not in tok:
            raise ParseError(f"音符缺少时值: {tok!r}（格式 音高:格数，如 C4:2）")
        p, d = tok.rsplit(":", 1)
        midi, name = parse_pitch(p)
        if not d.isdigit() or int(d) <= 0:
            raise ParseError(f"时值必须为正整数格: {tok!r}")
        notes.append(Note(midi, name, int(d)))
    return notes


def total_grids(notes: list[Note]) -> int:
    return sum(n.dur for n in notes)


def onset_set(notes: list[Note]) -> set[int]:
    """该声部所有音符起点格号（含 0，不含总时长）。"""
    out, acc = {0}, 0
    for n in notes[:-1]:
        acc += n.dur
        out.add(acc)
    return out


def shared_onsets(a: list[Note], b: list[Note]) -> list[int]:
    return sorted(onset_set(a) & onset_set(b))


# ---------------------------------------------------------------- 改谱操作

def note_index(notes: list[Note], nid: str) -> int:
    """按稳定 ID 找当前序号；找不到抛 EditConflict。"""
    for i, n in enumerate(notes):
        if n.nid == nid:
            return i
    raise EditConflict(f"目标音符 {nid} 在当前谱面上不存在——它可能已被拆分或合并，或作品已重新录入")


def adjacent_pair_index(notes: list[Note], id_a: str, id_b: str) -> int:
    """确认两个音符 ID 仍相邻（顺序不限），返回前者的当前序号；否则抛 EditConflict。"""
    ia = note_index(notes, id_a)
    ib = note_index(notes, id_b)
    if abs(ia - ib) != 1:
        raise EditConflict(
            f"要合并的两个音符（{id_a}、{id_b}）在当前谱面上已不相邻，"
            "中间的拆分/合并改变了音符排列，本次合并被拒绝"
        )
    return min(ia, ib)


def split_note(
    notes: list[Note], index: int, offset: int, new_ids: tuple[str, str] | None = None
) -> list[Note]:
    """把第 index 个音符在 offset 格处拆成两个同高音符。总时长不变。

    拆出的两个音符都是新身份（new_ids），原音符 ID 随之失效。
    """
    if not 0 <= index < len(notes):
        raise ParseError(f"音符序号越界: {index}（共 {len(notes)} 个音符）")
    n = notes[index]
    if not 1 <= offset <= n.dur - 1:
        raise ParseError(
            f"拆分点须在开音符后 1~{n.dur - 1} 格内（该音 {n.dur} 格），收到 {offset}"
        )
    id1, id2 = new_ids if new_ids is not None else ("", "")
    part = Note(n.midi, n.pitch, offset, id1)
    rest = Note(n.midi, n.pitch, n.dur - offset, id2)
    return notes[:index] + [part, rest] + notes[index + 1:]


def split_note_by_id(notes: list[Note], nid: str, offset: int, new_ids: tuple[str, str]) -> list[Note]:
    """按稳定 ID 拆分；ID 不存在抛 EditConflict，拆分点非法仍抛 ParseError。"""
    return split_note(notes, note_index(notes, nid), offset, new_ids)


def merge_notes(notes: list[Note], index: int, new_id: str = "") -> list[Note]:
    """合并第 index 与 index+1 个音符，要求同高。总时长不变。

    合并出的音符是新身份（new_id），被并两音的 ID 随之失效。
    """
    if not 0 <= index < len(notes) - 1:
        raise ParseError(f"无法合并: 序号 {index} 没有后继音符（共 {len(notes)} 个）")
    a, b = notes[index], notes[index + 1]
    if a.midi != b.midi:
        raise ParseError(f"只能合并相邻同高音符: 第{index}个为 {a.pitch}，第{index+1}个为 {b.pitch}")
    return notes[:index] + [Note(a.midi, a.pitch, a.dur + b.dur, new_id)] + notes[index + 2:]


def merge_notes_by_id(notes: list[Note], id_a: str, id_b: str, new_id: str) -> list[Note]:
    """按两个稳定 ID 合并；缺失/不相邻抛 EditConflict，不同高仍抛 ParseError。"""
    index = adjacent_pair_index(notes, id_a, id_b)
    return merge_notes(notes, index, new_id)


# ---------------------------------------------------------------- 对位

def initial_alignment(n_chars: int, shared: list[int]) -> list[int] | None:
    """首次对位：按词序取前 n 个共有起拍。"""
    if len(shared) < n_chars:
        return None
    return list(shared[:n_chars])


def _feasibility_reason(
    n_chars: int,
    lyrics: list[str],
    old: list[int],
    locked: list[bool],
    shared: list[int],
) -> str | None:
    """返回 None 表示可排；否则返回中文原因。"""
    if len(shared) < n_chars:
        return f"共有起拍只剩 {len(shared)} 个，少于唱词字数 {n_chars}，无法逐字落拍"
    sset = set(shared)
    anchors = [(i, old[i]) for i in range(n_chars) if locked[i]]
    for i, pos in anchors:
        if pos not in sset:
            return (
                f"第 {i + 1} 字「{lyrics[i]}」锁定的起拍第 {pos} 格 "
                f"已因改谱不再是两声部共有起拍"
            )
    # 逐段检查锁定锚点之间（含首尾之外）是否有足够的共有起拍
    bounds = [(-1, -1)] + anchors + [(n_chars, INF)]
    for (ci, pi), (cj, pj) in zip(bounds, bounds[1:]):
        need = cj - ci - 1
        avail = sum(1 for s in shared if pi < s < pj)
        if avail < need:
            lo = f"第 {ci + 1} 字「{lyrics[ci]}」(第{pi}格)" if ci >= 0 else "开头"
            hi = f"第 {cj + 1} 字「{lyrics[cj]}」(第{pj}格)" if cj < n_chars else "结尾"
            return f"{lo} 与 {hi} 之间需安排 {need} 个字，但只有 {avail} 个共有起拍"
    return None


def realign(
    lyrics: list[str],
    old: list[int],
    locked: list[bool],
    shared: list[int],
) -> tuple[list[int] | None, str | None, int]:
    """改谱后重新对位。

    约束：字序严格递增落在共有起拍上；锁定字留在原格。
    目标：所有字相对改谱前挪动的总格数最小。
    返回 (新对位或 None, 失败原因或 None, 总挪动格数)。
    """
    n, m = len(lyrics), len(shared)
    reason = _feasibility_reason(n, lyrics, old, locked, shared)
    if reason:
        return None, reason, 0

    # rows[i][j] = 前 i+1 个字、第 i 字落在 shared[j] 的最小总挪动
    # cost(i,j): 锁定字只能落在原格（0 代价），否则 |shared[j]-old[i]|
    rows: list[list[float]] = []
    for i in range(n):
        prev = rows[-1] if i else []
        row = []
        for j in range(m):
            if locked[i]:
                c = 0.0 if shared[j] == old[i] else INF
            else:
                c = abs(shared[j] - old[i])
            best = min(prev[:j]) if i and j else (0.0 if i == 0 else INF)
            row.append(c + best)
        rows.append(row)
    total = min(rows[-1])
    if total == INF:
        return None, "锁定起拍与字序约束冲突，找不到合法对位", 0

    # 回溯：每步取满足条件的最小下标，保证结果确定
    pos = [0] * n
    j = rows[-1].index(total)
    for i in range(n - 1, -1, -1):
        pos[i] = shared[j]
        if i:
            limit = min(rows[i - 1][k] for k in range(j))
            j = next(k for k in range(j) if rows[i - 1][k] == limit)
    return pos, None, int(total)
