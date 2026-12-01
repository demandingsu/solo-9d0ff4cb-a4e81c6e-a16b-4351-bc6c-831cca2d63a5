// 前端 DOM 级双标签页自测：两个 jsdom 窗口加载真实 index.html + app.js，
// fetch 指向正在运行的 Flask（http://localhost:5000）。
// 运行：node tests/e2e_dom.mjs
import { JSDOM } from "/workspace/.tools/jsdom/node_modules/jsdom/lib/api.js";
import fs from "node:fs";

const BASE = "http://localhost:5000";
const htmlTpl = fs.readFileSync("/workspace/app/templates/index.html", "utf8");
const appJs = fs.readFileSync("/workspace/app/static/app.js", "utf8");

let pass = 0, fail = 0;
function check(name, cond, extra) {
  if (cond) { pass++; console.log(`  ✓ ${name}`); }
  else { fail++; console.log(`  ✗ ${name}`, extra ?? ""); }
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function waitFor(fn, ms = 4000) {
  const t0 = Date.now();
  while (Date.now() - t0 < ms) {
    const v = fn();
    if (v) return v;
    await sleep(50);
  }
  throw new Error("等待超时: " + fn.toString().slice(0, 80));
}

async function api(path, body) {
  const res = await fetch(BASE + path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  return { status: res.status, json: await res.json() };
}

async function openTab(tag) {
  // 去掉 Jinja 的 link/script 标签，改为内联执行真实 app.js
  const html = htmlTpl
    .replace(/<link[^>]*>/, "")
    .replace(/<script[^>]*><\/script>/, "");
  const dom = new JSDOM(html, { runScripts: "dangerously", url: BASE + "/" });
  const { window } = dom;
  // jsdom 无 fetch：用 Node 的 fetch，并把相对路径补成绝对地址
  window.fetch = (path, opts) =>
    globalThis.fetch(new URL(path, BASE).href, opts);
  // 关闭 3 秒轮询（测试里手动调 refresh 等价验证），避免抢在过期操作前刷新
  window.setInterval = () => 0;
  const script = window.document.createElement("script");
  script.textContent = appJs;
  window.document.body.appendChild(script);
  window._tabTag = tag;
  const noteRows = () => window.document.querySelectorAll("#grid .grow");
  return {
    window,
    document: window.document,
    async notesA() {
      await waitFor(() => noteRows().length >= 2 && noteRows()[0].querySelectorAll(".note").length);
      return [...noteRows()[0].querySelectorAll(".note")];
    },
    meta: () => window.document.getElementById("meta").textContent,
    result: () => window.document.getElementById("result").textContent,
    selInfo: () => window.document.getElementById("selInfo").textContent,
  };
}

// ---- 准备作品 --------------------------------------------------------------
await api("/api/reset", {});
const r0 = await api("/api/song", {
  lyrics: "茉莉花",
  voiceA: "C4:2 C4:2 D4:4 E4:4 G4:4",
  voiceB: "C3:2 G3:2 C3:4 E3:4 G3:4",
});
check("后端录入成功", r0.status === 200);

// ---- 两个标签页同时打开 ----------------------------------------------------
const tab1 = await openTab("tab1");
const tab2 = await openTab("tab2");
const n1 = await tab1.notesA();
const n2 = await tab2.notesA();
check("两个标签页都渲染出 5 个音符", n1.length === 5 && n2.length === 5);
check("两个标签页版本显示一致", tab1.meta() === tab2.meta() && tab1.meta().includes("v1"));
check("音符块展示 ID 后缀", n1[0].querySelector(".nid").textContent.length === 6);

// ---- 标签页 1：点选 #0 并拆分 ----------------------------------------------
console.log("标签页 1：点选拆分");
n1[0].click();
const n1sel = (await tab1.notesA())[0]; // 重渲染后重新查询节点
check("点中音符出现选中描边", n1sel.classList.contains("selected"));
check("选择提示更新", tab1.selInfo().includes("1/1"));
tab1.document.getElementById("btnEdit").click();
await waitFor(() => tab1.result().includes("改谱成功"));
check("拆分成功提示", tab1.result().includes("挪动"));
const n1b = await tab1.notesA();
check("标签页 1 谱面更新为 6 个音符", n1b.length === 6);
check("版本号递增为 v2", tab1.meta().includes("v2"));

// ---- 标签页 2：仍显示旧谱，点旧位置的音再拆 → 409 并自动刷新 --------------
console.log("标签页 2：对已被拆的旧 ID 提交拆分");
check("标签页 2 此时仍是旧的 5 音谱面", n2.length === 5);
n2[0].click();
const n2sel = (await tab2.notesA())[0]; // 点击触发重渲染，重新查询节点
check("标签页 2 选中的是旧 ID", n2sel.classList.contains("selected"));
tab2.document.getElementById("btnEdit").click();
await waitFor(() => tab2.result().includes("已拒绝"));
check("显示拒绝原因（目标音不存在）", tab2.result().includes("不存在"));
const n2b = await tab2.notesA();
check("拒绝后自动渲染服务端当前谱面（6 个音符）", n2b.length === 6);
check("标签页 2 版本追平为 v2", tab2.meta().includes("v2"));
check("失效选择已清除（无选中描边）",
  [...n2b].every((el) => !el.classList.contains("selected")));
const toast = tab2.document.getElementById("toast");
check("错误 toast 弹出且展示拒绝信息",
  !toast.classList.contains("hidden") && toast.textContent.includes("拒绝"));

// ---- 标签页 2：合并模式选不相邻的两音 → 409 不相邻 -------------------------
console.log("标签页 2：不相邻合并被拒");
const op = tab2.document.getElementById("editOp");
op.value = "merge";
op.dispatchEvent(new tab2.window.Event("change"));
const n2c = await tab2.notesA();
n2c[1].click();
n2c[3].click();
check("合并模式记录 2 个选择", tab2.selInfo().includes("2/2"));
tab2.document.getElementById("btnEdit").click();
await waitFor(() => tab2.result().includes("不相邻"));
check("提示两音已不相邻", tab2.result().includes("已不相邻"));

// ---- 轮询/手动刷新：外部改动后标签页追平 -----------------------------------
console.log("外部改动后的刷新与锁定");
const beforeMeta = tab2.meta();
await api("/api/lock", { songId: r0.json.state.songId, index: 0, locked: true });
await tab2.window.refresh(); // 等同于 3 秒轮询触发的刷新
check("刷新后版本号变化", tab2.meta() !== beforeMeta && tab2.meta().includes("v3"));
const word = tab2.document.querySelector(".slot.word.locked");
check("锁定状态渲染到对位行", !!word && word.textContent.includes("🔒"));
// 直接点击对位行的字切换锁定
word.click();
await waitFor(() => !tab2.document.querySelector(".slot.word.locked"));
check("点击字可解锁", !tab2.document.querySelector(".slot.word.locked"));

// ---- 切回声部/操作会清空选择；清除按钮可用 ---------------------------------
n2c[1] && tab2.document.getElementById("btnClearSel").click();
check("清除选择按钮生效", tab2.selInfo().includes("尚未选音"));

tab1.window.close();
tab2.window.close();
console.log(`\n结果：${pass} 通过，${fail} 失败`);
process.exit(fail ? 1 : 0);
