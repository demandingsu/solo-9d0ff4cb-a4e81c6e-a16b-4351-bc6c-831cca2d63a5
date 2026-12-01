// 双标签页端到端演练（直接打真实 Flask 服务的 HTTP 接口）
// 运行：node tests/e2e_two_tabs.mjs
const BASE = "http://localhost:5000";

let pass = 0, fail = 0;
function check(name, cond, extra) {
  if (cond) { pass++; console.log(`  ✓ ${name}`); }
  else { fail++; console.log(`  ✗ ${name}`, extra ?? ""); }
}

async function call(path, body) {
  const res = await fetch(BASE + path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  return { status: res.status, json: await res.json() };
}
const getState = async () => (await fetch(BASE + "/api/state")).json().then((r) => r.state);

const SONG = {
  lyrics: "茉莉花",
  voiceA: "C4:2 C4:2 D4:4 E4:4 G4:4",
  voiceB: "C3:2 G3:2 C3:4 E3:4 G3:4",
};

// ---- 录入：标签页 1、2 各自拉到同一份快照 --------------------------------
await call("/api/reset", {});
const r0 = await call("/api/song", SONG);
check("录入成功", r0.status === 200, r0);
const tab1 = r0.json.state;
const tab2 = await getState();
check("两个标签页拿到同一 songId/version",
  tab1.songId === tab2.songId && tab1.version === tab2.version);
const idsA = (st) => st.voices.A.notes.map((n) => n.id);
const initialIds = idsA(tab1);
check("每个音符都有稳定 ID", initialIds.every((x) => x.length === 10));
check("初始对位 [0,2,4]", JSON.stringify(tab1.alignment) === "[0,2,4]");

// ---- 场景 1：标签页 1 拆分 #0；标签页 2 拿旧 ID 再拆 → 拒绝并附当前谱面 ----
console.log("场景 1：目标音已被拆分 → 拒绝");
const r1 = await call("/api/edit", {
  songId: tab1.songId, baseVersion: tab1.version,
  voice: "A", op: "split", noteId: initialIds[0], offset: 1,
});
check("标签页1拆分成功", r1.status === 200 && r1.json.stale === false, r1.json);
const afterSplit = r1.json.state;
check("拆分后旧 ID 失效、新增两个 ID",
  !idsA(afterSplit).includes(initialIds[0]) && idsA(afterSplit).length === 6);
const r2 = await call("/api/edit", {
  songId: tab2.songId, baseVersion: tab2.version,
  voice: "A", op: "split", noteId: initialIds[0], offset: 1,
});
check("标签页2按旧ID拆分被 409 拒绝", r2.status === 409, r2.json);
check("拒绝信息说明原因", r2.json.error.includes("不存在"));
check("拒绝响应附带当前谱面", r2.json.state && r2.json.state.version === afterSplit.version);
check("服务端状态未被二次修改", JSON.stringify(await getState()) === JSON.stringify(afterSplit));

// ---- 场景 2：序号已变但目标仍在且仍相邻 → 标签页 2 的合并照常落到原音 ----
console.log("场景 2：序号变了，按 ID 合并原相邻两音");
// 当前 A: C4:1 C4:1 C4:2 D4:4 E4:4 G4:4（前三个都是 C4）
// 原 #1 的 C4（initialIds[1]）现在序号是 2；它与序号 1 的拆出音相邻且同高
const cur = await getState();
const target = initialIds[1];
const idxNow = idsA(cur).indexOf(target);
check("原音符序号已后移（2 而非 1）", idxNow === 2, idxNow);
const leftNeighbor = idsA(cur)[idxNow - 1];
const r3 = await call("/api/edit", {
  songId: tab2.songId, baseVersion: tab2.version, // 故意带旧版本号
  voice: "A", op: "merge", noteIds: [leftNeighbor, target],
});
check("按 ID 合并成功且标记 stale=true", r3.status === 200 && r3.json.stale === true, r3.json);
const afterMerge = r3.json.state;
check("合并的就是原来的两个音（C4:1+C4:2 → C4:3）",
  afterMerge.voices.A.notes[idxNow - 1].dur === 3 &&
  afterMerge.voices.A.notes[idxNow - 1].pitch === "C4");
check("被并两音 ID 均已失效",
  !idsA(afterMerge).includes(target) && !idsA(afterMerge).includes(leftNeighbor));
check("唱词仍为 3 字且严格递增",
  afterMerge.alignment.length === 3 &&
  afterMerge.alignment.every((v, i, a) => i === 0 || v > a[i - 1]));

// ---- 场景 3：两音不再相邻 → 拒绝 ------------------------------------------
console.log("场景 3：合并目标仍在但已不相邻 → 拒绝");
const st3 = await getState();
const curIds = idsA(st3);
// 在 #1 与 #3 之间隔着 #2
const r4 = await call("/api/edit", {
  songId: st3.songId, baseVersion: st3.version,
  voice: "A", op: "merge", noteIds: [curIds[1], curIds[3]],
});
check("不相邻合并被 409 拒绝", r4.status === 409 && r4.json.error.includes("不相邻"), r4.json);
check("附带当前谱面", !!r4.json.state);

// ---- 场景 4：排不出 → 保留双声部/对位/锁定 --------------------------------
console.log("场景 4：锁定起拍被合并消掉 → 排不出，原样保留");
const rl = await call("/api/lock", { songId: st3.songId, index: 1, locked: true });
check("锁定可正常切换", rl.status === 200 && rl.json.state.locked[1] === true);
// 重新录一首用于复现：锁在第 2 格的字，合并 A 的两个 C4 会消掉第 2 格起拍
await call("/api/song", {
  lyrics: "甲乙",
  voiceA: "C4:2 C4:2 E4:4",
  voiceB: "C3:2 G3:2 C3:4",
});
const st4 = await getState();
await call("/api/lock", { songId: st4.songId, index: 1, locked: true });
const st4l = await getState();
const [a, b] = idsA(st4l);
const r5 = await call("/api/edit", {
  songId: st4l.songId, baseVersion: st4l.version,
  voice: "A", op: "merge", noteIds: [a, b],
});
check("排不出时 409", r5.status === 409 && r5.json.error.includes("保留原谱"), r5.json.error);
check("双声部/对位/锁定逐字段不变", JSON.stringify(await getState()) === JSON.stringify(st4l));
check("失败响应同样附当前谱面", r5.json.state && r5.json.state.alignment.join(",") === st4l.alignment.join(","));

// ---- 场景 5：重新录入，音高时值一模一样 → 旧标签页请求全拒 ---------------
console.log("场景 5：作品重新录入（同样的音）→ 旧 songId 失效");
const oldSid = st4l.songId, oldNid = idsA(st4l)[0];
await call("/api/song", {
  lyrics: "甲乙",
  voiceA: "C4:2 C4:2 E4:4",
  voiceB: "C3:2 G3:2 C3:4",
});
const st5 = await getState();
check("作品代号已更换", st5.songId !== oldSid);
check("音符 ID 全部换新（即便音高时值相同）", !idsA(st5).includes(oldNid));
const r6 = await call("/api/edit", {
  songId: oldSid, baseVersion: 1,
  voice: "A", op: "split", noteId: oldNid, offset: 1,
});
check("旧标签页改谱被拒并提示重新录入", r6.status === 409 && r6.json.error.includes("重新录入"), r6.json);
check("返回的是新作品谱面", r6.json.state.songId === st5.songId);
const r7 = await call("/api/lock", { songId: oldSid, index: 0, locked: true });
check("旧标签页锁定也被拒", r7.status === 409 && r7.json.error.includes("重新录入"));
check("新作品状态未被污染", JSON.stringify(await getState()) === JSON.stringify(st5));

// ---- 场景 6：最小挪动 + 锁定字不动 ----------------------------------------
console.log("场景 6：在最新谱面上重对位，锁定字留原拍、总挪动最少");
const r8 = await call("/api/edit", {
  songId: st5.songId, baseVersion: st5.version,
  voice: "A", op: "merge", noteIds: idsA(st5).slice(0, 2),
});
check("合并成功", r8.status === 200, r8.json);
check("第2字 2→4，共挪 2 格（唯一/最优解）",
  JSON.stringify(r8.json.state.alignment) === "[0,4]" && r8.json.moved === 2);

console.log(`\n结果：${pass} 通过，${fail} 失败`);
process.exit(fail ? 1 : 0);
