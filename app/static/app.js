"use strict";

const $ = (id) => document.getElementById(id);
let STATE = null; // 最近一次服务端快照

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
  if (!res.ok || !data.ok) throw new Error(data.error || `请求失败 (${res.status})`);
  return data;
}

function toast(msg, isErr) {
  const t = $("toast");
  t.textContent = msg;
  t.className = isErr ? "err" : "ok";
  clearTimeout(t._timer);
  t._timer = setTimeout(() => t.classList.add("hidden"), 6000);
  t.classList.remove("hidden");
}

function render(state) {
  STATE = state;
  const has = !!state;
  $("score").classList.toggle("hidden", !has);
  $("edit").classList.toggle("hidden", !has);
  if (!has) { $("grid").innerHTML = ""; return; }

  $("meta").textContent =
    `共 ${state.totalGrids} 格（${state.totalGrids / 2} 拍），` +
    `${state.lyrics.length} 字，${state.sharedOnsets.length} 个共有起拍`;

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

  // 声部行：音符块按 colspan 铺开
  for (const [key, name] of [["A", "高声部 A"], ["B", "低声部 B"]]) {
    const cells = mkRow(name);
    state.voices[key].notes.forEach((n, i) => {
      const b = document.createElement("div");
      b.className = `note c${n.midi % 12}`;
      b.style.gridColumn = `span ${n.dur}`;
      b.textContent = `#${i} ${n.pitch}×${n.dur}`;
      b.title = `音符 #${i}：${n.pitch}，${n.dur} 格`;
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
          const r = await api("/api/lock", { index: i, locked: !STATE.locked[i] });
          render(r.state);
        } catch (e) { toast(e.message, true); }
      };
    }
    align.appendChild(c);
  }
}

async function refresh() {
  const r = await fetch("/api/state").then((x) => x.json());
  render(r.empty ? null : r.state);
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
    render(r.state);
    $("result").innerHTML = "";
    toast("已录入并完成首次对位");
  } catch (e) { toast(e.message, true); }
};

$("btnReset").onclick = async () => {
  await api("/api/reset");
  render(null);
  toast("已清空");
};

$("editOp").onchange = () =>
  $("offsetWrap").classList.toggle("hidden", $("editOp").value !== "split");

$("btnEdit").onclick = async () => {
  const body = {
    voice: $("editVoice").value,
    op: $("editOp").value,
    index: parseInt($("editIndex").value, 10),
  };
  if (body.op === "split") body.offset = parseInt($("editOffset").value, 10);
  try {
    const r = await api("/api/edit", body);
    render(r.state);
    const moved = STATE.alignment.map((p, i) => [STATE.lyrics[i], p]);
    $("result").innerHTML =
      `<p class="ok">改谱成功，已重新对位；各字相对改谱前共挪动 <b>${r.moved}</b> 格（锁定字未动）。</p>` +
      "<p>当前对位：" +
      moved.map(([ch, p], i) => `${i + 1}.${ch}→第${p}格`).join("，") + "</p>";
  } catch (e) {
    $("result").innerHTML = `<p class="err">${e.message}</p>`;
    toast(e.message, true);
  }
};

refresh();
