"use strict";

// 页面只用 Rust 返回的行号请求操作，文件名和摘要始终作为纯文本显示。
const get = id => document.getElementById(id);
const labels = { ready: "待迁移", checking: "校验中", done: "已另存", error: "需检查", exists: "已跳过" };
let rows = [], selected, busy = "", stopping = false, total = 0, completed = 0, timer;

// 从界面向原生窗口发送受限的操作名称和当前编号。
function send(action) {
  window.ipc.postMessage(JSON.stringify({ action, id: selected }));
}

// 为当前窗口切换配色，初次启动跟随系统。
function theme(dark) {
  document.documentElement.classList.toggle("dark", dark);
  const button = get("theme");
  button.title = dark ? "切换到浅色" : "切换到深色";
  button.setAttribute("aria-label", button.title);
  button.querySelector("use").setAttribute("href", dark ? "#sun" : "#moon");
}

// 重复项和启动错误保留足够阅读时间，逐文件错误始终在预览区显示。
function notify(text) {
  clearTimeout(timer);
  get("notice").textContent = text;
  get("notice").hidden = false;
  timer = setTimeout(() => get("notice").hidden = true, 4500);
}

// 保留原按钮，使进度更新不打断键盘焦点或列表滚动。
function badge(button, row) {
  const state = button.querySelector(".badge");
  state.textContent = labels[row.status];
  state.className = "badge " + row.status;
  const notes = row.summary?.notes.length > 0;
  button.toggleAttribute("data-notes", notes);
  button.title = row.name + "\n" + row.dir + (notes ? "\n有迁移提示，请查看预览。" : "");
}

// 只在增减文件或一批操作结束时重建列表。
function list() {
  const nav = get("list");
  const scroll = nav.scrollTop;
  const focused = nav.contains(document.activeElement);
  nav.replaceChildren();
  get("count").textContent = rows.length;
  for (const row of rows) {
    const button = get("item").content.firstElementChild.cloneNode(true);
    button.id = "file-" + row.id;
    button.querySelector("b").textContent = row.name;
    button.querySelector("small").textContent = row.dir;
    badge(button, row);
    button.onclick = () => select(row.id);
    nav.append(button);
  }
  nav.scrollTop = scroll;
  const current = get("file-" + selected);
  if (current) {
    current.setAttribute("aria-current", "true");
    current.scrollIntoView({ block: "nearest" });
    if (focused) current.focus();
  }
}

// 切换选中项时独立滚动右侧，左边仍可浏览整个批次。
function select(id) {
  get("file-" + selected)?.removeAttribute("aria-current");
  selected = id;
  get("file-" + id).setAttribute("aria-current", "true");
  get("preview").scrollTop = 0;
  preview();
}

// 已有副本和失败项不使用成功文案，也不允许打开未经确认的目录。
function preview() {
  const row = rows.find(r => r.id === selected);
  if (!row) return;
  const done = row.status === "done";
  get("name").textContent = row.name;
  get("directory").textContent = row.dir;
  get("open").hidden = !done;
  get("reload").hidden = done;
  const message = get("message");
  message.textContent = row.message || (done ? "已通过 v5.0.0 校验，副本已保存。" : "");
  message.hidden = !message.textContent;
  message.className = row.status;
  get("fields").hidden = !row.summary;
  get("notes").replaceChildren();
  if (row.summary) {
    for (const field of ["version", "mode", "kind", "target", "channels"]) {
      get(field).textContent = row.summary[field];
    }
    for (const note of row.summary.notes) {
      const text = document.createElement("p");
      text.textContent = note;
      get("notes").append(text);
    }
  }
  get("result").hidden = !row.summary && row.status !== "exists";
  get("destination").textContent = done ? "已保存至原目录" : row.status === "exists" ? "原目录中已有同名文件" : "副本名称 · 与原文件在同一目录";
  get("output").textContent = row.output;
}

// 迁移时按本批次进度计数，其余时间统计整个列表。
function controls() {
  const running = busy === "run";
  for (const id of ["pick", "clear", "add", "reload", "remove", "open"]) get(id).disabled = !!busy;
  get("empty").hidden = !!rows.length;
  get("workspace").hidden = !rows.length;
  if (!rows.length) return;
  const counts = { ready: 0, done: 0, exists: 0, error: 0 };
  for (const row of rows) if (row.status !== "checking") counts[row.status]++;
  const start = get("start");
  start.hidden = running;
  start.disabled = !!busy || !counts.ready;
  start.querySelector("span").textContent = counts.ready ? `开始迁移（${counts.ready}）` : "开始迁移";
  start.title = counts.ready ? "处理全部待迁移项 (Ctrl + Enter)" : "没有待迁移的配置";
  get("stop").hidden = !running;
  get("stop").disabled = stopping;
  get("stop").querySelector("span").textContent = stopping ? "正在停止…" : "停止迁移";
  get("progress").hidden = !running;
  get("progress").max = total || 1;
  get("progress").value = completed;
  let summary = Object.keys(counts).filter(key => counts[key]).map(key => `${labels[key]} ${counts[key]} 份`).join("　·　");
  let hint = counts.ready ? "只处理待迁移项，保留原文件和已有副本。" : "可继续添加配置，或清空列表开始新一批。";
  if (!counts.ready && (counts.exists || counts.error)) hint = "选中需处理的文件，解决问题后点击“重新检查”。";
  if (busy === "read") summary = "正在读取配置…";
  if (running) {
    summary = `正在校验并另存　${completed} / ${total}`;
    hint = stopping ? "当前文件处理完后停止。" : "校验通过后才会在原目录生成副本。";
  }
  get("summary").textContent = summary;
  get("hint").textContent = hint;
}

// 原生窗口按顺序发送拖放、进度和完整列表，进度不改变用户选择。
window.receive = function receive(data) {
  if (data.notice) notify(data.notice);
  if ("drag" in data) {
    get("drag").hidden = !data.drag || !!busy || get("guide").open;
    return;
  }
  if (data.busy) {
    busy = data.busy;
    if (!rows.length) get("pick").querySelector("kbd").textContent = "读取中…";
    total = rows.filter(r => r.status === "ready").length;
    completed = 0;
  }
  if (data.stopping) stopping = true;
  if (data.row) {
    const index = rows.findIndex(r => r.id === data.row.id);
    rows[index] = data.row;
    completed = data.completed;
    badge(get("file-" + data.row.id), data.row);
    if (data.row.id === selected) preview();
  }
  if (data.rows) {
    if (stopping && data.rows.some(r => r.status === "ready")) notify("已停止，剩余文件可继续迁移。");
    const previous = selected;
    const next = Math.max(0, rows.findIndex(r => r.id === selected));
    if (data.rows.length > rows.length) selected = data.rows[rows.length].id;
    rows = data.rows;
    if (!rows.some(r => r.id === selected)) selected = rows[Math.min(next, rows.length - 1)]?.id;
    if (selected !== previous) get("preview").scrollTop = 0;
    busy = "";
    get("pick").querySelector("kbd").textContent = "Ctrl + O";
    stopping = false;
    controls();
    list();
    preview();
    return;
  }
  controls();
};

theme(matchMedia("(prefers-color-scheme: dark)").matches);
get("theme").onclick = () => theme(!document.documentElement.classList.contains("dark"));
get("help").onclick = () => get("guide").showModal();
get("add").onclick = get("pick").onclick = () => send("pick");
for (const action of ["remove", "clear", "reload", "open", "start", "stop"]) {
  get(action).onclick = () => send(action);
}

// 快捷键与按钮共用禁用状态，帮助窗口打开时不触发迁移。
document.addEventListener("keydown", event => {
  if (get("guide").open || event.isComposing) return;
  if (event.ctrlKey && event.code === "KeyO") {
    event.preventDefault();
    if (!event.repeat) get(rows.length ? "add" : "pick").click();
  }
  if (event.ctrlKey && event.key === "Enter" && rows.length && !busy) {
    event.preventDefault();
    if (!event.repeat) get("start").click();
  }
  if (get("list").contains(event.target) && ["ArrowDown", "ArrowUp"].includes(event.key)) {
    event.preventDefault();
    const next = event.key === "ArrowDown" ? event.target.nextElementSibling : event.target.previousElementSibling;
    next?.focus();
    next?.click();
  }
});
send("ready");
