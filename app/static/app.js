"use strict";

const $ = (id) => document.getElementById(id);
let STATE = null;        // 最近一次服务端快照
let selectedIds = [];    // 选中的音符稳定 ID：拆分 1 个，合并 2 个
let pollTimer = null;

const DEMO = {
  lyrics: "茉莉花开时",
  voiceA: "C4:2 D4:2 E4:2 C4:2 G4:2 A4:2 E4:2 G4:2",
  voiceB: "C3:2 C3:2 E3:2 G3:2 C3:4 G3:4",
};

async function api(path, body) {
  const res = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await res.json();
  if (!res.ok || !data.ok) {
    const err = new Error(data.error || `请求失败 (${res.status})`);
    err.payload = data;
    throw err;
  }
  return data;
}

function toast(msg, isErr) {
  const t = $("toast");
  t.textContent = msg;
  t.className = isErr ? "err" : "ok";
  clearTimeout(t._timer);
  t._timer = setTimeout(() => t.classList.add("hidden"), 7000);
  t.classList.remove("hidden");
}

function shortId(id) {
  return id ? id.slice(0, 6) : "";
}

function findNote(id) {
  if (!STATE) return null;
  for (const voice of ["A", "B"]) {
    const notes = STATE.voices[voice].notes;
    const idx = notes.findIndex((n) => n.id === id);
    if (idx >= 0) return { voice, idx, note: notes[idx] };
  }
  return null;
}

function pruneSelection() {
  // 谱面刷新后，已不存在的选中 ID 立即剔除
  selectedIds = selectedIds.filter((id) => findNote(id) !== null);
}

function renderSelInfo() {
  const op = $("editOp").value;
  const want = op === "split" ? 1 : 2;
  if (!STATE) { $("selInfo").textContent = ""; return; }
  if (selectedIds.length === 0) {
    $("selInfo").innerHTML =
      `<span class="muted">尚未选音：请在上方${op === "split" ? "点 1 个要拆分的音符" : "依次点 2 个要合并的相邻同高音符"}。</span>`;
    return;
  }
  const parts = selectedIds.map((id) => {
    const hit = findNote(id);
    if (!hit) return null;
    return `${hit.voice} 声部 #${hit.idx}（${hit.note.pitch}×${hit.note.dur}，ID ${shortId(id)}）`;
  }).filter(Boolean);
  $("selInfo").innerHTML =
    `已选 ${parts.length}/${want}：${parts.join(" ＋ ")}` +
    (parts.length < want ? ` <span class="muted">（继续点选）</span>` : "");
}

function onNoteClick(voice, id) {
  // 点哪个声部的音，就自动把声部选择器切过去，并清掉另一声部的旧选择
  if (voice !== $("editVoice").value) {
    $("editVoice").value = voice;
    selectedIds = [];
  }
  const op = $("editOp").value;
  if (op === "split") {
    selectedIds = selectedIds[0] === id ? [] : [id];
  } else {
    if (selectedIds.includes(id)) {
      selectedIds = selectedIds.filter((x) => x !== id);
    } else if (selectedIds.length < 2) {
      selectedIds.push(id);
    } else {
      selectedIds = [selectedIds[1], id];
    }
  }
  render(STATE);
}

function render(state) {
  const prevSong = STATE ? STATE.songId : null;
  const prevVer = STATE ? STATE.version : null;
  STATE = state;
  const has = !!state;
  $("score").classList.toggle("hidden", !has);
  $("edit").classList.toggle("hidden", !has);
  if (!has) { $("grid").innerHTML = ""; selectedIds = []; return; }

  if (prevSong !== null && (prevSong !== state.songId || prevVer !== state.version)) {
    // 来自轮询/拒绝响应的外部变更：清理失效选择并提示
    const before = selectedIds.slice();
    pruneSelection();
    if (before.length !== selectedIds.length) {
      toast("谱面已在其他标签页被修改，部分选中音符已不存在，选择已更新", true);
    }
  }

  $("meta").textContent =
    `共 ${state.totalGrids} 格（${state.totalGrids / 2} 拍），` +
    `${state.lyrics.length} 字，${state.sharedOnsets.length} 个共有起拍，` +
    `版本 v${state.version}（作品 ${shortId(state.songId)}）`;

  const grid = $("grid");
  grid.innerHTML = "";
  const T = state.totalGrids;

  const mkRow = (label) => {
    const row = document.createElement("div");
    row.className = "grow";
    const lab = document.createElement("div");
    lab.className = "glabel";
    lab.textContent = label;
    row.appendChild(lab);
    const cells = document.createElement("div");
    cells.className = "gcells";
    cells.style.gridTemplateColumns = `repeat(${T}, minmax(18px,1fr))`;
    row.appendChild(cells);
    grid.appendChild(row);
    return cells;
  };

  // 声部行：音符块按 colspan 铺开；点击块即选中（按稳定 ID）
  for (const [key, name] of [["A", "高声部 A"], ["B", "低声部 B"]]) {
    const cells = mkRow(name);
    state.voices[key].notes.forEach((n, i) => {
      const b = document.createElement("div");
      b.className = `note c${n.midi % 12}`;
      if (selectedIds.includes(n.id)) b.classList.add("selected");
      b.style.gridColumn = `span ${n.dur}`;
      b.innerHTML = `#${i} ${n.pitch}×${n.dur}<span class="nid">${shortId(n.id)}</span>`;
      b.title = `音符 #${i}：${n.pitch}，${n.dur} 格，ID ${n.id}（点击选中）`;
      b.onclick = () => onNoteClick(key, n.id);
      cells.appendChild(b);
    });
  }

  // 共有起拍刻度行
  const marks = mkRow("共有起拍");
  for (let g = 0; g < T; g++) {
    const c = document.createElement("div");
    c.className = "tick" + (state.sharedOnsets.includes(g) ? " shared" : "");
    c.textContent = g;
    marks.appendChild(c);
  }

  // 对位行：字落在起拍格
  const align = mkRow("唱词对位");
  const posOf = new Map();
  state.alignment.forEach((p, i) => posOf.set(p, i));
  for (let g = 0; g < T; g++) {
    const c = document.createElement("div");
    c.className = "slot";
    if (posOf.has(g)) {
      const i = posOf.get(g);
      c.classList.add("word");
      if (state.locked[i]) c.classList.add("locked");
      c.textContent = state.lyrics[i] + (state.locked[i] ? "🔒" : "");
      c.title = `第 ${i + 1} 字，第 ${g} 格起拍` + (state.locked[i] ? "（已锁定）" : "（点击锁定）");
      c.onclick = async () => {
        try {
          const r = await api("/api/lock", {
            songId: STATE.songId,
            index: i,
            locked: !STATE.locked[i],
          });
          render(r.state);
        } catch (e) {
          if (e.payload && e.payload.state) render(e.payload.state);
          toast(e.message, true);
        }
      };
    }
    align.appendChild(c);
  }
  renderSelInfo();
}

async function refresh(showToast) {
  const r = await fetch("/api/state").then((x) => x.json());
  if (r.empty) { render(null); return; }
  if (STATE && (STATE.songId !== r.state.songId || STATE.version !== r.state.version)) {
    render(r.state);
    if (showToast) toast("检测到其他标签页的改动，已刷新为当前谱面");
  } else if (!STATE) {
    render(r.state);
  }
}

function startPolling() {
  if (pollTimer) return;
  pollTimer = setInterval(() => refresh(false).catch(() => {}), 3000);
}

$("btnDemo").onclick = () => {
  $("lyrics").value = DEMO.lyrics;
  $("voiceA").value = DEMO.voiceA;
  $("voiceB").value = DEMO.voiceB;
};

$("btnCreate").onclick = async () => {
  try {
    const r = await api("/api/song", {
      lyrics: $("lyrics").value,
      voiceA: $("voiceA").value,
      voiceB: $("voiceB").value,
    });
    selectedIds = [];
    render(r.state);
    $("result").innerHTML = "";
    toast("已录入并完成首次对位");
  } catch (e) { toast(e.message, true); }
};

$("btnReset").onclick = async () => {
  await api("/api/reset");
  selectedIds = [];
  render(null);
  toast("已清空");
};

$("editOp").onchange = () => {
  selectedIds = [];
  $("offsetWrap").classList.toggle("hidden", $("editOp").value !== "split");
  if (STATE) render(STATE);
};

$("editVoice").onchange = () => {
  selectedIds = [];
  if (STATE) render(STATE);
};

$("btnClearSel").onclick = () => {
  selectedIds = [];
  if (STATE) render(STATE);
};

$("btnRefresh").onclick = async () => {
  await refresh(true);
  toast("已刷新为服务端当前谱面");
};

$("btnEdit").onclick = async () => {
  if (!STATE) { toast("尚未录入作品", true); return; }
  const op = $("editOp").value;
  const body = {
    songId: STATE.songId,
    baseVersion: STATE.version,
    voice: $("editVoice").value,
    op,
  };
  if (op === "split") {
    if (selectedIds.length !== 1) { toast("请先在谱面上点选 1 个要拆分的音符", true); return; }
    const offset = parseInt($("editOffset").value, 10);
    if (!Number.isInteger(offset)) { toast("拆分点（格）须为整数", true); return; }
    body.noteId = selectedIds[0];
    body.offset = offset;
  } else {
    if (selectedIds.length !== 2) { toast("请依次点选 2 个要合并的相邻同高音符", true); return; }
    body.noteIds = selectedIds.slice();
  }
  try {
    const r = await api("/api/edit", body);
    selectedIds = [];
    render(r.state);
    const moved = STATE.alignment.map((p, i) => [STATE.lyrics[i], p]);
    const staleNote = r.stale
      ? "<p class=\"err\">注意：提交时谱面已被其他标签页改过（版本落后），但目标音符仍在、合并两音仍相邻，已在最新谱面上按当前落拍与锁定重新对位。</p>"
      : "";
    $("result").innerHTML =
      staleNote +
      `<p class="ok">改谱成功，已重新对位；各字相对改谱前共挪动 <b>${r.moved}</b> 格（锁定字未动）。</p>` +
      "<p>当前对位：" +
      moved.map(([ch, p], i) => `${i + 1}.${ch}→第${p}格`).join("，") + "</p>";
  } catch (e) {
    // 409 一律带当前谱面：先刷新页面到最新状态，再显示拒绝原因
    if (e.payload && e.payload.state) render(e.payload.state);
    $("result").innerHTML = `<p class="err">${e.message}</p>`;
    toast(e.message, true);
  }
};

refresh().then(startPolling).catch(() => {});
