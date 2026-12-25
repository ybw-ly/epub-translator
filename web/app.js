/* 译书 · 前端逻辑（hash 路由：home / p:<pid>） */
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
  route: "home",
  pid: null,
  project: null,
  filter: { status: "", kind: "", file_id: 0, q: "", page: 1 },
  blocks: [],
  loadingBlocks: false,
  selected: new Set(),
  statsTimer: null,
  libFiles: [],
  ocrRunning: false,
  tocNav: [],      // 原文件目录导航树（独立左边栏）
  aiNav: [],       // AI 生成的目录（nav 表）
  tocTarget: null, // 点击目录后待高亮的标题文本
  tocBlockId: null, // 定位到的目标块 id（优先高亮）
};

/* ---------- 基础 ---------- */
async function api(path, opts = {}) {
  const res = await fetch("/api" + path, {
    headers: opts.body && !(opts.body instanceof FormData) ? { "Content-Type": "application/json" } : {},
    ...opts,
    body: opts.body && !(opts.body instanceof FormData) ? JSON.stringify(opts.body) : opts.body,
  });
  if (!res.ok) {
    let msg = `HTTP ${res.status}`;
    try {
      const j = await res.json();
      if (j.detail) msg = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail);
    } catch (_) { /* ignore */ }
    throw new Error(msg);
  }
  const ct = res.headers.get("content-type") || "";
  return ct.includes("json") ? res.json() : res;
}

let toastTimer = null;
function toast(msg, isError = false) {
  const t = $("#toast");
  t.textContent = msg;
  t.className = isError ? "error" : "";
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.hidden = true), 3200);
}

function fmtSize(n) {
  if (n > 1 << 30) return (n / (1 << 30)).toFixed(1) + " GB";
  if (n > 1 << 20) return (n / (1 << 20)).toFixed(1) + " MB";
  if (n > 1 << 10) return (n / (1 << 10)).toFixed(0) + " KB";
  return n + " B";
}

function fmtPct(a, b) {
  return b ? Math.round((a / b) * 100) + "%" : "0%";
}

/* ---------- 路由 ---------- */
function parseHash() {
  const h = location.hash.replace(/^#\/?/, "");
  if (h.startsWith("p/")) return { page: "project", pid: h.slice(2) };
  return { page: "home", pid: null };
}

async function route() {
  const { page, pid } = parseHash();
  if (page === "project" && pid) {
    state.pid = pid;
    $("#page-home").hidden = true;
    $("#page-project").hidden = false;
    $("#project-bar").hidden = false;
    $("#top-actions").style.display = "none";
    await loadProject();
  } else {
    state.pid = null;
    $("#page-home").hidden = false;
    $("#page-project").hidden = true;
    $("#project-bar").hidden = true;
    $("#top-actions").style.display = "";
    stopStats();
    await loadHome();
  }
}

/* ---------- 首页 ---------- */
async function loadHome() {
  const grid = $("#projects-grid");
  grid.innerHTML = "";
  let projects;
  try {
    projects = (await api("/projects")).projects;
  } catch (e) {
    toast("加载项目失败：" + e.message, true);
    return;
  }
  $("#empty-state").hidden = projects.length > 0;
  for (const p of projects) {
    const card = el("div", "card");
    card.addEventListener("click", () => (location.hash = "#/p/" + p.id));
    const cover = el("div", "card-cover");
    if (p.has_cover) {
      const img = el("img");
      img.src = `/static/projects/${p.id}/cover.jpg`;
      img.onerror = () => (img.style.display = "none");
      cover.appendChild(img);
    } else {
      cover.textContent = "📕";
    }
    const body = el("div", "card-body");
    body.appendChild(el("div", "card-title", p.title || p.src_name));
    const meta = el("div", "card-meta");
    meta.appendChild(el("span", "badge", `${p.src_lang} → ${p.tgt_lang}`));
    meta.appendChild(el("span", "dim", `${p.n_blocks} 段`));
    if (p.n_failed > 0) meta.appendChild(el("span", "dim", `失败 ${p.n_failed}`));
    body.appendChild(meta);
    const bar = el("div", "card-progress");
    const fill = el("div", "fill");
    fill.style.width = fmtPct(p.n_done, p.n_blocks);
    bar.appendChild(fill);
    body.appendChild(bar);
    const actions = el("div", "card-actions");
    const openBtn = el("button", "btn small", "打开");
    openBtn.onclick = (ev) => { ev.stopPropagation(); location.hash = "#/p/" + p.id; };
    const delBtn = el("button", "btn small danger", "删除");
    delBtn.onclick = async (ev) => {
      ev.stopPropagation();
      if (!confirm(`删除项目「${p.title || p.id}」？\n（原件不受影响，仅删除本项目数据）`)) return;
      try {
        await api("/projects/" + p.id, { method: "DELETE" });
        toast("已删除");
        loadHome();
      } catch (e) { toast(e.message, true); }
    };
    actions.append(openBtn, delBtn);
    body.appendChild(actions);
    card.append(cover, body);
    grid.appendChild(card);
  }
}

/* ---------- 导入 ---------- */
async function openImport() {
  $("#import-backdrop").hidden = false;
  $("#lib-search").value = "";
  $("#file-input").value = "";
  $("#import-opts").hidden = true;
  $("#import-progress").hidden = true;
  const way = $('input[name="way"]:checked').value;
  if (way === "library") await scanLibrary("");
}

async function scanLibrary(q) {
  const list = $("#lib-list");
  list.innerHTML = el("div", "block-empty", "扫描中…");
  let files;
  try {
    files = (await api("/library")).files || [];
  } catch (e) {
    list.innerHTML = "";
    list.appendChild(el("div", "block-empty", "书库扫描失败：" + e.message));
    return;
  }
  state.libFiles = files;
  renderLibList(q);
}

function renderLibList(q) {
  const list = $("#lib-list");
  list.innerHTML = "";
  const ql = (q || "").toLowerCase();
  const files = ql ? state.libFiles.filter((f) => f.name.toLowerCase().includes(ql)) : state.libFiles;
  if (!files.length) {
    list.appendChild(el("div", "block-empty", "没有匹配的 epub 文件"));
    return;
  }
  for (const f of files.slice(0, 400)) {
    const item = el("div", "lib-item");
    item.dataset.path = f.path;
    item.appendChild(el("span", "lname", f.name));
    item.appendChild(el("span", "lsize", fmtSize(f.size)));
    const impBtn = el("button", "btn small lib-import", "导入");
    impBtn.onclick = (ev) => {
      ev.stopPropagation();
      // 选中并直接导入（单击按钮 = 导入该书）
      $$(".lib-item", list).forEach((x) => x.classList.remove("selected"));
      item.classList.add("selected");
      importTarget = f.path;
      doImport();
    };
    item.appendChild(impBtn);
    item.onclick = () => {
      $$(".lib-item", list).forEach((x) => x.classList.remove("selected"));
      item.classList.add("selected");
      $("#import-opts").hidden = false;
      $("#import-detected").textContent = "";
      importTarget = f.path;
    };
    list.appendChild(item);
  }
  if (files.length > 400) list.appendChild(el("div", "block-empty", `共 ${files.length} 本，仅显示前 400`));
}

let importTarget = null;

async function doImport() {
  const way = $('input[name="way"]:checked').value;
  const tgt = $("#import-tgt").value;
  if (way === "library" && !importTarget) { toast("请先选择一本书", true); return; }
  if (way === "upload") {
    const file = $("#file-input").files[0];
    if (!file) { toast("请先选择文件", true); return; }
    importTarget = null;
    const fd = new FormData();
    fd.append("file", file);
    $("#import-progress").hidden = false;
    $("#import-msg").textContent = "上传与导入中…";
    try {
      const info = await api("/projects/upload", { method: "POST", body: fd });
      $("#import-backdrop").hidden = true;
      toast("导入成功：" + (info.meta.title || ""));
      location.hash = "#/p/" + info.id;
    } catch (e) { $("#import-progress").hidden = true; toast("导入失败：" + e.message, true); }
    return;
  }
  if (!importTarget) return;
  const body = { src_path: importTarget };
  if (tgt !== "auto") body.tgt_lang = tgt;
  $("#import-progress").hidden = false;
  $("#import-msg").textContent = "导入中（解压 + 解析 + 提取文字块）…";
  try {
    const info = await api("/projects", { method: "POST", body });
    $("#import-backdrop").hidden = true;
    toast(`导入成功：${info.meta.title || ""}（${info.stats.n_blocks} 段）`);
    location.hash = "#/p/" + info.id;
  } catch (e) { $("#import-progress").hidden = true; toast("导入失败：" + e.message, true); }
}

/* ---------- 工作台 ---------- */
async function loadProject() {
  $("#project-bar").classList.add("loading");
  let info;
  try {
    info = await api("/projects/" + state.pid);
  } catch (e) {
    toast("加载项目失败：" + e.message, true);
    return;
  }
  state.project = info;
  const meta = info.meta;
  $("#pbar-title").textContent = meta.title || meta.src_name || "";
  $("#pbar-direction").textContent = `${meta.src_lang || "?"} → ${meta.tgt_lang || "?"}`;
  renderFileList(info.files);
  $("#file-count").textContent = `${info.files.length} 章`;
  $("#project-bar").classList.remove("loading");
  state.filter.file_id = info.files.length ? info.files[0].id : 0;
  // 识别图片按钮：有 img 块时显示
  const nImg = (info.img_stats && info.img_stats.n_img) || 0;
  $("#btn-ocr").hidden = nImg === 0;
  await loadTocNav();
  pollNavStatus();
  await loadBlocks();
  await refreshOutput();
  startStats();
}

/* ---------- 目录导航栏（原始目录 + AI 生成，独立于翻译） ---------- */
async function loadTocNav() {
  state.tocNav = [];
  state.aiNav = [];
  try {
    const t = await api("/projects/" + state.pid + "/toc");
    state.tocNav = t.toc || [];
  } catch (_) { state.tocNav = []; }
  if (!state.tocNav.length) {
    // 原始目录为空 → 用 AI 生成的目录（nav 表）
    try {
      const n = await api("/projects/" + state.pid + "/nav");
      state.aiNav = n.nav || [];
    } catch (_) { state.aiNav = []; }
  }
  renderTocNav();
  // 有目录才显示导航栏（默认展开）；无则隐藏，可从「☰ 目录」按钮打开
  $("#toc-panel").hidden = !state.tocNav.length && !state.aiNav.length;
}

function renderTocNav() {
  const list = $("#toc-list");
  list.innerHTML = "";
  const isAi = !state.tocNav.length;
  const entries = isAi ? state.aiNav : state.tocNav;
  $("#toc-source").textContent = entries.length
    ? (isAi ? "· AI 生成" : "· 原始目录") : "";
  if (!entries.length) {
    list.appendChild(el("div", "block-empty", "无目录导航（点上方 AI 生成）"));
    return;
  }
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
      const label = e.title || "（无标题）";
      const titleEl = el("span", "toc-title", label);
      titleEl.title = label;
      item.append(titleEl);
      if (e.file_id) {
        item.onclick = async () => {
          $$(".toc-item", list).forEach((x) => x.classList.remove("active"));
          item.classList.add("active");
          $$("#file-list .file-item").forEach((x) => x.classList.remove("active"));
          const fi = document.querySelector(`#file-list .file-item[data-id="${e.file_id}"]`);
          if (fi) fi.classList.add("active");
          state.filter.file_id = e.file_id;
          state.filter.status = "";
          state.filter.kind = "";
          // 定位标题块所在分页（目标块可能不在第一页 100 条内）
          state.filter.page = 1;
          let target = e.title;
          try {
            const loc = await api(
              `/projects/${state.pid}/blocks/locate?file_id=${e.file_id}&text=${encodeURIComponent(e.title)}`
            );
            if (loc.ok) {
              state.filter.page = loc.page;
              target = null;   // 直接用 block_id 高亮
              state.tocBlockId = loc.block_id;
            }
          } catch (_) { /* 定位失败退化：加载第一页 + 文本高亮 */ }
          state.tocTarget = target;
          state.blocks = [];   // 切换目标，清空旧列表防 concat 混页
          loadBlocks();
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
  list.appendChild(tree || el("div", "block-empty", "无目录条目"));
}

/* ---------- AI 目录生成（本地模型，独立任务） ---------- */
async function startAiNav() {
  try {
    await api(`/projects/${state.pid}/nav/generate`, { method: "POST" });
    toast("AI 目录生成已启动（本地模型，可后台运行）");
    pollNavStatus();
  } catch (e) { toast(e.message, true); }
}

async function pollNavStatus() {
  try {
    const s = await api(`/projects/${state.pid}/nav/status`);
    const btn = $("#btn-nav-ai");
    if (s.running) {
      btn.textContent = `生成中 ${s.progress || ""}`.trim();
      btn.disabled = true;
      setTimeout(pollNavStatus, 3000);
      return;
    }
    btn.textContent = "AI 生成";
    btn.disabled = false;
    if (s.generated) {
      await loadTocNav();
      toast(`AI 目录已生成：${s.generated} 条`);
    }
  } catch (_) { /* 静默：下次轮询/加载会再试 */ }
}

function renderFileList(files) {
  const list = $("#file-list");
  list.innerHTML = "";
  if (!files.length) {
    list.appendChild(el("div", "block-empty", "无章节"));
    return;
  }
  for (const f of files) {
    const item = el("div", "file-item");
    item.dataset.id = f.id;
    if (state.filter.file_id === f.id) item.classList.add("active");
    const name = el("div", "fname", f.path.split("/").pop());
    const metaRow = el("div", "fmeta");
    const bar = el("div", "fbar");
    const fill = el("div", "fill");
    fill.style.width = fmtPct(f.done_count, f.block_count);
    bar.appendChild(fill);
    metaRow.appendChild(bar);
    metaRow.appendChild(el("span", "fdone", `${f.done_count}/${f.block_count}`));
    if (f.status === "empty") metaRow.appendChild(el("span", "fempty", "无文字"));
    if (f.error) metaRow.appendChild(el("span", "ferror", "解析错误"));
    item.append(name, metaRow);
    item.onclick = () => {
      state.filter.file_id = f.id;
      state.filter.page = 1;
      $$(".file-item", list).forEach((x) => x.classList.remove("active"));
      item.classList.add("active");
      loadBlocks();
    };
    list.appendChild(item);
  }
}

async function loadBlocks() {
  if (state.loadingBlocks) return;
  state.loadingBlocks = true;
  const { status, kind, file_id, q, page } = state.filter;
  const params = new URLSearchParams({ page, size: 100 });
  if (file_id) params.set("file_id", file_id);
  if (status) params.set("status", status);
  if (kind) params.set("kind", kind);
  if (q) params.set("q", q);
  let data;
  try {
    data = await api(`/projects/${state.pid}/blocks?` + params);
  } catch (e) {
    toast(e.message, true);
    state.loadingBlocks = false;
    return;
  }
  state.blocks = page === 1 ? data.blocks : state.blocks.concat(data.blocks);
  renderBlocks();
  $("#block-meta").textContent = `共 ${data.total} 段`;
  $("#btn-more").style.display = state.blocks.length >= data.total ? "none" : "";
  // 目录导航点击：高亮目标标题块（优先 block_id，退化按文本归一化匹配）
  let hitRow = null;
  if (state.tocBlockId) {
    const bid = state.tocBlockId;
    state.tocBlockId = null;
    hitRow = document.querySelector(`.block-row[data-id="${bid}"]`);
  } else if (state.tocTarget) {
    const target = state.tocTarget;
    state.tocTarget = null;
    const norm = (s) => (s || "").replace(/\s+/g, "").toLowerCase();
    const nt = norm(target);
    hitRow = [...document.querySelectorAll(".block-row")].find((r) => {
      const b = state.blocks.find((x) => x.id == r.dataset.id);
      return b && b.kind !== "img" && norm(b.text) === nt;
    });
  }
  if (hitRow) {
    hitRow.classList.add("toc-hit");
    hitRow.scrollIntoView({ block: "center" });
    setTimeout(() => hitRow.classList.remove("toc-hit"), 2000);
  }
  state.loadingBlocks = false;
}

function renderBlocks() {
  const list = $("#block-list");
  list.innerHTML = "";
  if (!state.blocks.length) {
    list.appendChild(el("div", "block-empty", "没有段落（可切换筛选或搜索）"));
    return;
  }
  for (const b of state.blocks) {
    list.appendChild(renderBlockRow(b));
  }
}

function renderBlockRow(b) {
  if (b.kind === "img") return renderImgRow(b);
  const row = el("div", "block-row" + (b.status === "failed" ? " failed" : ""));
  row.dataset.id = b.id;
  const head = el("div", "block-head");
  head.appendChild(el("span", `st-badge st-${b.status}`, stLabel(b.status)));
  if (b.error) head.appendChild(el("span", "dim", `ⓘ ${b.error}`));
  head.appendChild(el("span", "bpath", `${b.file_path.split("/").pop()} · ${b.el_path}`));
  const actions = el("div", "b-actions");
  const cb = el("input");
  cb.type = "checkbox";
  cb.checked = state.selected.has(b.id);
  cb.onchange = () => {
    if (cb.checked) state.selected.add(b.id);
    else state.selected.delete(b.id);
    $("#btn-retranslate").disabled = state.selected.size === 0;
  };
  actions.appendChild(cb);
  const retr = el("button", "btn small", "重翻");
  retr.onclick = () => patchBlock(b.id, { status: "pending" });
  const conf = el("button", "btn small", "✓ 确认");
  conf.onclick = () => patchBlock(b.id, { status: "confirmed" });
  if (b.status === "confirmed") conf.disabled = true;
  actions.append(retr, conf);
  head.appendChild(actions);

  const src = el("div", "src-text", b.text);
  src.title = "点击展开/收起";
  src.onclick = () => src.classList.toggle("expanded");

  const wrap = el("div", "tr-wrap");
  const ta = el("textarea");
  ta.placeholder = "译文…";
  ta.value = b.translation || "";
  ta.dataset.bid = b.id;
  ta.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" && (ev.ctrlKey || ev.metaKey)) {
      ev.preventDefault();
      saveBlock(b, ta.value);
    }
  });
  const tActions = el("div", "tr-actions");
  const saveBtn = el("button", "btn small primary", "保存");
  saveBtn.onclick = () => saveBlock(b, ta.value);
  tActions.appendChild(saveBtn);
  wrap.append(ta, tActions);
  row.append(head, src, wrap);
  return row;
}

function renderImgRow(b) {
  /* 图片块：缩略图 + OCR 原文（只读）+ 译文编辑 */
  const row = el("div", "block-row img-row" + (b.status === "failed" ? " failed" : ""));
  row.dataset.id = b.id;
  const head = el("div", "block-head");
  head.appendChild(el("span", `st-badge st-${b.status}`, stLabel(b.status)));
  if (b.error) head.appendChild(el("span", "dim", `ⓘ ${b.error}`));
  head.appendChild(el("span", "bpath", `${b.file_path.split("/").pop()} · ${b.img_path || ""}`));
  const actions = el("div", "b-actions");
  const cb = el("input");
  cb.type = "checkbox";
  cb.checked = state.selected.has(b.id);
  cb.onchange = () => {
    if (cb.checked) state.selected.add(b.id);
    else state.selected.delete(b.id);
    $("#btn-retranslate").disabled = state.selected.size === 0;
  };
  actions.appendChild(cb);
  const reOcr = el("button", "btn small", "重新识别");
  reOcr.onclick = async () => {
    try {
      await api(`/projects/${state.pid}/blocks/${b.id}`, {
        method: "PATCH", body: { translation: "", status: "pending", version: b.version },
      });
      b.status = "pending"; b.translation = ""; b.text = ""; b.version += 1;
      row.replaceWith(renderImgRow(b));
      toast("已标记重新识别");
    } catch (e) { toast(e.message, true); }
  };
  const retr = el("button", "btn small", "重翻");
  retr.onclick = () => patchBlock(b.id, { status: "pending" });
  const conf = el("button", "btn small", "✓ 确认");
  conf.onclick = () => patchBlock(b.id, { status: "confirmed" });
  if (b.status === "confirmed") conf.disabled = true;
  actions.append(cb, reOcr, retr, conf);
  head.appendChild(actions);

  const body = el("div", "img-body");
  const thumb = el("div", "img-thumb");
  const imgEl = el("img");
  // 走接口而不是静态目录：source/ 被缓存策略清掉后，接口会按需重建再返回
  imgEl.src = `/api/projects/${state.pid}/image?path=${encodeURIComponent(b.img_path || "")}&page=${b.page_no || 0}`;
  imgEl.onerror = () => { imgEl.style.display = "none"; thumb.appendChild(el("span", "dim", "（图片缺失）")); };
  thumb.appendChild(imgEl);
  const texts = el("div", "img-texts");
  const ocrLabel = el("div", "ocr-label", "OCR 识别原文（只读，可重新识别）");
  const ocrBox = el("textarea");
  ocrBox.className = "ocr-box";
  ocrBox.value = b.text || "";
  ocrBox.readOnly = true;
  const trWrap = el("div", "tr-wrap");
  const ta = el("textarea");
  ta.placeholder = "译文（将嵌入图片下方）…";
  ta.value = b.translation || "";
  ta.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" && (ev.ctrlKey || ev.metaKey)) {
      ev.preventDefault();
      saveBlock(b, ta.value);
    }
  });
  const tActions = el("div", "tr-actions");
  const saveBtn = el("button", "btn small primary", "保存");
  saveBtn.onclick = () => saveBlock(b, ta.value);
  tActions.appendChild(saveBtn);
  trWrap.append(ta, tActions);
  texts.append(ocrLabel, ocrBox, trWrap);
  body.append(thumb, texts);
  row.append(head, body);
  return row;
}

function stLabel(s) {
  return { pending: "待译", translating: "翻译中", done: "已译", confirmed: "已确认", failed: "失败", ocr_done: "已识别" }[s] || s;
}

async function saveBlock(b, text) {
  try {
    await api(`/projects/${state.pid}/blocks/${b.id}`, {
      method: "PATCH",
      body: { translation: text, status: text ? "done" : undefined, version: b.version },
    });
    b.translation = text;
    b.status = text ? "done" : "pending";
    b.version += 1;
    toast("已保存");
    refreshFileProgress();
    if (state.filter.status && state.filter.status !== b.status) {
      state.blocks = state.blocks.filter((x) => x.id !== b.id);
      renderBlocks();
    } else {
      const row = $(`.block-row[data-id="${b.id}"]`);
      if (row) row.replaceWith(renderBlockRow(b));
    }
  } catch (e) {
    toast(e.message, true);
  }
}

async function patchBlock(id, patch) {
  const b = state.blocks.find((x) => x.id === id);
  if (b) patch.version = b.version;
  try {
    await api(`/projects/${state.pid}/blocks/${id}`, { method: "PATCH", body: patch });
    if (b) {
      b.status = patch.status;
      b.version += 1;
      const row = $(`.block-row[data-id="${id}"]`);
      if (row) row.replaceWith(renderBlockRow(b));
    }
    refreshFileProgress();
  } catch (e) {
    toast(e.message, true);
  }
}

async function refreshFileProgress() {
  try {
    const info = await api(`/projects/${state.pid}`);
    renderFileList(info.files);
    state.project = info;
  } catch (_) { /* ignore */ }
}

/* ---------- 翻译控制 ---------- */
async function startTranslate() {
  try {
    await api(`/projects/${state.pid}/translate/start`, { method: "POST", body: {} });
    toast("翻译已启动");
    startStats();
  } catch (e) { toast(e.message, true); }
}

async function pauseTranslate() {
  try {
    await api(`/projects/${state.pid}/translate/pause`, { method: "POST" });
    toast("正在暂停…");
  } catch (e) { toast(e.message, true); }
}

let statsRun = false;
async function startStats() {
  if (statsRun) return;
  statsRun = true;
  const tick = async () => {
    if (!state.pid || parseHash().pid !== state.pid) {
      statsRun = false;
      return;
    }
    try {
      const s = await api(`/projects/${state.pid}/stats`);
      const st = s.stats;
      const imgStats = s.img_stats || { n_img: 0, n_img_ocr: 0 };
      let statText = `已译 ${st.n_done}/${st.n_blocks}（${fmtPct(st.n_done, st.n_blocks)}）${st.n_failed ? ` 失败 ${st.n_failed}` : ""}`;
      if (imgStats.n_img > 0) {
        statText += ` ｜图片 ${imgStats.n_img_ocr}/${imgStats.n_img}`;
      }
      $("#pbar-stats").textContent = statText;
      const t = s.tokens;
      const sCost = await getCostHint(t);
      $("#pbar-tokens").textContent = `tokens ${(t.in / 1000).toFixed(1)}k / ${(t.out / 1000).toFixed(1)}k ${sCost}`;
      const running = s.running;
      const kind = s.task ? s.task.kind : (running ? "translate" : null);
      const btn = $("#btn-translate");
      const ocrBtn = $("#btn-ocr");
      if (kind === "ocr" && running) {
        // 识别运行中：翻译按钮禁用，OCR 按钮变暂停
        btn.disabled = true;
        btn.textContent = "识别中…";
        btn.classList.remove("primary");
        state.ocrRunning = true;
        if (!ocrBtn.hidden) { ocrBtn.textContent = "暂停识别"; ocrBtn.classList.add("primary"); }
      } else {
        state.ocrRunning = false;
        if (!ocrBtn.hidden) { ocrBtn.textContent = "识别图片"; ocrBtn.classList.remove("primary"); }
        if (running) {
          btn.textContent = "暂停";
          btn.classList.remove("primary");
          btn.onclick = pauseTranslate;
        } else {
          btn.textContent = st.n_pending > 0 ? "开始翻译" : "翻译完成";
          btn.disabled = st.n_pending === 0 && st.n_done > 0;
          btn.classList.add("primary");
          btn.onclick = startTranslate;
        }
      }
      const task = s.task ? s.task.last_result : null;
      if (task && task.stopped) {
        toast(task.reason || (task.stopped === "completed" ? (kind === "ocr" ? "图片识别完成" : "翻译完成 🎉") : "已暂停"));
      }
      if (running && document.visibilityState === "visible" && !document.hidden) {
        refreshFileProgress();
      }
    } catch (_) { /* ignore */ }
  };
  await tick();
  state.statsTimer = setInterval(tick, 2000);
}

function stopStats() {
  statsRun = false;
  clearInterval(state.statsTimer);
}

async function getCostHint(t) {
  try {
    const s = await api("/settings");
    const cost = (t.in / 1e6) * (s.price_input || 2) + (t.out / 1e6) * (s.price_output || 8);
    return cost > 0.005 ? `≈ ¥${cost.toFixed(3)}` : "";
  } catch (_) { return ""; }
}

/* ---------- 合成 / 成品定位 ---------- */
async function refreshOutput() {
  try {
    const d = await api(`/projects/${state.pid}/output`);
    const out = d.output;
    const has = !!out;
    $("#btn-open-out").hidden = !has;
    $("#btn-reveal-out").hidden = !has;
    $("#out-sep").hidden = !has;
    $("#btn-download").hidden = !has;
    const pathEl = $("#out-path");
    pathEl.hidden = !has;
    if (has) {
      pathEl.textContent = out.name + `（${fmtSize(out.size)}，${out.mtime}）`;
      pathEl.title = out.path;
      $("#btn-download").href = `/api/projects/${state.pid}/download`;
    }
    return has;
  } catch (_) {
    return false;
  }
}

async function buildEpub() {
  const btn = $("#btn-build");
  btn.disabled = true;
  btn.textContent = "合成中…";
  try {
    const res = await api(`/projects/${state.pid}/build`, { method: "POST", body: {} });
    toast(`✅ 合成成功：${res.summary}`);
    await refreshOutput();
  } catch (e) {
    toast("合成失败：" + e.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = "合成 EPUB";
  }
}

/* ---------- 整章预览 ---------- */
async function openPreview() {
  const fid = state.filter.file_id;
  if (!fid) return;
  try {
    const data = await api(`/projects/${state.pid}/files/${fid}/preview`);
    $("#preview-title").textContent = data.path.split("/").pop();
    const frame = $("#preview-frame");
    frame.innerHTML = "";
    const iframe = el("iframe");
    const doc = `<!DOCTYPE html><html><head><style>body{font-family:Georgia,'Noto Serif SC',serif;margin:24px;max-width:680px;margin:24px auto;line-height:1.7}</style></head><body>${data.html.replace(/<body[^>]*>/i, "").replace(/<\/body>/i, "")}</body></html>`;
    iframe.srcdoc = doc;
    frame.appendChild(iframe);
    $("#preview-backdrop").hidden = false;
  } catch (e) { toast("预览失败：" + e.message, true); }
}

/* ---------- 术语表 ---------- */
async function loadGlossary(q = "") {
  try {
    const data = await api(`/projects/${state.pid}/glossary?q=${encodeURIComponent(q)}&size=500`);
    $("#gl-count").textContent = `共 ${data.total} 条`;
    const body = $("#gl-body");
    body.innerHTML = "";
    for (const g of data.items) {
      const tr = el("tr");
      tr.appendChild(el("td", "", g.term));
      tr.appendChild(el("td", "", g.trans));
      tr.appendChild(el("td", "", g.direction));
      tr.appendChild(el("td", "gl-note", g.note || ""));
      const tdA = el("td");
      const del = el("button", "btn small danger", "删");
      del.onclick = async () => {
        await api(`/projects/${state.pid}/glossary/${g.id}`, { method: "DELETE" });
        loadGlossary($("#gl-search").value);
      };
      tdA.appendChild(del);
      tr.appendChild(tdA);
      body.appendChild(tr);
    }
  } catch (e) { toast(e.message, true); }
}

async function addGlossary() {
  const term = $("#gl-term").value.trim();
  const trans = $("#gl-trans").value.trim();
  if (!term || !trans) { toast("请填写原文与译文", true); return; }
  try {
    await api(`/projects/${state.pid}/glossary`, {
      method: "POST",
      body: { term, trans, direction: $("#gl-direction").value },
    });
    $("#gl-term").value = "";
    $("#gl-trans").value = "";
    loadGlossary($("#gl-search").value);
    toast("已添加");
  } catch (e) { toast(e.message, true); }
}

/* ---------- 设置 ---------- */
async function openSettings() {
  let s;
  try { s = await api("/settings"); } catch (e) { toast(e.message, true); return; }
  const body = $("#settings-body");
  body.innerHTML = "";
  // 翻译引擎选择
  const provRow = el("div", "set-row");
  provRow.appendChild(el("label", "", "翻译引擎"));
  const provSel = el("select");
  provSel.name = "provider";
  for (const [v, label] of [["google", "谷歌翻译（默认）"], ["deepseek", "DeepSeek"], ["lumina", "Lumina（本地）"]]) {
    const opt = el("option", "", label);
    opt.value = v;
    provSel.appendChild(opt);
  }
  provSel.value = ["google", "deepseek", "lumina"].includes(s.provider) ? s.provider : "google";
  provRow.appendChild(provSel);
  body.appendChild(provRow);
  body.appendChild(el("div", "set-hint", "谷歌翻译 = Cloud Translation API v2（官方接口，需 Google API key）；DeepSeek = OpenAI 兼容 LLM 云端 API；Lumina（本地）= 复用 OpenAI 兼容通道连本地 Lumina 服务（127.0.0.1:31821，离线免费）"));
  const rows = [
    ["google_api_key", "Google API Key", "password", "Google Cloud Translation API key（v2），https://console.cloud.google.com 申请", "fld-google"],
    ["google_proxy", "Google 代理（可选）", "text", "留空 = 走系统代理；或填 http://127.0.0.1:7890", "fld-google"],
    ["api_key", "API Key", "password", "LLM 引擎 key；Lumina 本地不校验可留空；留空则用 dsh 凭据（当前来源：" + (s.key_source === "dsh" ? "dsh 凭据文件 ✓" : s.key_source === "settings" ? "设置 ✓" : "未配置") + "）", "fld-llm"],
    ["model", "模型", "text", "默认 deepseek-chat；Lumina 忽略模型名", "fld-llm"],
    ["concurrency", "并发数", "number", "同时进行的请求批数（1-32）"],
    ["batch_size", "批量段数", "number", "每请求翻译的段落数（1-16）"],
    ["temperature", "温度", "number", "DeepSeek 翻译建议 1.3"],
    ["timeout", "超时（秒）", "number", ""],
    ["price_input", "输入单价 ¥/M token", "number", "仅用于费用估算"],
    ["price_output", "输出单价 ¥/M token", "number", "仅用于费用估算"],
    ["ollama_url", "Ollama 地址", "text", "本地图像识别服务（qwen3-vl）"],
    ["ollama_model", "识别模型", "text", "Ollama 中的视觉模型名"],
    ["ocr_dpi", "识别渲染 DPI", "number", "扫描页/画集页渲染分辨率（200 默认）"],
  ];
  // Ollama 测试按钮
  const testOllamaBtn = el("button", "btn small", "测试 Ollama");
  testOllamaBtn.onclick = async () => {
    testOllamaBtn.disabled = true;
    testOllamaBtn.textContent = "测试中…";
    try {
      const res = await api("/settings/test-ollama", { method: "POST", body: {} });
      if (res.ok) {
        testOllamaBtn.textContent = `✓ ${res.version}｜${(res.models || []).join(", ") || "无模型"}`;
      } else {
        testOllamaBtn.textContent = `✗ ${res.error || "未知错误"}`;
      }
    } catch (e) {
      testOllamaBtn.textContent = "✗ 连接失败";
    }
    testOllamaBtn.disabled = false;
  };
  const saveBtn = el("button", "btn primary", "保存设置");
  for (const [key, label, type, hint, group] of rows) {
    const row = el("div", "set-row");
    if (group) row.classList.add(group);
    row.appendChild(el("label", "", label));
    const input = el("input");
    input.type = type;
    input.name = key;
    if (type === "password") {
      input.value = s[key] || "";
      input.placeholder = key === "api_key"
        ? (s.api_key_masked ? s.api_key : "留空使用 dsh 凭据")
        : (s.google_api_key_masked ? s.google_api_key : "必填（默认引擎）");
    } else {
      input.value = s[key] ?? "";
    }
    row.appendChild(input);
    if (key === "api_key" || key === "google_api_key") {
      const test = el("button", "btn small", "测试");
      test.onclick = async () => {
        test.disabled = true;
        test.textContent = "测试中…";
        const body = key === "google_api_key"
          ? { provider: "google", google_api_key: input.value }
          : { provider: provSel.value === "lumina" ? "lumina" : "deepseek", api_key: input.value };
        const res = await api("/settings/test-key", { method: "POST", body });
        test.disabled = false;
        test.textContent = res.ok ? `✓ ${res.model}` : `✗ ${res.error}`;
      };
      row.appendChild(test);
    }
    body.appendChild(row);
    if (hint) {
      const h = el("div", "set-hint", hint);
      if (group) h.classList.add(group);
      body.appendChild(h);
    }
  }
  // 引擎切换：google 组（官方 API）与 LLM 组（DeepSeek/Lumina）字段联动显隐
  const applyProvider = () => {
    const v = provSel.value;
    for (const r of $$(".fld-google", body)) r.style.display = v === "google" ? "" : "none";
    for (const r of $$(".fld-llm", body)) r.style.display = v === "google" ? "none" : "";
  };
  provSel.addEventListener("change", applyProvider);
  applyProvider();
  // 书库多目录：每行一个，保存为数组
  const libRow = el("div", "set-row");
  libRow.appendChild(el("label", "", "书库目录"));
  const libDirs = el("textarea", "");
  libDirs.name = "library_dirs";
  libDirs.rows = 3;
  libDirs.value = (s.library_dirs && s.library_dirs.length ? s.library_dirs : [s.library_dir]).join("\n");
  libRow.appendChild(libDirs);
  body.appendChild(libRow);
  body.appendChild(el("div", "set-hint", "每行一个目录（可多行），导入抽屉从中扫描电子书"));
  const ollamaRow = el("div", "set-row");
  ollamaRow.appendChild(el("label", "", ""));
  ollamaRow.appendChild(testOllamaBtn);
  body.appendChild(ollamaRow);
  body.appendChild(saveBtn);
  saveBtn.onclick = async () => {
    const patch = {};
    for (const input of $$("input[name]", body)) {
      if (input.type === "password" && input.value.startsWith("***")) continue;
      patch[input.name] = input.type === "number" ? Number(input.value) : input.value;
    }
    // 书库多目录：textarea 每行一个 → 数组；library_dir 同步为首目录
    const ta = $("#lib-dirs", body);
    if (ta) {
      const dirs = ta.value.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
      patch.library_dirs = dirs;
      if (dirs.length) patch.library_dir = dirs[0];
    }
    // 翻译引擎
    const sel = $('select[name="provider"]', body);
    if (sel) {
      patch.provider = sel.value;
      // 按引擎自动设定兼容端地址，切换即生效
      if (sel.value === "lumina") patch.api_base = "http://127.0.0.1:31821/v1";
      else if (sel.value === "deepseek") patch.api_base = "https://api.deepseek.com";
    }
    try {
      await api("/settings", { method: "PUT", body: patch });
      toast("设置已保存");
      $("#settings-backdrop").hidden = true;
    } catch (e) { toast(e.message, true); }
  };
  $("#settings-backdrop").hidden = false;
}

/* 释放显存：转发到 Lumina 卸载本地模型 */
async function unloadVram() {
  const btn = $("#btn-unload-vram");
  btn.disabled = true;
  try {
    const r = await api("/lumina/unload", { method: "POST" });
    if (r.ok) {
      toast(r.unloaded ? "已释放显存，下次翻译自动重新加载" : "模型未加载，无需释放");
    } else {
      toast(r.error || "释放失败", true);
    }
  } catch (e) { toast(e.message, true); }
  finally { btn.disabled = false; }
}

/* ---------- 事件绑定 ---------- */
function bindEvents() {
  $("#brand-btn").onclick = () => (location.hash = "#/");
  $("#btn-unload-vram").onclick = unloadVram;
  $("#btn-settings").onclick = openSettings;
  $("#btn-import").onclick = openImport;
  $("#btn-back").onclick = () => (location.hash = "#/");

  $("#btn-translate").onclick = startTranslate;
  $("#btn-build").onclick = buildEpub;
  $("#btn-open-out").onclick = async () => {
    try {
      await api(`/projects/${state.pid}/output/open`, { method: "POST" });
    } catch (e) { toast(e.message, true); }
  };
  $("#btn-reveal-out").onclick = async () => {
    try {
      await api(`/projects/${state.pid}/output/reveal`, { method: "POST" });
    } catch (e) { toast(e.message, true); }
  };
  $("#btn-glossary").onclick = async () => {
    $("#glossary-backdrop").hidden = false;
    loadGlossary();
  };
  $("#btn-preview").onclick = openPreview;
  $("#btn-retranslate").onclick = async () => {
    if (!state.selected.size) { toast("请先勾选要重翻的段落", true); return; }
    try {
      await api(`/projects/${state.pid}/blocks/retranslate`, {
        method: "POST", body: { block_ids: [...state.selected] },
      });
      state.selected.clear();
      $("#btn-retranslate").disabled = true;
      toast("已标记重翻");
      loadBlocks();
    } catch (e) { toast(e.message, true); }
  };
  $("#btn-more").onclick = () => {
    state.filter.page += 1;
    loadBlocks();
  };
  $("#btn-more").style.display = "none";

  // 筛选 chips
  $("#filter-chips").addEventListener("click", (ev) => {
    const chip = ev.target.closest(".chip");
    if (!chip) return;
    state.filter.status = chip.dataset.status || "";
    state.filter.kind = chip.dataset.kind || "";
    state.filter.page = 1;
    $$("#filter-chips .chip").forEach((c) => c.classList.toggle("active", c === chip));
    loadBlocks();
  });

  // 目录导航栏开关 + AI 生成
  const tocPanel = $("#toc-panel");
  $("#btn-toc-open").onclick = () => { tocPanel.hidden = false; };
  $("#btn-toc-toggle").onclick = () => { tocPanel.hidden = true; };
  $("#btn-nav-ai").onclick = startAiNav;

  // OCR 识别按钮（三态：识别中→暂停；否则→启动）
  $("#btn-ocr").onclick = async () => {
    if (state.ocrRunning) {
      try {
        await api(`/projects/${state.pid}/ocr/pause`, { method: "POST" });
        toast("正在暂停识别…");
      } catch (e) { toast(e.message, true); }
      return;
    }
    try {
      await api(`/projects/${state.pid}/ocr/start`, { method: "POST" });
      toast("识别已启动（本地 qwen3-vl，可后台运行）");
      state.ocrRunning = true;
      $("#btn-ocr").textContent = "暂停识别";
    } catch (e) { toast(e.message, true); }
  };

  // 搜索（防抖）
  let debounce = null;
  const searchBlocks = () => {
    clearTimeout(debounce);
    debounce = setTimeout(() => {
      state.filter.q = $("#block-search").value.trim();
      state.filter.page = 1;
      loadBlocks();
    }, 400);
  };
  $("#block-search").addEventListener("input", searchBlocks);
  $("#file-search").addEventListener("input", () => {
    const q = $("#file-search").value.toLowerCase();
    $$("#file-list .file-item").forEach((item) => {
      item.style.display = item.textContent.toLowerCase().includes(q) ? "" : "none";
    });
  });

  // 导入抽屉
  $("#lib-search").addEventListener("input", () => renderLibList($("#lib-search").value));
  $('input[name="way"]').forEach = Array.prototype.forEach;
  $$('input[name="way"]').forEach((r) => {
    r.addEventListener("change", () => {
      const way = $('input[name="way"]:checked').value;
      $("#way-library").hidden = way !== "library";
      $("#way-upload").hidden = way !== "upload";
      $("#import-opts").hidden = true;
      if (way === "library") scanLibrary($("#lib-search").value);
    });
  });
  $("#import-tgt").addEventListener("change", () => { $("#import-detected").textContent = ""; });
  // 导入确认按钮（顶栏导入按钮在抽屉打开时变成确认）
  $("#btn-import").textContent = "＋ 导入电子书";

  // 抽屉/弹窗关闭
  $$("[data-close]").forEach((b) => {
    b.onclick = () => ($(`#${b.dataset.close}-backdrop`).hidden = true);
  });
  $$(".drawer-backdrop, .modal-backdrop").forEach((bd) => {
    bd.addEventListener("click", (ev) => {
      if (ev.target === bd) bd.hidden = true;
    });
  });

  // 术语表
  $("#gl-add").onclick = addGlossary;
  $("#gl-search").addEventListener("input", () => loadGlossary($("#gl-search").value));
  $("#gl-export").onclick = () => { $("#gl-export").href = `/api/projects/${state.pid}/glossary/export`; };
  $("#gl-import").addEventListener("change", async (ev) => {
    const file = ev.target.files[0];
    if (!file) return;
    const fd = new FormData();
    fd.append("file", file);
    try {
      const res = await api(`/projects/${state.pid}/glossary/import`, { method: "POST", body: fd });
      toast(`已导入 ${res.imported} 条术语`);
      loadGlossary($("#gl-search").value);
    } catch (e) { toast("导入失败：" + e.message, true); }
  });

  // 导入确认（双击选中项 或 回车）
  $("#lib-list").addEventListener("dblclick", (ev) => {
    const item = ev.target.closest(".lib-item");
    if (item) { item.onclick(); doImport(); }
  });
  // 点击导入按钮若抽屉开着 → 执行导入
  const origImport = $("#btn-import").onclick;
  $("#btn-import").onclick = (ev) => {
    if (!$("#import-backdrop").hidden) { doImport(); return; }
    origImport.call(null, ev);
  };

  window.addEventListener("hashchange", route);
}

/* ---------- 启动 ---------- */
bindEvents();
route();
