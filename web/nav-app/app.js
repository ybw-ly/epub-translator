/* 译书 · 目录制作：读取/生成导航目录（独立于翻译工作台） */
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const el = (tag, cls, text) => {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
};

const state = {
  pid: null,
  project: null,
  toc: [],       // 原始目录
  aiNav: [],     // AI 目录（nav 表）
  source: "",    // "original" | "ai"
  active: null,  // 当前选中条目 {title, file_id, block_id}
  pollTimer: null,
};

let toastTimer = null;
function toast(msg, isError = false) {
  const t = $("#toast");
  t.textContent = msg;
  t.className = isError ? "error" : "";
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.hidden = true), 3200);
}

async function api(path, opts = {}) {
  const isForm = opts.body instanceof FormData;
  const res = await fetch("/api" + path, {
    headers: opts.body && !isForm ? { "Content-Type": "application/json" } : {},
    ...opts,
    body: opts.body && !isForm ? JSON.stringify(opts.body) : opts.body,
  });
  if (!res.ok) {
    let msg = `HTTP ${res.status}`;
    try {
      const j = await res.json();
      if (j.detail) msg = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail);
    } catch (_) { /* ignore */ }
    throw new Error(msg);
  }
  return res.json();
}

/* ---------- 独立导入入口 ---------- */
let importTarget = null;
let libFiles = [];

function openImport() {
  $("#import-backdrop").hidden = false;
  $("#lib-search").value = "";
  $("#file-input").value = "";
  $("#import-msg").textContent = "";
  const way = $('input[name="way"]:checked').value;
  $("#way-library").hidden = way !== "library";
  $("#way-upload").hidden = way !== "upload";
  if (way === "library") scanLibrary("");
}

async function scanLibrary(q, force) {
  const list = $("#lib-list");
  list.innerHTML = '<div class="empty">扫描书库中…</div>';
  try {
    const data = await api("/library" + (force ? "?force=1" : ""));
    libFiles = data.files || [];
    const dirs = data.dirs || [];
    const d = $("#lib-dirs");
    d.textContent = dirs.length ? "书库：" + dirs.join("　|　") : "";
  } catch (e) {
    list.innerHTML = "";
    list.appendChild(el("div", "empty", "书库扫描失败：" + e.message + "（可在翻译软件设置中配置书库目录）"));
    return;
  }
  renderLibList(q);
}

function renderLibList(q) {
  const list = $("#lib-list");
  list.innerHTML = "";
  const ql = (q || "").toLowerCase();
  const files = ql ? libFiles.filter((f) => f.name.toLowerCase().includes(ql)) : libFiles;
  if (!files.length) {
    list.appendChild(el("div", "empty", "没有匹配的电子书"));
    return;
  }
  for (const f of files.slice(0, 300)) {
    const item = el("div", "lib-item");
    item.appendChild(el("span", "lname", f.name));
    item.appendChild(el("span", "lsize", fmtSize(f.size)));
    item.onclick = () => {
      $$(".lib-item", list).forEach((x) => x.classList.remove("selected"));
      item.classList.add("selected");
      importTarget = f.path;
      $("#import-msg").textContent = `已选：${f.name}`;
    };
    list.appendChild(item);
  }
  if (files.length > 300) list.appendChild(el("div", "empty", `共 ${files.length} 本，仅显示前 300`));
}

function fmtSize(n) {
  if (n > 1 << 30) return (n / (1 << 30)).toFixed(1) + " GB";
  if (n > 1 << 20) return (n / (1 << 20)).toFixed(1) + " MB";
  if (n > 1 << 10) return (n / (1 << 10)).toFixed(0) + " KB";
  return n + " B";
}

async function doImport() {
  const way = $('input[name="way"]:checked').value;
  let body;
  if (way === "upload") {
    const file = $("#file-input").files[0];
    if (!file) { toast("请先选择文件", true); return; }
    importTarget = null;
    const fd = new FormData();
    fd.append("file", file);
    body = fd;
  } else {
    if (!importTarget) { toast("请先从书库选择一本书", true); return; }
    body = { src_path: importTarget };
  }
  $("#import-msg").textContent = "导入中（解析结构 + 提取文字块）…";
  try {
    const info = await api(way === "upload" ? "/projects/upload" : "/projects", { method: "POST", body });
    $("#import-backdrop").hidden = true;
    toast(`导入成功：${info.meta.title || ""}（${info.stats.n_blocks} 段）`);
    await loadProjects();
    $("#project-select").value = info.id;
    $("#project-select").dispatchEvent(new Event("change"));
  } catch (e) {
    $("#import-msg").textContent = "";
    toast("导入失败：" + e.message, true);
  }
}

/* ---------- 项目列表 ---------- */
async function loadProjects() {
  const sel = $("#project-select");
  sel.innerHTML = '<option value="">选择项目…</option>';
  try {
    const data = await api("/projects");
    for (const p of data.projects) {
      const opt = el("option", "", p.title || p.src_name || p.id);
      opt.value = p.id;
      sel.appendChild(opt);
    }
    if (data.projects.length) sel.disabled = false;
  } catch (e) {
    toast("项目列表加载失败：" + e.message, true);
  }
}

$("#project-select").addEventListener("change", async (ev) => {
  const pid = ev.target.value;
  if (!pid) return;
  state.pid = pid;
  state.active = null;
  $("#detail-blocks").innerHTML = "";
  $("#detail-title").textContent = "选择项目，点左侧目录条目查看定位内容";
  $("#btn-export").hidden = true;
  await loadNav();
  pollNavStatus();
});

/* ---------- 目录加载（原始优先，AI 兜底） ---------- */
async function loadNav() {
  state.toc = [];
  state.aiNav = [];
  try {
    const t = await api(`/projects/${state.pid}/toc`);
    state.toc = t.toc || [];
  } catch (_) { state.toc = []; }
  if (!state.toc.length) {
    try {
      const n = await api(`/projects/${state.pid}/nav`);
      state.aiNav = n.nav || [];
    } catch (_) { state.aiNav = []; }
  }
  state.source = state.toc.length ? "original" : (state.aiNav.length ? "ai" : "");
  renderNav();
}

function renderNav() {
  const list = $("#nav-list");
  list.innerHTML = "";
  const entries = state.source === "ai" ? state.aiNav : state.toc;
  const badge = $("#src-badge");
  if (!entries.length) {
    badge.hidden = true;
    list.appendChild(el("div", "empty",
      "无目录导航。点「AI 生成」：\n文本版书 → DeepSeek/Ollama 抓标题；\n扫描版书（无文本层）→ 本地视觉模型自动 OCR 印刷目录页"));
    return;
  }
  badge.hidden = false;
  badge.textContent = state.source === "ai" ? "AI 生成" : "原始目录";
  const byParent = new Map();
  for (const e of entries) {
    if (!byParent.has(e.parent_id)) byParent.set(e.parent_id, []);
    byParent.get(e.parent_id).push(e);
  }
  const render = (parent) => {
    const kids = byParent.get(parent) || [];
    if (!kids.length) return null;
    const ol = el("ol", "toc-tree");
    for (const e of kids) {
      const item = el("div", "toc-item" + (e.file_id ? "" : " disabled"));
      if (e.level === 1) item.classList.add("toc-lv1");
      else if (e.level === 2) item.classList.add("toc-lv2");
      const titleEl = el("span", "toc-title", e.title || "（无标题）");
      titleEl.title = e.title || "";
      item.append(titleEl);
      if (e.file_id) {
        item.onclick = () => {
          $$(".toc-item", list).forEach((x) => x.classList.remove("active"));
          item.classList.add("active");
          state.active = { title: e.title, file_id: e.file_id, block_id: e.block_id || 0 };
          showBlocks(e);
        };
      }
      const li = el("li");
      const sub = render(e.id);
      li.append(item);
      if (sub) li.append(sub);
      ol.appendChild(li);
    }
    return ol;
  };
  const tree = render(0);
  list.appendChild(tree || el("div", "empty", "无目录条目"));
}

/* ---------- 定位显示：条目所在文件的块 ---------- */
async function showBlocks(e) {
  const head = $("#detail-title");
  head.textContent = `${e.title || "（无标题）"} · 文件 ${e.file_id}`;
  const box = $("#detail-blocks");
  box.innerHTML = el("div", "empty", "加载中…").outerHTML;
  try {
    const data = await api(`/projects/${state.pid}/blocks?file_id=${e.file_id}&size=50`);
    box.innerHTML = "";
    // 高亮目标标题块（block_id 精确 / 文本归一化匹配兜底）
    const norm = (s) => (s || "").toLowerCase().replace(/\s+/g, "");
    const nt = norm(e.title);
    for (const b of data.blocks) {
      const row = el("div", "block-row");
      const st = el("span", "st-badge", stLabel(b.status));
      const path = el("span", "dim", b.kind === "img" ? "🖼 图" : b.el_path || "");
      const head2 = el("div", "block-head");
      head2.append(st, path);
      row.append(head2);
      const txt = el("div", "src-text", (b.text || "").slice(0, 300));
      const isHit = b.id === e.block_id ||
        (b.kind !== "img" && b.text && norm(b.text) === nt && nt.length >= 2);
      if (isHit) row.classList.add("toc-hit");
      row.append(txt);
      box.appendChild(row);
    }
    if (!data.blocks.length) box.appendChild(el("div", "empty", "该文件没有文字块"));
  } catch (err) {
    box.innerHTML = "";
    box.appendChild(el("div", "empty", "加载失败：" + err.message));
  }
}

function stLabel(s) {
  return { pending: "待译", translating: "翻译中", done: "已译",
           confirmed: "已确认", failed: "失败", ocr_done: "已识别" }[s] || s;
}

/* ---------- AI 生成 + 状态轮询 ---------- */
async function startAiNav() {
  if (!state.pid) { toast("请先选择项目", true); return; }
  try {
    await api(`/projects/${state.pid}/nav/generate`, { method: "POST" });
    toast("AI 目录生成已启动（本地模型，可后台运行）");
    pollNavStatus();
  } catch (e) { toast(e.message, true); }
}

async function pollNavStatus() {
  if (!state.pid) return;
  const btn = $("#btn-ai");
  const st = $("#ai-status");
  try {
    const s = await api(`/projects/${state.pid}/nav/status`);
    if (s.running) {
      btn.textContent = "生成中…";
      btn.disabled = true;
      st.hidden = false;
      st.textContent = `${s.progress || "处理中…"}`;
      clearTimeout(state.pollTimer);
      state.pollTimer = setTimeout(pollNavStatus, 3000);
      return;
    }
    btn.textContent = "AI 生成";
    btn.disabled = false;
    if (s.generated && state.source !== "ai") {
      // 生成完成：若原始目录为空则切换到 AI 目录显示
      const hadOriginal = state.toc.length > 0;
      const method = (s.result && s.result.method) || "";
      st.hidden = false;
      st.textContent = `${method === "scan" ? "视觉目录" : "AI 目录"}：${s.generated} 条${hadOriginal ? "（原始目录仍优先显示，可在左侧查看）" : ""}`;
      await loadNav();
      toast(`${method === "scan" ? "视觉目录提取完成" : "AI 目录生成完成"}：${s.generated} 条`);
    }
  } catch (_) { /* 静默 */ }
}

$("#btn-ai").onclick = startAiNav;

/* ---------- 设置（生成引擎选择） ---------- */
let settings = {};

async function openSettings() {
  $("#settings-backdrop").hidden = false;
  $("#settings-msg").textContent = "";
  try {
    settings = await api("/settings");
    const provider = settings.nav_provider || "deepseek";
    $(`input[name="nav-provider"][value="${provider}"]`).checked = true;
    $("#nav-batch").value = settings.nav_batch || 100;
    $("#set-api-key").value = "";
    $("#set-api-key").placeholder = settings.api_key_masked ? `${settings.api_key}（留空保留）` : "sk-…";
    $("#set-model").value = settings.model || "deepseek-chat";
    $("#set-ollama-url").value = settings.ollama_url || "http://127.0.0.1:11434";
    $("#set-ollama-model").value = settings.ollama_model || "qwen3-vl:8b";
    $("#key-source").textContent = `（来源：${settings.key_source === "dsh" ? "dsh 凭据" : settings.key_source === "settings" ? "设置文件" : "未配置"}）`;
    onProviderChange();
  } catch (e) { toast("设置加载失败：" + e.message, true); }
}

function onProviderChange() {
  const provider = $('input[name="nav-provider"]:checked').value;
  $("#fld-deepseek").hidden = provider !== "deepseek";
  $("#fld-ollama").hidden = provider !== "ollama";
}

$$('input[name="nav-provider"]').forEach((r) =>
  r.addEventListener("change", onProviderChange));

$("#btn-settings").onclick = openSettings;
$("#btn-settings-save").onclick = async () => {
  const provider = $('input[name="nav-provider"]:checked').value;
  const patch = {
    nav_provider: provider,
    nav_batch: parseInt($("#nav-batch").value, 10) || 100,
    model: $("#set-model").value.trim() || "deepseek-chat",
    ollama_url: $("#set-ollama-url").value.trim(),
    ollama_model: $("#set-ollama-model").value.trim(),
  };
  const key = $("#set-api-key").value.trim();
  if (key) patch.api_key = key;
  try {
    await api("/settings", { method: "PUT", body: patch });
    $("#settings-backdrop").hidden = true;
    toast("设置已保存");
  } catch (e) { toast("保存失败：" + e.message, true); }
};
$("#btn-test-key").onclick = async () => {
  const key = $("#set-api-key").value.trim();
  $("#settings-msg").textContent = "测试中…";
  try {
    const r = await api("/settings/test-key", { method: "POST", body: key ? { api_key: key } : {} });
    $("#settings-msg").textContent = r.ok ? `✓ API 正常（${r.model}）` : `✗ ${r.error}`;
  } catch (e) { $("#settings-msg").textContent = "✗ " + e.message; }
};
$("#btn-test-ollama").onclick = async () => {
  $("#settings-msg").textContent = "测试中…";
  try {
    const r = await api("/settings/test-ollama", { method: "POST" });
    $("#settings-msg").textContent = r.ok
      ? `✓ Ollama 正常（配置模型：${r.model_configured || "?"}${r.model_ready ? "" : "，未安装！"}` : `✗ ${r.error}`;
  } catch (e) { $("#settings-msg").textContent = "✗ " + e.message; }
};

/* 导入抽屉交互 */
$("#btn-import").onclick = openImport;
$("#lib-search").addEventListener("input", () => renderLibList($("#lib-search").value));
$("#btn-lib-refresh").onclick = () => scanLibrary($("#lib-search").value, true);
$$('input[name="way"]').forEach((r) => r.addEventListener("change", () => {
  const way = $('input[name="way"]:checked').value;
  $("#way-library").hidden = way !== "library";
  $("#way-upload").hidden = way !== "upload";
  importTarget = null;
  $("#import-msg").textContent = "";
  if (way === "library") scanLibrary("");
}));
$("#btn-import-confirm").onclick = doImport;
$$("[data-close]").forEach((b) => {
  b.onclick = () => ($(`#${b.dataset.close}-backdrop`).hidden = true);
});
$("#import-backdrop").addEventListener("click", (ev) => {
  if (ev.target === $("#import-backdrop")) $("#import-backdrop").hidden = true;
});

/* ---------- 导出目录 JSON ---------- */
$("#btn-export").onclick = () => {
  const entries = state.source === "ai" ? state.aiNav : state.toc;
  if (!entries.length) return;
  const blob = new Blob([JSON.stringify(entries, null, 2)], { type: "application/json" });
  const a = el("a");
  a.href = URL.createObjectURL(blob);
  a.download = `目录-${state.pid}.json`;
  a.click();
  URL.revokeObjectURL(a.href);
};

/* 显示/隐藏导出按钮：有目录时显示 */
function refreshExportBtn() {
  const n = (state.source === "ai" ? state.aiNav : state.toc).length;
  $("#btn-export").hidden = !n;
}

/* 在 renderNav 里调用导出刷新 */
const _origRender = renderNav;
renderNav = function () {
  _origRender();
  refreshExportBtn();
};

loadProjects();
