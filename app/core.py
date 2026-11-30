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


@dataclass
class Note:
    midi: int
    pitch: str  # 规范音高名，用于展示
    dur: int    # 时值（格）

    def to_dict(self) -> dict:
        return {"midi": self.midi, "pitch": self.pitch, "dur": self.dur}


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

def split_note(notes: list[Note], index: int, offset: int) -> list[Note]:
    """把第 index 个音符在 offset 格处拆成两个同高音符。总时长不变。"""
    if not 0 <= index < len(notes):
        raise ParseError(f"音符序号越界: {index}（共 {len(notes)} 个音符）")
    n = notes[index]
    if not 1 <= offset <= n.dur - 1:
        raise ParseError(
            f"拆分点须在开音符后 1~{n.dur - 1} 格内（该音 {n.dur} 格），收到 {offset}"
        )
    part = Note(n.midi, n.pitch, offset)
    rest = Note(n.midi, n.pitch, n.dur - offset)
    return notes[:index] + [part, rest] + notes[index + 1:]


def merge_notes(notes: list[Note], index: int) -> list[Note]:
    """合并第 index 与 index+1 个音符，要求同高。总时长不变。"""
    if not 0 <= index < len(notes) - 1:
        raise ParseError(f"无法合并: 序号 {index} 没有后继音符（共 {len(notes)} 个）")
    a, b = notes[index], notes[index + 1]
    if a.midi != b.midi:
        raise ParseError(f"只能合并相邻同高音符: 第{index}个为 {a.pitch}，第{index+1}个为 {b.pitch}")
    return notes[:index] + [Note(a.midi, a.pitch, a.dur + b.dur)] + notes[index + 2:]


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
