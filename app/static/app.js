// PDF 雙語翻譯：書庫、首次引導、設定、翻譯對話框。閱讀器在 reader.js。
import { Reader } from "/reader.js";
import { autoEnhance } from "/ui-select.js";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const app = $("#app");
autoEnhance(document.body);

// ---------------------------------------------------------------------------
// Per-device UI settings (browser storage)
// ---------------------------------------------------------------------------
const UI_KEY = "pdfzh.ui";
const isNarrow = () => window.matchMedia("(max-width: 760px)").matches;
const ui = Object.assign(
  { theme: "system", fontSize: 15, fontFamily: "book", viewMode: null, tocOpen: true, tocLang: "zh", sideTab: "toc" },
  JSON.parse(localStorage.getItem(UI_KEY) || "{}")
);
if (ui.fontFamily === "system") ui.fontFamily = "book";
function saveUi() {
  localStorage.setItem(UI_KEY, JSON.stringify(ui));
  applyUi();
}
function applyUi() {
  const root = document.documentElement;
  if (ui.theme === "light" || ui.theme === "dark") root.dataset.theme = ui.theme;
  else delete root.dataset.theme;
  root.style.fontSize = ui.fontSize + "px";
  if (ui.fontFamily && ui.fontFamily !== "book") root.dataset.font = ui.fontFamily;
  else delete root.dataset.font;
}
const defaultView = () => ui.viewMode || (isNarrow() ? "trans" : "side");
applyUi();

// ---------------------------------------------------------------------------
// Server access
// ---------------------------------------------------------------------------
async function api(path, opts = {}) {
  const init = { ...opts, headers: { ...(opts.headers || {}) } };
  if (opts.json !== undefined) {
    init.method = init.method || "POST";
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(opts.json);
  }
  let res;
  try {
    res = await fetch(path, init);
  } catch {
    throw new Error("連不上翻譯工具的本機服務。服務可能已經關閉，請重新執行「啟動翻譯工具」。");
  }
  let data = null;
  try { data = await res.json(); } catch { /* empty body */ }
  if (res.status === 401 && data && data.pair) { location.href = "/pair.html"; throw new Error(data.detail); }
  if (!res.ok) throw new Error((data && data.detail) || `服務回應錯誤（${res.status}）`);
  return data;
}

function toast(message, bad = false) {
  const el = document.createElement("div");
  el.className = "toast" + (bad ? " bad" : "");
  el.textContent = message;
  $("#toasts").append(el);
  setTimeout(() => el.remove(), bad ? 7000 : 3500);
}

const S = { server: null, docs: [], queue: 0 };
async function loadState() {
  S.server = await api("/api/state");
  renderServiceChip();
  renderUpdateChip();
}
async function loadDocs() {
  const r = await api("/api/docs");
  S.docs = r.docs;
  S.queue = r.queue;
}

// ---------------------------------------------------------------------------
// Formatting helpers
// ---------------------------------------------------------------------------
const fmtSize = (b) => (b > 1048576 ? (b / 1048576).toFixed(1) + " MB" : Math.max(1, Math.round(b / 1024)) + " KB");
const fmtNum = (n) => Number(n || 0).toLocaleString("zh-TW");
function fmtAgo(ts) {
  if (!ts) return "";
  const s = Date.now() / 1000 - ts;
  if (s < 60) return "剛剛";
  if (s < 3600) return `${Math.floor(s / 60)} 分鐘前`;
  if (s < 86400) return `${Math.floor(s / 3600)} 小時前`;
  if (s < 86400 * 7) return `${Math.floor(s / 86400)} 天前`;
  const d = new Date(ts * 1000);
  return `${d.getMonth() + 1}/${d.getDate()}`;
}
function fmtDate(ts) {
  const d = new Date(ts * 1000);
  return `${d.getFullYear()}/${d.getMonth() + 1}/${d.getDate()}`;
}
const pagesLabel = (spec, total) => (spec ? `第 ${spec.replaceAll(",", "、")} 頁` : `全部 ${total} 頁`);
function usageParts(usage) {
  const out = { total: 0, prompt: 0, completion: 0, cache: 0 };
  for (const u of Object.values(usage || {})) {
    if (!u) continue;
    out.total += u.total || 0; out.prompt += u.prompt || 0; out.completion += u.completion || 0; out.cache += u.cache_hit_prompt || 0;
  }
  return out;
}
const fmtTokens = (n) => (n >= 1e6 ? (n / 1e6).toFixed(2) + " M" : n >= 1e4 ? (n / 1e3).toFixed(1) + " K" : fmtNum(n));
function tokenTotal(usage) {
  if (!usage) return 0;
  return Object.values(usage).reduce((a, u) => a + (u && u.total ? u.total : 0), 0);
}

const JOB_LABEL = {
  preparing: ["準備中", "run"], download_failed: ["下載失敗", "bad"],
  queued: ["排隊中", "run"], running: ["翻譯中", "run"], done: ["已翻譯", "ok"],
  error: ["翻譯失敗", "bad"], cancelled: ["已取消", "warn"], interrupted: ["已中斷", "warn"],
};
function statusPill(doc) {
  const job = doc.job;
  if (!job) return doc.result ? `<span class="pill ok">已翻譯</span>` : `<span class="pill">尚未翻譯</span>`;
  const [label, cls] = JOB_LABEL[job.status] || ["", ""];
  const pct = job.status === "running" ? ` ${Math.round(job.progress || 0)}%` : "";
  return `<span class="pill ${cls}">${label}${pct}</span>`;
}
const isActive = (doc) => doc.job && ["queued", "running", "preparing", "download_failed"].includes(doc.job.status);

// ---------------------------------------------------------------------------
// Icons
// ---------------------------------------------------------------------------
const I = {
  back: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M19 12H5M11 6l-6 6 6 6"/></svg>',
  search: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><circle cx="11" cy="11" r="6.5"/><path d="m16 16 4.5 4.5"/></svg>',
  upload: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 16V4M7 9l5-5 5 5"/><path d="M4 16v3a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-3"/></svg>',
  download: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 4v12M7 11l5 5 5-5"/><path d="M4 20h16"/></svg>',
  book: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 5a2 2 0 0 1 2-2h13v16H6a2 2 0 0 0-2 2z"/><path d="M4 21V5"/></svg>',
};

// ---------------------------------------------------------------------------
// Service selector in the top bar
// ---------------------------------------------------------------------------
function profileDetail(p) {
  if (p.kind === "free") return "免費渠道";
  return `${p.model} · ${p.base_url.replace(/^https?:\/\//, "")}`;
}
function engineLabel(rec) {
  if (!rec) return "";
  const m = (rec.model || "").trim();
  const prof = rec.profile_id && S.server?.profiles.find((p) => p.id === rec.profile_id);
  if (rec.profile_kind === "free" || prof?.kind === "free" || m === "google") {
    return m === "siliconflowfree" ? "SiliconFlow 免費 LLM" : "Google 渠道";
  }
  return m || rec.profile_name || "";
}
function engineSpan(rec) {
  const label = engineLabel(rec);
  if (!label) return "";
  const tip = rec.profile_name && rec.profile_name !== label ? ` title="服務組：${esc(rec.profile_name)}"` : "";
  return `<span${tip}>${esc(label)}</span>`;
}
function renderServiceChip() {
  const chip = $("#service-chip");
  const sel = $("#service-select");
  const profiles = S.server?.profiles || [];
  chip.hidden = !S.server?.setup_done || profiles.length === 0;
  const ordered = orderedProfiles(profiles);
  const chosen = S.server?.active_profile || ordered[0]?.id || "";
  sel.innerHTML = ordered.map((p) => `<option value="${esc(p.id)}" ${p.id === chosen ? "selected" : ""}>${esc(p.name)}${p.kind === "free" ? "（免費備用）" : ""}</option>`).join("");
  if (chosen) sel.value = chosen;
}
// Paid and local models first; free machine translation is the fallback.
function orderedProfiles(profiles) {
  return [...profiles].sort((a, b) => (a.kind === "free") - (b.kind === "free"));
}
$("#service-select").addEventListener("change", async (e) => {
  try {
    S.server = { ...S.server, ...(await api(`/api/profiles/${e.target.value}/activate`, { method: "POST" })) };
    toast(`已改用「${e.target.selectedOptions[0].textContent}」翻譯`);
  } catch (err) { toast(err.message, true); }
});

// ---------------------------------------------------------------------------
// Router
// ---------------------------------------------------------------------------
let current = null; // { name, cleanup }
let lastHash = "#/";
let settingsFrom = "#/"; // settings returns to the page it was opened from
async function route() {
  try { current?.cleanup?.(); } catch (e) { console.error(e); }
  current = null;
  const hash = location.hash || "#/";
  if (hash.startsWith("#/settings") && !lastHash.startsWith("#/settings")) settingsFrom = lastHash.startsWith("#/read/") ? lastHash : "#/";
  lastHash = hash;
  document.body.dataset.route = hash.split("/")[1] || "home";
  if (!S.server) await loadState();
  if (!S.server.setup_done && !hash.startsWith("#/setup")) {
    location.replace("#/setup");
    return;
  }
  const m = hash.match(/^#\/read\/([0-9a-f]{12})/);
  if (m) return showReader(m[1]);
  if (hash.startsWith("#/setup")) return showSetup();
  if (hash.startsWith("#/settings")) return showSettings();
  return showHome();
}
window.addEventListener("hashchange", route);

// ---------------------------------------------------------------------------
// Profile form (used by first-run setup and by settings)
// ---------------------------------------------------------------------------
// Official OpenAI-compatible endpoints. Picking one fills the URL; the user only pastes a key.
const PRESETS = [
  { id: "openai", name: "OpenAI", url: "https://api.openai.com/v1", keyPh: "sk-proj-…", model: "gpt-6-luna",
    keyUrl: "https://platform.openai.com/api-keys" },
  { id: "gemini", name: "Gemini（Google）", url: "https://generativelanguage.googleapis.com/v1beta/openai", keyPh: "AIza… 或 AQ.…", model: "gemini-3.8-flash",
    keyUrl: "https://aistudio.google.com/apikey", hosts: ["generativelanguage.googleapis.com", "aiplatform.googleapis.com"],
    urlNote: "AI Studio 金鑰（AIza 開頭）和 Vertex AI 金鑰（AQ. 開頭）都可以，取得模型清單時會依金鑰自動換成對應網址。" },
  { id: "claude", name: "Claude（Anthropic）", url: "https://api.anthropic.com/v1", keyPh: "sk-ant-api03-…", model: "claude-sonnet-5-5",
    keyUrl: "https://platform.claude.com/keys/api-keys", alias: ["https://api.anthropic.com/v1/"] },
  { id: "deepseek", name: "DeepSeek", url: "https://api.deepseek.com", keyPh: "sk-…", model: "deepseek-flash",
    keyUrl: "https://platform.deepseek.com/api_keys", alias: ["https://api.deepseek.com/v1"] },
  { id: "custom", name: "自訂渠道", url: "", keyPh: "貼上這個服務商給你的 API Key" },
];
const EFFORTS = [["none", "關閉思考"], ["off", "模型預設"], ["minimal", "最低"], ["low", "低"], ["medium", "中"], ["high", "高"]];

function kindChoices(selected) {
  const items = [
    ["api", "自訂 API", "OpenAI 相容格式。譯文品質最好，可以選模型和思考強度，依用量付費。", "推薦"],
    ["free", "免費翻譯", "Google 渠道，不需要金鑰，適合當備用。品質是一般機器翻譯水準。", ""],
    ["local", "本機模型", "LM Studio 或 Ollama，在自己的電腦上跑模型，不會把內容送到外部。", ""],
  ];
  return `<div class="choice-grid" role="group" aria-label="翻譯方式">${items.map(([k, t, d, tag]) => `
    <button type="button" class="choice" data-kind="${k}" aria-pressed="${k === selected}">
      ${tag ? `<span class="tag">${tag}</span>` : ""}
      <span class="title">${t}</span><span class="desc">${d}</span>
    </button>`).join("")}</div>`;
}

/**
 * Mount a profile editor into `host`. Resolves through onSaved(profile).
 * existing: a profile to edit (its key is never sent to the page).
 */
function mountProfileForm(host, { kind, existing = null, onSaved, onCancel, saveLabel = "儲存" }) {
  const st = {
    kind,
    base_url: existing?.base_url || (kind === "local" ? "http://127.0.0.1:1234/v1" : PRESETS[0].url),
    model: existing?.model || "",
    models: [], allModels: [], names: {}, showAll: false,
    effort: existing?.reasoning_effort || "off",
    reasoning: existing ? !!existing.reasoning_supported : null,
    offOk: existing?.reasoning_effort === "none",
    likely: true,
    tested: null, // null | {ok, ...}
    engine: existing?.engine || "google",
    term: existing?.term_extraction === true,
    // Field name stays qps; for API profiles it means concurrent requests (new profiles default to 8).
    qps: existing ? existing.qps || 4 : 8,
    name: existing?.name || "",
    keyLocked: !!existing?.key_hint, // a saved key is never shown again; replace it via "移除並換新"
    busy: false,
  };
  const keyHintFor = (preset) => st.keyLocked ? `已加密儲存（${existing.key_hint}）`
    : (st.kind === "local" ? "本機模型通常不需要，可留空" : preset.keyPh);

  function presetFor(url) {
    const u = (url || "").trim();
    let host = "";
    try { host = new URL(u).hostname; } catch { /* not a URL yet */ }
    return (PRESETS.find((p) => p.url && (p.url === u || p.alias?.includes(u) || p.hosts?.includes(host))) || PRESETS[PRESETS.length - 1]).id;
  }

  function draw() {
    if (st.kind === "free") {
      const engines = [
        ["google", "Google 渠道", "速度快、免金鑰，適合備用。專有名詞多半保留原文；尖峰時可能暫時限流。"],
      ];
      host.innerHTML = `
        <div class="radio-list" role="radiogroup" aria-label="免費渠道">
          ${engines.map(([id, t, d]) => `<label class="radio-item"><input type="radio" name="engine" value="${id}" ${st.engine === id ? "checked" : ""}><span><span class="t">${t}</span><br><span class="d">${d}</span></span></label>`).join("")}
        </div>
        <p class="muted small">沒有 DeepL：DeepL 一定要註冊金鑰（免費方案也要綁信用卡），而且只能逐句翻，不能帶論文標題、章節和術語表。需要高品質譯文時，請改用「連接你的 API」接大型語言模型。</p>
        <div id="pf-result"></div>
        <div class="actions">
          <button type="button" class="btn" id="pf-test">測試</button>
          <span class="spacer"></span>
          ${onCancel ? '<button type="button" class="btn ghost" id="pf-cancel">取消</button>' : ""}
          <button type="button" class="btn primary" id="pf-save">${saveLabel}</button>
        </div>`;
      $$('input[name="engine"]', host).forEach((r) => r.addEventListener("change", () => { st.engine = r.value; st.tested = null; $("#pf-result", host).innerHTML = ""; }));
      $("#pf-test", host).onclick = () => runTest();
      $("#pf-save", host).onclick = () => save();
      if (onCancel) $("#pf-cancel", host).onclick = onCancel;
      return;
    }

    const preset = st.kind === "api" ? (st.preset ||= presetFor(st.base_url)) : null;
    const pr = PRESETS.find((p) => p.id === preset) || PRESETS[PRESETS.length - 1];
    const official = st.kind === "api" && preset !== "custom";
    const modelOptions = (st.showAll ? st.allModels : st.models);
    host.innerHTML = `
      <div class="grid-2">
        ${st.kind === "api" ? `
        <div class="field">
          <label for="pf-preset">服務商</label>
          <select class="select" id="pf-preset">${PRESETS.map((p) => `<option value="${p.id}" ${p.id === preset ? "selected" : ""}>${p.name}</option>`).join("")}</select>
        </div>` : `
        <div class="field">
          <span class="label">偵測本機模型</span>
          <div class="actions"><button type="button" class="btn" id="pf-detect">偵測 LM Studio／Ollama</button><span id="pf-detected" class="small muted"></span></div>
        </div>`}
        <div class="field">
          <label for="pf-url">API 網址</label>
          <input class="input mono" id="pf-url" value="${esc(st.base_url)}" spellcheck="false" autocomplete="off"
            placeholder="${st.kind === "local" ? "http://127.0.0.1:1234/v1" : "https://api.example.com/v1"}" ${official ? "readonly" : ""}>
          <span class="hint">${official ? `${esc(pr.name)} 官方網址，已自動填好。${pr.urlNote ? esc(pr.urlNote) : ""}` : "填服務商提供的網址，通常以 /v1 結尾，不要包含 /chat/completions。"}</span>
        </div>
      </div>
      <div class="grid-2">
        <div class="field">
          <label for="pf-key">API Key</label>
          <div class="input-row">
            <input class="input mono" id="pf-key" type="password" autocomplete="off" spellcheck="false" placeholder="${esc(keyHintFor(pr))}" ${st.keyLocked ? "disabled" : ""}>
            ${st.keyLocked ? '<button type="button" class="btn" id="pf-rekey">移除並換新</button>'
              : `<button type="button" class="btn" id="pf-showkey" aria-pressed="false">顯示</button>${existing?.key_hint ? '<button type="button" class="btn ghost" id="pf-keepkey">保留原本的</button>' : ""}`}
          </div>
          ${pr.keyUrl && st.kind === "api" && !st.keyLocked ? `<span class="hint">到 <a href="${pr.keyUrl}" target="_blank" rel="noopener noreferrer">${esc(pr.name)} 金鑰頁面</a> 建立後貼上。</span>` : ""}
          <span class="hint key-note">金鑰只加密存在這台電腦的 Windows 認證管理員，不在程式資料夾裡，網頁和設定檔都看不到。儲存後無法查看或修改；要更換請按「移除並換新」，貼上新的金鑰再儲存。</span>
        </div>
        <div class="field">
          <label for="pf-name">這組名稱</label>
          <input class="input" id="pf-name" value="${esc(st.name)}" placeholder="${st.kind === "local" ? "例如：LM Studio" : `例如：${esc(pr.id === "custom" ? "學校的 API" : pr.name.replace(/（.*）/, "") + " 主力")}`}" autocomplete="off">
          <span class="hint">用來在書庫上方切換。留空會用模型名稱。</span>
        </div>
      </div>
      <div class="field">
        <label for="pf-model">翻譯模型</label>
        <div class="input-row">
          <select class="select" id="pf-model" data-search="搜尋模型名稱或 ID" ${modelOptions.length ? "" : "disabled"}>
            ${modelOptions.length ? modelOptions.map((m) => `<option value="${esc(m)}" data-name="${esc(st.names[m])}" ${m === st.model ? "selected" : ""}>${esc(m)}</option>`).join("") : `<option>${st.model ? esc(st.model) : "先按「取得模型清單」"}</option>`}
          </select>
          <button type="button" class="btn" id="pf-models">取得模型清單</button>
        </div>
        <div class="input-row">
          <input class="input mono" id="pf-model-manual" aria-label="手動指定模型 ID" placeholder="${st.kind === "local" ? "或手動輸入模型 ID，例如 qwen3-8b" : pr.id === "custom" ? "或手動輸入服務商的模型 ID" : `或手動輸入模型 ID，例如 ${esc(pr.model)}`}" value="${esc(modelOptions.includes(st.model) ? "" : st.model)}" spellcheck="false" autocomplete="off">
        </div>
        ${st.allModels.length > st.models.length ? `<label class="check"><input type="checkbox" id="pf-showall" ${st.showAll ? "checked" : ""}> 顯示全部 ${st.allModels.length} 個模型（含語音、向量等非對話模型）</label>` : ""}
        <span class="hint">${modelOptions.length ? `展開清單可搜尋 ${modelOptions.length} 個模型。手動輸入的 ID 優先。` : "取得模型清單後，可用名稱或 ID 搜尋。請選支援 Chat Completions 的模型。"}</span>
      </div>
      <div id="pf-result"></div>
      <div class="field" id="pf-effort-wrap" ${st.reasoning ? "" : "hidden"}>
        <span class="label">思考強度</span>
        <div class="segmented" role="group" aria-label="思考強度">
          ${EFFORTS.filter(([v]) => v !== "none" || st.offOk || st.effort === "none").map(([v, t]) => `<button type="button" data-effort="${v}" aria-pressed="${st.effort === v}">${t}</button>`).join("")}
        </div>
        <span class="hint">越高通常越精準，但更慢也更花錢。${st.offOk ? "翻譯論文選「關閉思考」最快最省，長論文建議用它；想要更講究的譯法再選「低」。" : "翻譯論文選「低」通常就夠。"}${st.likely ? "" : "<br>這個服務接受了參數，但這個模型可能不會實際使用它。"}</span>
        <div id="pf-effort-note"></div>
      </div>
      <details>
        <summary class="small">進階設定</summary>
        <div class="grid-2" style="margin-top:12px">
          <div class="field">
            <label for="pf-qps">同時送出的請求數</label>
            <input class="input num" id="pf-qps" type="number" min="1" max="50" step="1" value="${st.qps}">
            <span class="hint">一次會把多段文字合併成一個請求；數字越大越快，但太大可能碰到服務商的速率上限。</span>
          </div>
        </div>
        <label class="check" style="margin-top:12px"><input type="checkbox" id="pf-term" ${st.term ? "checked" : ""}> 加強專業術語一致性</label>
        <p class="muted small">翻譯前先分析所選頁面，會增加等待時間與 Token 用量。術語表有助於統一用詞，無法保證譯文更準確。超過 90 秒會略過這一步。</p>
      </details>
      <div class="actions">
        <button type="button" class="btn" id="pf-test">測試連線</button>
        <span class="spacer"></span>
        ${onCancel ? '<button type="button" class="btn ghost" id="pf-cancel">取消</button>' : ""}
        <button type="button" class="btn primary" id="pf-save">${saveLabel}</button>
      </div>`;

    if (st.tested) showTest(st.tested);
    const keyInput = $("#pf-key", host);
    const readFields = () => {
      st.base_url = $("#pf-url", host).value.trim();
      const manual = $("#pf-model-manual", host).value.trim();
      const sel = $("#pf-model", host);
      st.model = manual || (!sel.disabled ? sel.value : "");
      st.name = $("#pf-name", host).value.trim();
      st.qps = Math.min(50, Math.max(1, Math.round(Number($("#pf-qps", host).value) || 8)));
      st.term = $("#pf-term", host).checked;
    };
    st.readFields = readFields;
    st.keyInput = keyInput;
    if (st.kind === "api") {
      $("#pf-preset", host).onchange = (e) => {
        const p = PRESETS.find((x) => x.id === e.target.value);
        readFields();
        st.preset = p.id;
        if (existing?.key_hint) st.keyLocked = false;
        st.base_url = p.url || "";
        st.model = "";
        st.models = []; st.allModels = []; st.tested = null; st.reasoning = null;
        draw();
        if (!p.url) $("#pf-url", host).focus();
      };
    } else {
      $("#pf-detect", host).onclick = async () => {
        const out = $("#pf-detected", host);
        out.textContent = "偵測中…";
        try {
          const r = await api("/api/provider/local");
          if (!r.found.length) { out.textContent = "沒有找到。請確認 LM Studio 已開啟「Local Server」，或 Ollama 正在執行。"; return; }
          readFields();
          st.base_url = r.found[0].base_url;
          const key = keyInput.value; draw(); $("#pf-key", host).value = key;
          $("#pf-detected", host).textContent = `找到 ${r.found.map((f) => f.name).join("、")}`;
          fetchModels();
        } catch (e) { out.textContent = e.message; }
      };
    }
    const rekey = $("#pf-rekey", host);
    if (rekey) rekey.onclick = () => { readFields(); st.keyLocked = false; resetTestState(); draw(); $("#pf-key", host).focus(); };
    const keep = $("#pf-keepkey", host);
    if (keep) keep.onclick = () => { readFields(); st.keyLocked = true; resetTestState(); draw(); };
    const showKey = $("#pf-showkey", host);
    if (showKey) showKey.onclick = (e) => {
      const show = keyInput.type === "password";
      keyInput.type = show ? "text" : "password";
      e.target.textContent = show ? "隱藏" : "顯示";
      e.target.setAttribute("aria-pressed", String(show));
    };
    $("#pf-models", host).onclick = () => fetchModels();
    function resetTest() {
      st.tested = null; st.reasoning = null; st.offOk = false; st.effort = "off";
      $("#pf-result", host).replaceChildren();
      $("#pf-effort-wrap", host).hidden = true;
    }
    $("#pf-model", host).onchange = (e) => { st.model = e.target.value; $("#pf-model-manual", host).value = ""; resetTest(); };
    $("#pf-model-manual", host).oninput = resetTest;
    keyInput.oninput = resetTest;
    $("#pf-url", host).oninput = () => {
      resetTest();
      st.models = []; st.allModels = []; st.names = {}; st.showAll = false;
      const sel = $("#pf-model", host);
      sel.disabled = true;
      sel.replaceChildren(new Option("請重新取得模型清單", ""));
      $("#pf-showall", host)?.closest("label")?.remove();
    };
    const showAll = $("#pf-showall", host);
    if (showAll) showAll.onchange = () => { readFields(); st.showAll = showAll.checked; const key = keyInput.value; draw(); $("#pf-key", host).value = key; };
    $$("[data-effort]", host).forEach((b) => b.onclick = () => {
      st.effort = b.dataset.effort;
      $$("[data-effort]", host).forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
      if (!["off", "low", "none"].includes(st.effort)) checkEffort();
      else $("#pf-effort-note", host).innerHTML = "";
    });
    $("#pf-test", host).onclick = () => runTest();
    $("#pf-save", host).onclick = () => save();
    if (onCancel) $("#pf-cancel", host).onclick = onCancel;
  }

  function resetTestState() { st.tested = null; st.reasoning = null; st.offOk = false; }

  function body() {
    st.readFields?.();
    const b = { kind: st.kind, base_url: st.base_url, model: st.model };
    const key = st.keyInput?.value.trim();
    if (key) b.api_key = key;
    else if (existing && st.keyLocked) b.profile_id = existing.id;
    return b;
  }

  function busy(on, btnId, label) {
    st.busy = on;
    const btn = $(btnId, host);
    if (!btn) return;
    if (on) { btn.dataset.label = btn.textContent; btn.textContent = label; btn.disabled = true; }
    else { btn.textContent = btn.dataset.label || btn.textContent; btn.disabled = false; }
  }

  async function fetchModels() {
    const b = body();
    if (!/^https?:\/\//.test(b.base_url)) { showTest({ ok: false, error: "請先填寫 API 網址，例如 https://api.openai.com/v1" }); return; }
    busy(true, "#pf-models", "讀取中…");
    try {
      const r = await api("/api/provider/models", { json: b });
      if (!r.ok) { showTest(r); return; }
      if (b.base_url !== $("#pf-url", host).value.trim()) return;
      if (r.base_url && r.base_url !== b.base_url) st.base_url = r.base_url; // Gemini: endpoint matching the key
      st.models = r.models; st.allModels = r.all_models; st.names = r.names || {};
      st.tested = null; st.reasoning = null; st.offOk = false; st.effort = "off";
      st.showAll = !r.models.length || (st.showAll && r.all_models.length > r.models.length);
      if (!st.model || !r.all_models.includes(st.model)) st.model = pickModel(r.models);
      const key = st.keyInput.value; draw(); $("#pf-key", host).value = key;
      toast(`已取得 ${r.all_models.length} 個模型，展開清單即可搜尋`);
    } catch (e) { showTest({ ok: false, error: e.message }); }
    finally { busy(false, "#pf-models"); }
  }

  function pickModel(models) {
    // The preset's recommended model wins when the key can use it.
    const want = PRESETS.find((p) => p.id === st.preset)?.model;
    const hit = want && models.find((m) => m === want || m === "google/" + want);
    if (hit) return hit;
    const score = (m) => {
      const v = parseFloat((m.match(/(?:gpt|gemini)-(\d+(?:\.\d+)?)/) || [])[1] || "0");
      return (/^gpt-[\d.]+-mini$/.test(m) ? 1000 : 0) + (/^(google\/)?gemini-[\d.]+-flash$/.test(m) ? 1000 : 0)
        + (/mini|flash/.test(m) ? 100 : 0) - (/lite|preview|nano/.test(m) ? 50 : 0) + v;
    };
    return [...models].sort((a, b) => score(b) - score(a))[0] || "";
  }

  function showTest(r) {
    const box = $("#pf-result", host);
    if (!box) return;
    if (!r) { box.innerHTML = ""; return; }
    if (!r.ok) { box.innerHTML = `<div class="notice bad"><strong>無法使用：</strong>${esc(r.error)}</div>`; return; }
    const lat = r.latency != null ? `回應 ${r.latency} 秒。` : "";
    box.innerHTML = `<div class="notice ok test-result"><span><strong>可以使用。</strong>${lat}${r.note ? esc(r.note) : ""}</span>${r.sample ? `<span class="sample">範例譯文：${esc(r.sample)}</span>` : ""}</div>`;
  }

  async function runTest() {
    const b = st.kind === "free" ? { kind: "free", engine: st.engine } : body();
    if (st.kind !== "free" && !b.model) { showTest({ ok: false, error: "請先選擇或輸入模型" }); return false; }
    busy(true, "#pf-test", "測試中…");
    try {
      const r = await api("/api/provider/test", { json: { ...b, reasoning_effort: st.effort } });
      st.tested = r;
      if (r.ok && st.kind !== "free") {
        if (r.base_url && r.base_url !== st.base_url) st.base_url = r.base_url;
        st.reasoning = !!r.reasoning_supported;
        st.offOk = !!r.reasoning_off_supported;
        st.likely = r.reasoning_likely !== false;
        if (!st.reasoning || (st.effort === "none" && !st.offOk)) st.effort = "off";
        // New profiles start with thinking off when the model allows it: thinking
        // multiplies time and cost on long papers and rarely changes a translation.
        else if (!existing && st.offOk && st.effort === "off") st.effort = "none";
        const key = st.keyInput.value; draw(); $("#pf-key", host).value = key;
        if (r.reasoning_supported && r.effort_ok === false) effortNote(r.effort_note);
      } else showTest(r);
      return r.ok;
    } catch (e) { showTest({ ok: false, error: e.message }); return false; }
    finally { busy(false, "#pf-test"); }
  }

  function effortNote(note) {
    const el = $("#pf-effort-note", host);
    if (el) el.innerHTML = note ? `<div class="notice bad">這個模型不接受「${esc(EFFORTS.find((e) => e[0] === st.effort)?.[1])}」：${esc(note)}</div>` : "";
  }

  async function checkEffort() {
    const el = $("#pf-effort-note", host);
    el.innerHTML = '<div class="notice">確認模型是否接受這個強度…</div>';
    try {
      const r = await api("/api/provider/test", { json: { ...body(), reasoning_effort: st.effort } });
      if (r.ok && r.effort_ok === false) effortNote(r.effort_note);
      else el.innerHTML = r.ok ? '<div class="notice ok">模型接受這個強度。</div>' : `<div class="notice bad">${esc(r.error)}</div>`;
    } catch (e) { el.innerHTML = `<div class="notice bad">${esc(e.message)}</div>`; }
  }

  async function save(force = false) {
    if (st.kind !== "free") st.readFields();
    if (st.kind === "api" && existing?.key_hint && !st.keyLocked && !st.keyInput?.value.trim()) {
      showTest({ ok: false, error: "請貼上新的金鑰，或按「保留原本的」。" });
      return;
    }
    if (!force && !(st.tested && st.tested.ok)) {
      const ok = await runTest();
      if (!ok) {
        const box = $("#pf-result", host);
        const btn = document.createElement("button");
        btn.type = "button"; btn.className = "btn danger"; btn.textContent = "仍要儲存";
        btn.style.marginTop = "8px";
        btn.onclick = () => save(true);
        box.append(btn);
        return;
      }
    }
    const payload = st.kind === "free"
      ? { id: existing?.id, kind: "free", engine: st.engine }
      : { id: existing?.id, kind: st.kind, base_url: st.base_url, model: st.model, name: st.name,
          reasoning_effort: st.effort, reasoning_supported: !!st.reasoning, qps: st.qps, term_extraction: st.term };
    const key = st.keyInput?.value.trim();
    if (key) payload.api_key = key;
    busy(true, "#pf-save", "儲存中…");
    try {
      const saved = await api("/api/profiles", { json: payload });
      await loadState();
      onSaved(saved);
    } catch (e) { showTest({ ok: false, error: e.message }); }
    finally { busy(false, "#pf-save"); }
  }

  draw();
}

// ---------------------------------------------------------------------------
// First-run setup
// ---------------------------------------------------------------------------
function showSetup() {
  let step = 1, kind = "api";
  const draw = () => {
    app.innerHTML = `
      <div class="onboard">
        <ol class="steps" aria-label="設定步驟">
          ${["選擇翻譯方式", "連線設定", "開始使用"].map((t, i) => `<li class="${i + 1 < step ? "done" : ""}" ${i + 1 === step ? 'aria-current="step"' : ""}><span class="n">${i + 1 < step ? "✓" : i + 1}</span>${t}</li>`).join("")}
        </ol>
        ${step === 1 ? `
          <div class="onboard-head">
            <h1>先選一種翻譯方式</h1>
            <p class="muted">之後可以在「設定」新增更多組，並隨時切換。譯文一律輸出為繁體中文（台灣）。</p>
          </div>
          ${kindChoices(kind)}
          <div class="actions"><span class="spacer"></span><button type="button" class="btn primary" id="next">下一步</button></div>
        ` : step === 2 ? `
          <div class="onboard-head">
            <h1>${kind === "api" ? "連接你的 API" : kind === "free" ? "選擇免費渠道" : "連接本機模型"}</h1>
            <p class="muted">${kind === "api" ? "選服務商（OpenAI、Claude、DeepSeek 會自動填好官方網址），貼上金鑰後按「取得模型清單」選模型，再按「測試連線」。測試會送出少量文字，可能產生費用。" : kind === "free" ? "不需要金鑰。免費渠道適合先試用，正式翻論文建議用 API。" : "先在 LM Studio 開啟 Local Server，或啟動 Ollama，再按「偵測」。"}</p>
          </div>
          <div class="panel" id="form"></div>
          <div class="actions"><button type="button" class="btn ghost" id="back">上一步</button></div>
        ` : `
          <div class="onboard-head">
            <h1>設定完成</h1>
            <p class="muted">把 PDF 拖進書庫就能開始。之後要換模型或加一組免費渠道，到右上角「設定」即可。</p>
          </div>
          <div class="panel">
            <p>閱讀時左邊是目錄，中間原文，右邊譯文，兩邊逐頁對齊、一起捲動。下次開啟會自動回到你上次讀到的位置。</p>
          </div>
          <div class="actions"><span class="spacer"></span><button type="button" class="btn primary" id="finish">開始使用</button></div>
        `}
      </div>`;
    if (step === 1) {
      $$(".choice").forEach((c) => c.onclick = () => { kind = c.dataset.kind; $$(".choice").forEach((x) => x.setAttribute("aria-pressed", String(x === c))); });
      $(".choice").focus();
      $("#next").onclick = () => { step = 2; draw(); };
    } else if (step === 2) {
      $("#back").onclick = () => { step = 1; draw(); };
      mountProfileForm($("#form"), { kind, saveLabel: "儲存並繼續", onSaved: () => { step = 3; draw(); } });
    } else {
      $("#finish").onclick = async () => {
        await api("/api/setup/done", { method: "POST" });
        await loadState();
        location.hash = "#/";
      };
    }
  };
  draw();
}

// ---------------------------------------------------------------------------
// Home: recent reading + library
// ---------------------------------------------------------------------------
function readingLine(doc) {
  const r = doc.reading;
  if (!r) return "";
  const section = r.section && !/^第 \d+ 頁$/.test(r.section) ? `讀到「${esc(r.section)}」 · ` : "";
  return `${section}第 ${r.page} / ${doc.pages} 頁`;
}

function recentHtml() {
  const recent = S.docs.filter((d) => d.reading).sort((a, b) => (b.reading.updated_at || 0) - (a.reading.updated_at || 0)).slice(0, 12);
  if (!recent.length) {
    return `<div class="recent-empty small muted">打開過的文件會出現在這裡，並記住你讀到哪一頁、哪一節。</div>`;
  }
  return `<ul class="recent-list">${recent.map((d) => {
    const r = d.reading;
    return `<li><a class="recent" href="#/read/${d.id}">
      <span class="recent-name">${esc(d.name)}</span>
      ${r.section && !/^第 \d+ 頁$/.test(r.section) ? `<span class="recent-where">讀到「${esc(r.section)}」</span>` : ""}
      <span class="recent-foot"><span class="recent-page num">第 ${r.page} 頁<span class="muted"> / 共 ${d.pages} 頁</span></span><span class="recent-time">${fmtAgo(r.updated_at)}</span></span>
    </a></li>`;
  }).join("")}</ul>`;
}

function docRowHtml(d) {
  const job = d.job || {};
  const res = d.result;
  const active = isActive(d);
  const resumable = ["cancelled", "interrupted", "error"].includes(job.status);
  const tokens = tokenTotal(res?.token_usage);
  const up = usageParts(res?.token_usage);
  const resEng = res ? engineSpan(res) : "";
  const jobEng = active ? engineSpan(job) : "";
  const info = res ? `已翻譯${pagesLabel(res.pages, d.pages).replace("全部", "全部")}${resEng ? ` · ${resEng}` : ""} · ${Math.round(res.seconds)} 秒${tokens ? ` · <span class="token-chip" title="輸入 ${fmtNum(up.prompt)}（快取命中 ${fmtNum(up.cache)}）／輸出 ${fmtNum(up.completion)}">${fmtNum(tokens)} token</span>` : res.profile_id && S.server?.profiles.find((p) => p.id === res.profile_id)?.kind === "free" ? " · 免費渠道不計 token" : ""}` : "";
  return `<div class="doc" data-id="${d.id}">
    <div class="doc-main">
      <button type="button" class="doc-title" data-act="open" title="${esc(d.filename)}">${esc(d.name)}</button>
      <div class="doc-meta">${statusPill(d)}${jobEng}<span class="num">${d.pages} 頁</span><span class="num">${fmtSize(d.size)}</span><span>匯入於 ${fmtDate(d.added_at)}</span>${d.reading ? `<span>${readingLine(d)}</span>` : ""}</div>
      ${info ? `<div class="doc-meta">${info}</div>` : ""}
      ${job.status === "download_failed" ? `<div class="doc-error" role="alert">${esc(job.stage)} 下載成功後會自動繼續翻譯。</div>`
        : job.status === "preparing" ? `<div class="doc-meta">${esc(job.stage)}</div>`
        : active ? `<div class="doc-progress"><div class="progress"><span style="width:${job.progress || 0}%"></span></div><span class="stage">${esc(job.stage || "")}</span></div>` : ""}
      ${job.status === "error" && job.error ? `<div class="doc-error">${esc(job.error)}</div>` : ""}
      ${job.glossary_note && (active || job.status === "done") ? `<div class="doc-meta">${esc(job.glossary_note)}</div>` : ""}
      ${job.status !== "error" && resumable && job.stage ? `<div class="doc-meta">${esc(job.stage)}</div>` : ""}
    </div>
    <div class="doc-actions">
      <button type="button" class="btn" data-act="open">${I.book}閱讀</button>
      ${job.status === "download_failed" ? `<button type="button" class="btn primary" data-act="retry-download">重試下載</button>` : ""}
      ${active ? `<button type="button" class="btn" data-act="cancel">取消翻譯</button>`
        : `<button type="button" class="btn ${res ? "" : "primary"}" data-act="translate">${resumable ? "接續翻譯" : res ? "重新翻譯" : "翻譯"}</button>`}
      ${res?.has_mono ? `<button type="button" class="btn" data-act="export">${I.download}字體與下載</button>` : ""}
      ${active ? "" : `<button type="button" class="btn ghost danger" data-act="delete">刪除</button>`}
    </div>
  </div>`;
}

async function retryDownload(button, refresh) {
  button.disabled = true;
  try {
    await api("/api/engine/retry", { method: "POST" });
    await loadState();
    await refresh();
  } catch (err) {
    toast(err.message, true);
  } finally {
    button.disabled = false;
  }
}

function engineBanner() {
  const e = S.server?.engine;
  if (!e || e.ready) return "";
  if (e.error) return `<div class="notice bad">${esc(e.error)} <button type="button" class="btn" id="engine-retry" style="margin-left:8px">重試</button></div>`;
  return `<div class="notice warn">${esc(e.stage || "正在準備版面模型與字型")}。首次準備約需 350 MB 磁碟空間，之後會沿用本機檔案。可以先匯入文件，準備好後會自動開始翻譯。</div>`;
}

let pollTimer = null;
function schedulePoll(fn) {
  clearTimeout(pollTimer);
  const fast = S.docs.some(isActive) || (S.server && !S.server.engine.ready);
  pollTimer = setTimeout(fn, fast ? 1200 : 6000);
}

async function loadUsage() {
  try { S.usage = await api("/api/usage"); } catch { /* optional */ }
}

// Library filter: every word must appear in the name (any order); width, case and spaces ignored.
const normName = (t) => String(t || "").normalize("NFKC").toLowerCase();
function matchDoc(d, q) {
  const hay = normName(`${d.name} ${d.filename || ""}`).replace(/\s+/g, "");
  return normName(q).split(/\s+/).filter(Boolean).every((w) => hay.includes(w));
}
let libQuery = "";

async function showHome() {
  await S.saving;
  await Promise.all([loadDocs(), loadUsage()]);
  let lastHtml = "";
  const touch = window.matchMedia("(pointer: coarse)").matches;
  const draw = () => {
    const all = S.docs;
    const docs = libQuery.trim() ? all.filter((d) => matchDoc(d, libQuery)) : all;
    const html = `
      <div class="home">
        <aside class="home-side" aria-label="最近閱讀">
          <h2 class="side-title">最近閱讀</h2>
          ${recentHtml()}
        </aside>
        <section class="home-main">
          ${engineBanner()}
          <div class="dropzone" id="dropzone" role="button" tabindex="0" aria-label="匯入 PDF">
            <span class="dz-icon">${I.upload}</span>
            <span class="big">${touch ? "點一下選擇 PDF 檔案" : "把 PDF 拖到這裡，或點一下選擇檔案"}</span>
            <span class="small muted">可一次匯入多份 PDF。建議先試翻一頁，對照繁中譯文、圖表和公式。</span>
          </div>
          <div class="library-head">
            <h1>書庫 <span class="muted small num">${libQuery.trim() ? `${docs.length} / ${all.length}` : all.length} 份</span></h1>
            <span class="library-meta">${all.length > 1 ? `<label class="lib-search">${I.search}<input type="search" id="lib-q" placeholder="搜尋書庫" aria-label="依檔名搜尋書庫" value="${esc(libQuery)}" autocomplete="off" spellcheck="false"></label>` : ""}${S.queue ? `<span class="small muted">還有 ${S.queue} 份在排隊</span>` : ""}${(S.usage?.totals.days30?.total ?? S.usage?.totals.month.total) ? `<a class="token-link" href="#/settings/usage" title="查看用量統計">${S.usage?.totals.days30 ? "近 30 天已用" : "本月已用"} <strong class="num">${fmtTokens(S.usage?.totals.days30 ? S.usage.totals.days30.total : S.usage.totals.month.total)}</strong> token</a>` : ""}</span>
          </div>
          ${docs.length ? `<div class="doc-list">${docs.map(docRowHtml).join("")}</div>`
            : all.length ? `<div class="doc-list"><div class="empty"><strong>沒有符合「${esc(libQuery.trim())}」的文件</strong><span>書庫搜尋只比對檔名；要找內文，請打開文件後按放大鏡。</span></div></div>`
            : `<div class="doc-list"><div class="empty"><strong>書庫還是空的</strong><span>匯入第一份 PDF 之後，按「翻譯」就會開始。翻譯在背景進行，可以先開始閱讀原文。</span></div></div>`}
        </section>
      </div>`;
    if (html === lastHtml) return;
    lastHtml = html;
    const focusedAct = document.activeElement?.dataset?.act;
    const focusedId = document.activeElement?.closest?.(".doc")?.dataset.id;
    const qEl = $("#lib-q");
    const qFocus = qEl && document.activeElement === qEl ? [qEl.selectionStart, qEl.selectionEnd] : null;
    app.innerHTML = html;
    if (focusedAct && focusedId) $(`.doc[data-id="${focusedId}"] [data-act="${focusedAct}"]`)?.focus();
    const q = $("#lib-q");
    if (q) {
      if (qFocus) { q.focus(); q.setSelectionRange(...qFocus); }
      q.oninput = () => { libQuery = q.value; draw(); };
      q.onkeydown = (e) => { if (e.key === "Escape" && q.value) { e.preventDefault(); libQuery = ""; draw(); } };
    }
    const dz = $("#dropzone");
    dz.onclick = () => $("#file-input").click();
    dz.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); $("#file-input").click(); } };
    const retry = $("#engine-retry");
    if (retry) retry.onclick = () => retryDownload(retry, refresh);
  };

  app.onclick = async (e) => {
    const btn = e.target.closest("[data-act]");
    if (!btn) return;
    const id = btn.closest(".doc")?.dataset.id;
    const doc = S.docs.find((d) => d.id === id);
    if (!doc) return;
    const act = btn.dataset.act;
    if (act === "open") location.hash = `#/read/${id}`;
    else if (act === "export") openExport(doc, refresh);
    else if (act === "translate") openTranslateDialog(doc, refresh);
    else if (act === "retry-download") await retryDownload(btn, refresh);
    else if (act === "cancel") {
      try { await api(`/api/docs/${id}/cancel`, { method: "POST" }); toast("已送出取消"); refresh(); } catch (err) { toast(err.message, true); }
    } else if (act === "delete") {
      if (btn.dataset.confirm !== "1") {
        btn.dataset.confirm = "1"; btn.textContent = "確定刪除？"; btn.classList.add("solid");
        setTimeout(() => { if (btn.isConnected) { btn.dataset.confirm = ""; btn.textContent = "刪除"; btn.classList.remove("solid"); } }, 4000);
        return;
      }
      try { await api(`/api/docs/${id}`, { method: "DELETE" }); toast(`已刪除「${doc.name}」`); refresh(); } catch (err) { toast(err.message, true); }
    }
  };

  let alive = true;
  async function refresh() {
    if (!alive) return;
    try {
      const wasActive = S.docs.some(isActive);
      await loadDocs();
      if (wasActive && !S.docs.some(isActive)) await loadUsage();
      if (!S.server.engine.ready) await loadState();
      draw();
    } catch (err) { /* keep the last screen; the next poll retries */ }
    schedulePoll(refresh);
  }
  draw();
  schedulePoll(refresh);
  current = { name: "home", refresh, cleanup: () => { alive = false; clearTimeout(pollTimer); app.onclick = null; } };
}

// ---------------------------------------------------------------------------
// Upload (drop anywhere, or the file picker)
// ---------------------------------------------------------------------------
function uploadOne(file, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    const form = new FormData();
    form.append("file", file, file.name);
    xhr.open("POST", "/api/docs");
    xhr.upload.onprogress = (e) => e.lengthComputable && onProgress(e.loaded / e.total);
    xhr.onload = () => {
      let data = null;
      try { data = JSON.parse(xhr.responseText); } catch { /* ignore */ }
      if (xhr.status === 200) resolve(data);
      else reject(new Error((data && data.detail) || `匯入失敗（${xhr.status}）`));
    };
    xhr.onerror = () => reject(new Error("連不上本機服務，匯入失敗"));
    xhr.send(form);
  });
}

async function uploadFiles(files) {
  const pdfs = [...files].filter((f) => /\.pdf$/i.test(f.name) || f.type === "application/pdf");
  if (!pdfs.length) { toast("只能匯入 PDF 檔", true); return; }
  if (location.hash.startsWith("#/read") || location.hash.startsWith("#/settings")) location.hash = "#/";
  let last = null;
  for (const f of pdfs) {
    const t = document.createElement("div");
    t.className = "toast";
    t.textContent = `匯入「${f.name}」… 0%`;
    $("#toasts").append(t);
    try {
      last = await uploadOne(f, (p) => { t.textContent = `匯入「${f.name}」… ${Math.round(p * 100)}%`; });
      t.textContent = `已匯入「${last.name}」，共 ${last.pages} 頁`;
      setTimeout(() => t.remove(), 3000);
    } catch (err) {
      t.remove();
      toast(`${f.name}：${err.message}`, true);
    }
  }
  if (current?.refresh) current.refresh();
  if (last && pdfs.length === 1) {
    const doc = (await api("/api/docs")).docs.find((d) => d.id === last.id);
    if (doc) openTranslateDialog(doc, () => current?.refresh?.());
  }
}

$("#file-input").addEventListener("change", (e) => { uploadFiles(e.target.files); e.target.value = ""; });
let dragDepth = 0;
const hasFiles = (e) => [...(e.dataTransfer?.types || [])].includes("Files");
window.addEventListener("dragenter", (e) => { if (!hasFiles(e)) return; e.preventDefault(); dragDepth++; $("#drag-overlay").hidden = false; });
window.addEventListener("dragover", (e) => { if (hasFiles(e)) e.preventDefault(); });
window.addEventListener("dragleave", (e) => { if (!hasFiles(e)) return; dragDepth = Math.max(0, dragDepth - 1); if (!dragDepth) $("#drag-overlay").hidden = true; });
window.addEventListener("drop", (e) => {
  if (!hasFiles(e)) return;
  e.preventDefault(); dragDepth = 0; $("#drag-overlay").hidden = true;
  if (!S.server?.setup_done) { toast("請先完成翻譯服務設定", true); return; }
  uploadFiles(e.dataTransfer.files);
});

// ---------------------------------------------------------------------------
// Translate dialog
// ---------------------------------------------------------------------------
function openExport(doc, after) {
  const dlg = document.createElement("dialog");
  dlg.className = "sheet export-sheet";
  dlg.setAttribute("aria-labelledby", "export-title");
  const fonts = S.server.pdf_fonts;
  let current = doc.result.font || "auto";
  const activeFont = fonts.find(f => f.id === current);
  let refreshLayout = activeFont?.available && doc.result.style_stats?.layout !== activeFont.layout;
  const busy = isActive(doc);
  dlg.innerHTML = `
    <div class="sheet-body">
      <div class="export-title"><h2 id="export-title">譯文字體與下載</h2>
        <button type="button" class="btn ghost" id="export-close">關閉</button></div>
      <div class="field">
        <label for="pdf-font">譯文字體</label>
        <select id="pdf-font" class="select" ${busy ? "disabled" : ""}>
          ${fonts.map(f => `<option value="${f.id}" ${f.id===current?"selected":""} ${f.available?"":"disabled"}>${esc(f.name)}${f.available?"":"（未安裝）"}</option>`).join("")}
        </select>
        <div id="font-preview" class="font-preview">研究結果與討論</div>
        <span class="hint">${busy ? "翻譯進行中，現在可下載上一次的譯文。" : "換字體會更新閱讀器與兩種 PDF，不會重新翻譯。英文、公式和缺字保留原字體。"}</span>
        <div class="actions" id="font-apply-row" hidden><button type="button" class="btn primary" id="font-apply">套用字體</button></div>
        <span class="small muted" role="status" id="font-status"></span>
      </div>
      <div class="export-options">
        <a class="download-choice" data-kind="mono" href="/api/docs/${doc.id}/file/mono?download=1" download>
          <span class="paper-icon" aria-hidden="true">譯</span>
          <span><strong>下載譯文 PDF</strong><small>維持原本頁寬，每頁只放譯文</small></span>${I.download}</a>
        <a class="download-choice" data-kind="dual" href="/api/docs/${doc.id}/file/dual?download=1" download>
          <span class="paper-icon wide" aria-hidden="true"><span>原</span><span>譯</span></span>
          <span><strong>下載雙語 PDF</strong><small>每頁加寬，左邊原文、右邊譯文</small></span>${I.download}</a>
      </div>
      ${doc.result.pages ? `<span class="small muted">已翻譯第 ${esc(doc.result.pages)} 頁，其餘頁面保留原文。</span>` : ""}
    </div>`;
  document.body.append(dlg);
  const select = $("#pdf-font", dlg), apply = $("#font-apply", dlg);
  const status = $("#font-status", dlg), close = $("#export-close", dlg);
  const update = () => {
    const changed = current !== select.value || (refreshLayout && !busy);
    apply.textContent = refreshLayout && current === select.value
      ? (current === "kai" ? "更新標楷體排版" : "更新 PDF 排版") : "套用字體";
    $("#font-apply-row", dlg).hidden = !changed;
    $("#font-preview", dlg).dataset.face = select.value;
    $(".export-options", dlg).inert = changed;
    status.textContent = changed ? "請先套用字體，再下載更新後的 PDF。" : "";
  };
  select.onchange = update;
  update();
  close.onclick = () => dlg.close();
  dlg.oncancel = e => { if (apply.disabled) e.preventDefault(); };
  dlg.onclose = () => dlg.remove();
  apply.onclick = async () => {
    apply.disabled = select.disabled = close.disabled = true;
    status.textContent = "正在本機更新 PDF，請稍候…";
    try {
      const saved = await api(`/api/docs/${doc.id}/font`, { json: { font: select.value } });
      current = saved.result.font;
      refreshLayout = false;
      update();
      status.textContent = "已套用，現在可以下載或關閉視窗閱讀。";
      after?.();
    } catch (e) { status.textContent = e.message; }
    finally { apply.disabled = select.disabled = close.disabled = false; }
  };
  dlg.showModal();
}

function openTranslateDialog(doc, after) {
  const profiles = orderedProfiles(S.server.profiles);
  if (!profiles.length) { toast("還沒有設定翻譯服務", true); location.hash = "#/settings"; return; }
  const prev = doc.result;
  const job = doc.job || {};
  const resumable = ["cancelled", "interrupted", "error"].includes(job.status);
  const retryFresh = resumable && job.ignore_cache && profiles.some((p) =>
    p.id === job.profile_id && (p.model || p.engine || "") === job.model);
  const defaultSpec = resumable ? (job.remaining_pages || job.requested || job.pages || "") : "";
  const dlg = document.createElement("dialog");
  dlg.className = "sheet";
  const langs = S.server.source_langs;
  const activeId = (resumable && profiles.some((p) => p.id === job.profile_id)) ? job.profile_id : S.server.active_profile;
  dlg.innerHTML = `
    <form method="dialog">
      <div class="sheet-body">
        <h2>翻譯「${esc(doc.name)}」</h2>
        <div class="field">
          <span class="label">範圍</span>
          <label class="check"><input type="radio" name="range" value="all" ${defaultSpec ? "" : "checked"}> 全部 ${doc.pages} 頁</label>
          <label class="check"><input type="radio" name="range" value="some" ${defaultSpec ? "checked" : ""}> 指定頁碼</label>
          <input class="input num" id="tr-pages" placeholder="例如 1-5,8,10-12" value="${esc(defaultSpec)}" ${defaultSpec ? "" : "disabled"}>
        </div>
        <div class="grid-2">
          <div class="field">
            <label for="tr-lang">原文語言</label>
            <select class="select" id="tr-lang">${Object.entries(langs).map(([k, v]) => `<option value="${k}" ${k === (job.lang_in || "en") ? "selected" : ""}>${v}</option>`).join("")}</select>
          </div>
          <div class="field">
            <label for="tr-profile">翻譯服務</label>
            <select class="select" id="tr-profile">${profiles.map((p) => `<option value="${p.id}" ${p.id === activeId ? "selected" : ""}>${esc(p.name)}${p.kind === "free" ? "（免費備用）" : ""}</option>`).join("")}</select>
          </div>
        </div>
        <div class="notice small" id="tr-note" aria-live="polite"></div>
        <label class="check"><input type="checkbox" id="tr-nocache" ${retryFresh ? "checked" : ""}> 略過快取，重翻所選頁面（可能重新計費）</label>
        <div id="tr-error"></div>
      </div>
      <div class="sheet-foot">
        <button type="button" class="btn ghost" value="cancel" id="tr-cancel">取消</button>
        <button type="submit" class="btn primary" id="tr-go">${resumable ? "接續翻譯" : "開始翻譯"}</button>
      </div>
    </form>`;
  document.body.append(dlg);
  const preserveOthers = () => {
    const p = profiles.find((x) => x.id === $("#tr-profile", dlg).value);
    return !!(prev?.has_mono && prev.profile_id === p?.id && prev.model === (p.model || p.engine || "")
      && (prev.lang_in || "en") === $("#tr-lang", dlg).value && $("#tr-nocache", dlg).checked
      && $('input[name="range"]:checked', dlg).value === "some");
  };
  const note = () => {
    const pid = $("#tr-profile", dlg).value;
    const langVal = $("#tr-lang", dlg).value;
    const parts = ["譯文固定輸出為繁體中文（台灣）。"];
    if (langVal === "zh-TW") parts.push("繁體中文原文會直接保留，不呼叫模型、不消耗 token。");
    else if (langVal === "auto") parts.push("會先偵測語言：純繁中直接保留，混雜簡字或簡中轉為台灣繁中。");
    const p = profiles.find((x) => x.id === pid);
    const changed = prev && prev.profile_id === pid && prev.model !== (p?.model || p?.engine || "");
    $("#tr-go", dlg).textContent = preserveOthers() ? "只重翻指定頁" : changed || $("#tr-nocache", dlg).checked ? "重新翻譯選取範圍" : resumable ? "接續翻譯" : "開始翻譯";
    if (preserveOthers()) {
      if (retryFresh && job.remaining_pages && $("#tr-pages", dlg).value.trim() === job.remaining_pages)
        parts.push("已填入上次尚未重翻的頁碼。");
      parts.push("只替換指定頁的譯文，其他頁的譯文會保留。");
    }
    else if (changed) parts.push(prev.model
      ? `模型已從「${esc(prev.model)}」改為「${esc(p.model || p.engine)}」。選取範圍會重新翻譯並取代舊譯本，可能重新計費。`
      : "舊譯本未記錄模型，無法安全接續。這次會重翻選取範圍並取代舊譯本，可能重新計費。");
    else if (prev && prev.profile_id === pid && (prev.lang_in || "en") === $("#tr-lang", dlg).value && !$("#tr-nocache", dlg).checked) parts.push(`之前翻過的${pagesLabel(prev.pages, doc.pages)}會一起保留。未命中快取的段落可能重新計費。`);
    else if (prev) parts.push(`這次的結果會取代之前的譯文（${pagesLabel(prev.pages, doc.pages)}，${esc(engineLabel(prev))}）。`);
    if (p && p.kind === "free") parts.push("免費渠道是一般機器翻譯，專業論文建議用 API。");
    $("#tr-note", dlg).innerHTML = parts.join("<br>");
  };
  note();
  $$('input[name="range"]', dlg).forEach((r) => r.onchange = () => { const some = $('input[name="range"]:checked', dlg).value === "some"; $("#tr-pages", dlg).disabled = !some; if (some) $("#tr-pages", dlg).focus(); note(); });
  $("#tr-profile", dlg).onchange = note;
  $("#tr-lang", dlg).onchange = note;
  $("#tr-nocache", dlg).onchange = note;
  $("#tr-pages", dlg).oninput = note;
  $("#tr-cancel", dlg).onclick = () => dlg.close();
  dlg.addEventListener("close", () => dlg.remove());
  $("form", dlg).onsubmit = async (e) => {
    e.preventDefault();
    const some = $('input[name="range"]:checked', dlg).value === "some";
    const pages = some ? $("#tr-pages", dlg).value.trim() : "all";
    if (some && (!pages || pages.toLowerCase() === "all")) { $("#tr-error", dlg).innerHTML = '<div class="notice bad">請輸入頁碼，例如 1-5,8</div>'; return; }
    $("#tr-go", dlg).disabled = true;
    try {
      const chosen = profiles.find((p) => p.id === $("#tr-profile", dlg).value);
      await api(`/api/docs/${doc.id}/translate`, { json: { pages, expected_model: chosen.model || chosen.engine || "", lang_in: $("#tr-lang", dlg).value, profile_id: $("#tr-profile", dlg).value, ignore_cache: $("#tr-nocache", dlg).checked, preserve_other_pages: preserveOthers() } });
      dlg.close();
      toast("已開始翻譯，可以先去閱讀原文");
      after?.();
    } catch (err) {
      $("#tr-error", dlg).innerHTML = `<div class="notice bad">${esc(err.message)}</div>`;
      $("#tr-go", dlg).disabled = false;
    }
  };
  dlg.showModal();
}

// ---------------------------------------------------------------------------
// Reader route
// ---------------------------------------------------------------------------
// Switch the translation font from the reader. Fonts already prepared switch
// at once; the first use on a long paper re-sets every page and takes longer.
async function applyFont(reader, id, font, quiet = false) {
  const name = (S.server?.pdf_fonts || []).find((f) => f.id === font)?.name || font;
  reader.setFontBusy(true);
  const slow = quiet ? 0 : setTimeout(() => toast(`正在套用「${name}」：第一次要重新排每一頁，之後切換會很快`), 1200);
  try {
    await api(`/api/docs/${id}/font`, { json: { font } });
    await reader.refreshDoc();
    if (!quiet) toast(`已改用「${name}」`);
  } catch (e) {
    if (!quiet) toast(e.message, true);
  } finally {
    clearTimeout(slow);
    reader.setFontBusy(false);
  }
}

async function showReader(id) {
  let doc;
  try { doc = await api(`/api/docs/${id}`); } catch (e) { toast(e.message, true); location.hash = "#/"; return; }
  app.innerHTML = "";
  let saveTimer = null;
  let pending = null;
  const flush = () => {
    if (!pending) return;
    const body = pending; pending = null;
    S.saving = fetch(`/api/docs/${id}/reading`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), keepalive: true }).catch(() => {});
  };
  const reader = new Reader(app, doc, {
    view: doc.reading?.view && !isNarrow() ? doc.reading.view : (isNarrow() ? (doc.reading?.view === "orig" ? "orig" : defaultView()) : defaultView()),
    tocOpen: ui.tocOpen && !isNarrow(),
    narrow: isNarrow(),
    onPosition(pos) {
      pending = pos;
      clearTimeout(saveTimer);
      saveTimer = setTimeout(flush, 700);
    },
    tocLang: ui.tocLang,
    onTocToggle(open) { if (!isNarrow()) { ui.tocOpen = open; saveUi(); } },
    onTocLang(lang) { ui.tocLang = lang; saveUi(); },
    sideTab: ui.sideTab,
    onSideTab(tab) { ui.sideTab = tab; saveUi(); },
    tocWidth: ui.tocWidth,
    onTocWidth(w) { ui.tocWidth = w; saveUi(); },
    fonts: () => S.server?.pdf_fonts || [],
    onFont: (font) => applyFont(reader, id, font),
    onRetryDownload: (btn) => retryDownload(btn, () => reader.refreshDoc()),
    onTranslate: (d) => openTranslateDialog(d, () => reader.refreshDoc()),
    onExport: (d) => openExport(d, () => reader.refreshDoc()),
    fetchDoc: () => api(`/api/docs/${id}`),
  });
  fetch(`/api/docs/${id}/reading`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ...(doc.reading || { page: 1, offset: 0, zoom: "fit", view: reader.view }), opened: true }) }).catch(() => {});
  // The service picker and settings live in the reader's toolbar while reading.
  const upd = $("#update-chip"), chip = $("#service-chip"), gear = $("#settings-link");
  reader.el.slot.append(upd, chip, gear);
  // A translation styled by an older layout version is brought up to date once.
  const r = doc.result, layout = S.server?.pdf_fonts?.[0]?.layout;
  if (r?.has_mono && layout && r.style_stats?.layout !== layout && !isActive(doc)) applyFont(reader, id, r.font || "auto", true);
  const onHide = () => flush();
  window.addEventListener("pagehide", onHide);
  document.addEventListener("visibilitychange", onHide);
  current = {
    name: "reader",
    cleanup: () => {
      clearTimeout(saveTimer); flush();
      window.removeEventListener("pagehide", onHide);
      document.removeEventListener("visibilitychange", onHide);
      $("#topbar").append(upd, chip, gear);
      reader.destroy();
    },
  };
}

// ---------------------------------------------------------------------------
// Settings
// ---------------------------------------------------------------------------
const FONT_CHOICES = [
  ["book", "Noto Sans TC ＋ IBM Plex Sans（內建）"],
  ["noto", "Noto Sans TC（內建）"],
  ["native", "系統字體"],
  ["jhenghei", "微軟正黑體"],
  ["serif", "明體（新細明體／Noto Serif TC）"],
];
const VIEW_CHOICES = [["auto", "自動（電腦左右對照，手機只看譯文）"], ["side", "左右對照"], ["stack", "上下對照"], ["trans", "只看譯文"], ["orig", "只看原文"]];

function usageHtml(u) {
  if (!u || !u.totals.all.jobs) {
    return `<div class="empty"><strong>還沒有用量紀錄</strong><span>用 API 或本機模型翻譯完成後，這裡會列出每次用掉的 token。免費渠道不計 token。</span></div>`;
  }
  const t = u.totals;
  const periods = t.days7 && t.days30
    ? [["days7", "近 7 天"], ["days30", "近 30 天"], ["all", "總計"]]
    : [["month", u.month_label], ["all", "總計"]];
  const stat = (label, x) => `<div class="stat">
    <div class="stat-label">${esc(label)}<span class="num">${fmtNum(x.jobs)} 次</span></div>
    <div class="stat-value num">${fmtNum(x.total)} <small>token</small></div>
    <div class="stat-sub num">輸入 ${fmtNum(x.prompt)}（快取 ${fmtNum(x.cache_hit)}）<br>輸出 ${fmtNum(x.completion)}</div>
  </div>`;
  return `
    <div class="stat-row">${periods.map(([key, label]) => stat(label, t[key])).join("")}</div>
    <div class="table-wrap"><table class="usage-table">
      <thead><tr><th>翻譯服務</th><th>模型</th>${periods.map(([, label]) => `<th class="r">${esc(label)} token</th>`).join("")}</tr></thead>
      <tbody>${u.groups.map((g) => `<tr><td>${esc(g.profile_name)}</td><td class="mono small">${esc(g.model)}</td>${periods.map(([key]) => `<td class="r num">${fmtNum(g[key].total)} <span class="stat-sub">· ${fmtNum(g[key].jobs)} 次</span></td>`).join("")}</tr>`).join("")}</tbody>
    </table></div>
    <details><summary class="small">最近 ${Math.min(20, u.recent.length)} 次翻譯</summary>
      <div class="table-wrap" style="margin-top:10px"><table class="usage-table">
        <thead><tr><th>時間</th><th>文件</th><th>頁數</th><th>服務</th><th class="r">token</th></tr></thead>
        <tbody>${u.recent.map((e) => `<tr><td class="num small">${fmtDate(e.at)} ${new Date(e.at * 1000).toTimeString().slice(0, 5)}</td><td>${esc(e.doc_name)}</td><td class="num small">${e.pages ? esc(e.pages) : "全部"}</td><td class="small">${engineSpan(e)}</td><td class="r num">${e.total ? fmtNum(e.total) : "—"}</td></tr>`).join("")}</tbody>
      </table></div>
    </details>
    <p class="small muted">只統計完成的翻譯。取消或失敗的工作已經用掉的 token 不會記在這裡，實際扣款以服務商後台為準（OpenAI 在 platform.openai.com 的 Usage 頁）。</p>`;
}

async function showSettings() {
  await Promise.all([loadState(), loadUsage()]);
  // Refresh only the download status so an open editor keeps its input.
  const showDownload = () => {
    const el = $("#asset-state");
    if (!el) return;
    const e = S.server.engine;
    el.innerHTML = e.ready ? "已就緒" : e.error
      ? `<span class="pill bad">下載失敗</span> <button type="button" class="btn">重試下載</button>`
      : esc(e.stage || "準備中");
    const retry = $("button", el);
    if (retry) retry.onclick = () => retryDownload(retry, showDownload);
    if (!e.ready) schedulePoll(async () => {
      if (!el.isConnected) return;
      try { await loadState(); } catch { /* next poll retries */ }
      if (el.isConnected) showDownload();
    });
  };
  let editing = null; // { kind, existing }
  const draw = () => {
    const s = S.server;
    app.innerHTML = `
      <div class="container settings">
        <div class="library-head settings-head"><a class="btn ghost back-link" href="${esc(settingsFrom)}">${I.back}<span>${settingsFrom.startsWith("#/read/") ? "返回閱讀" : "回到書庫"}</span></a><h1>設定</h1></div>

        <section class="panel" aria-labelledby="set-services">
          <div class="panel-head"><h2 id="set-services">翻譯服務</h2><span class="small muted">打勾的是目前預設使用的一組</span></div>
          ${s.profiles.length ? `<div class="profile-list">${s.profiles.map((p) => `
            <div class="profile" data-id="${p.id}">
              <input type="radio" name="active" value="${p.id}" ${p.id === s.active_profile ? "checked" : ""} aria-label="設為預設：${esc(p.name)}">
              <div style="min-width:0"><div class="name">${esc(p.name)}</div><div class="detail">${esc(profileDetail(p))}${p.reasoning_supported && p.reasoning_effort !== "off" ? ` · 思考強度 ${esc(EFFORTS.find((x) => x[0] === p.reasoning_effort)?.[1] || "")}` : ""}${p.kind !== "free" ? ` · 金鑰 ${p.has_key ? esc(p.key_hint) : "未設定"}` : ""}</div></div>
              <div class="actions"><button type="button" class="btn" data-act="edit">編輯</button><button type="button" class="btn ghost danger" data-act="del">刪除</button></div>
            </div>`).join("")}</div>` : `<div class="empty"><strong>還沒有翻譯服務</strong></div>`}
          ${editing ? `<div class="panel" id="edit-form-wrap"><div class="panel-head"><h2>${editing.existing ? `編輯「${esc(editing.existing.name)}」` : "新增翻譯服務"}</h2></div>${editing.existing ? "" : kindChoices(editing.kind)}<div id="edit-form"></div></div>`
            : `<div class="actions"><button type="button" class="btn primary" id="add-profile">新增翻譯服務</button></div>`}
        </section>

        <section class="panel" id="usage" aria-labelledby="set-usage">
          <div class="panel-head"><h2 id="set-usage">用量統計</h2><span class="small muted">只算這台電腦送出的翻譯</span></div>
          ${usageHtml(S.usage)}
        </section>

        <section class="panel" aria-labelledby="set-look">
          <div class="panel-head"><h2 id="set-look">外觀與閱讀</h2><span class="small muted">只存在這台裝置的瀏覽器，手機和電腦可以各自設定</span></div>
          <div class="grid-2">
            <div class="field">
              <span class="label">主題</span>
              <div class="segmented" role="group" aria-label="主題">
                ${[["system", "系統預設"], ["light", "淺色"], ["dark", "深色"]].map(([v, t]) => `<button type="button" data-theme-choice="${v}" aria-pressed="${ui.theme === v}">${t}</button>`).join("")}
              </div>
            </div>
            <div class="field">
              <label for="font-size">介面字級：<span class="num" id="font-size-val">${ui.fontSize}px</span></label>
              <input type="range" id="font-size" min="13" max="20" step="1" value="${ui.fontSize}">
              <span class="hint">PDF 頁面本身的大小用閱讀器上方的縮放調整。</span>
            </div>
            <div class="field">
              <label for="font-family">介面字體</label>
              <select class="select" id="font-family">${FONT_CHOICES.map(([v, t]) => `<option value="${v}" ${ui.fontFamily === v ? "selected" : ""}>${t}</option>`).join("")}</select>
            </div>
            <div class="field">
              <label for="view-mode">開啟文件時的閱讀模式</label>
              <select class="select" id="view-mode">${VIEW_CHOICES.map(([v, t]) => `<option value="${v}" ${(ui.viewMode || "auto") === v ? "selected" : ""}>${t}</option>`).join("")}</select>
              <span class="hint">每份文件會記住你上次用的模式。</span>
            </div>
          </div>
        </section>

        <section class="panel" id="lan-panel" aria-labelledby="set-lan"></section>

        <section class="panel" id="update-panel" aria-labelledby="set-update"></section>

        <section class="panel" aria-labelledby="set-about">
          <div class="panel-head"><h2 id="set-about">服務狀態</h2></div>
          <dl class="kv">
            <dt>版本</dt><dd class="num">${esc(s.version)}</dd>
            <dt>版面模型與字型</dt><dd id="asset-state"></dd>
            <dt>金鑰存放</dt><dd>${s.secret_backend === "keyring" ? "Windows 認證管理員" : '<span class="pill warn">無法儲存金鑰</span> 請檢查 Windows 認證管理員'}</dd>
            <dt>資料位置</dt><dd class="mono small" style="word-break:break-all">${esc(s.data_dir)}</dd>
          </dl>
          ${s.client?.local ? `<div class="actions">
            <button type="button" class="btn danger" id="shutdown">關閉服務</button>
            <span class="small muted">關閉後這個分頁就不能用了，要再用請重新執行「啟動翻譯工具」。也可以直接執行「關閉翻譯工具」。</span>
          </div>` : `<p class="small muted">要關閉服務請在電腦上操作。</p>`}
        </section>
      </div>`;

    $$(".usage-table").forEach((table) => {
      const labels = $$("th", table).map((h) => h.textContent);
      $$("tbody tr", table).forEach((row) => $$("td", row).forEach((cell, i) => { cell.dataset.label = labels[i]; }));
    });
    $$('input[name="active"]').forEach((r) => r.onchange = async () => { await api(`/api/profiles/${r.value}/activate`, { method: "POST" }); await loadState(); draw(); toast("已切換預設翻譯服務"); });
    $$(".profile [data-act]").forEach((b) => b.onclick = async () => {
      const id = b.closest(".profile").dataset.id;
      const p = S.server.profiles.find((x) => x.id === id);
      if (b.dataset.act === "edit") { editing = { kind: p.kind, existing: p }; draw(); $("#edit-form-wrap")?.scrollIntoView({ block: "nearest" }); return; }
      if (b.dataset.confirm !== "1") { b.dataset.confirm = "1"; b.textContent = "確定刪除？"; b.classList.add("solid"); return; }
      b.disabled = true;
      try {
        await api(`/api/profiles/${id}`, { method: "DELETE" });
        await loadState(); draw(); toast(`已刪除「${p.name}」，金鑰也一併清除`);
      } catch (err) {
        b.disabled = false;
        b.dataset.confirm = ""; b.textContent = "刪除"; b.classList.remove("solid");
        toast(err.message, true);
      }
    });
    const add = $("#add-profile");
    if (add) add.onclick = () => { editing = { kind: "api", existing: null }; draw(); };
    if (editing) {
      const mount = () => mountProfileForm($("#edit-form"), {
        kind: editing.kind, existing: editing.existing,
        onSaved: (p) => { editing = null; draw(); toast(`已儲存「${p.name}」`); },
        onCancel: () => { editing = null; draw(); },
      });
      $$("#edit-form-wrap .choice").forEach((c) => c.onclick = () => { editing.kind = c.dataset.kind; $$("#edit-form-wrap .choice").forEach((x) => x.setAttribute("aria-pressed", String(x === c))); mount(); });
      mount();
    }
    $$("[data-theme-choice]").forEach((b) => b.onclick = () => { ui.theme = b.dataset.themeChoice; saveUi(); $$("[data-theme-choice]").forEach((x) => x.setAttribute("aria-pressed", String(x === b))); });
    $("#font-size").oninput = (ev) => { ui.fontSize = Number(ev.target.value); $("#font-size-val").textContent = ui.fontSize + "px"; saveUi(); };
    $("#font-family").onchange = (ev) => { ui.fontFamily = ev.target.value; saveUi(); };
    $("#view-mode").onchange = (ev) => { ui.viewMode = ev.target.value === "auto" ? null : ev.target.value; saveUi(); };
    showDownload();
    mountLan($("#lan-panel"));
    mountUpdate($("#update-panel"));
    const sd = $("#shutdown");
    if (sd) sd.onclick = async () => {
      if (sd.dataset.confirm !== "1") { sd.dataset.confirm = "1"; sd.textContent = "確定關閉？"; sd.classList.add("solid"); return; }
      try { await api("/api/shutdown", { method: "POST" }); } catch { /* server is going away */ }
      document.body.innerHTML = `<div class="closed-screen"><div><h1>服務已關閉</h1><p class="muted">可以關掉這個分頁了。要再使用，請重新執行「啟動翻譯工具」。</p></div></div>`;
    };
  };
  draw();
  if (location.hash === "#/settings/usage") $("#usage")?.scrollIntoView({ block: "start" });
}

// ---- LAN access (settings panel) ------------------------------------------------
let lanTimer = 0;

async function mountLan(el) {
  clearInterval(lanTimer);
  if (!el) return;
  const head = `<div class="panel-head"><h2 id="set-lan">手機連線</h2><span class="small muted">手機和電腦連同一個 Wi-Fi，就能用手機看書庫、閱讀譯文、匯入 PDF</span></div>`;
  if (!S.server.client?.local) {
    el.innerHTML = `${head}<p class="small muted">你現在是用「${esc(S.server.client?.device || "其他裝置")}」連線。檔案都存在電腦上；開關手機連線和配對新裝置要在電腦上操作。</p>`;
    return;
  }
  let st;
  try { st = await api("/api/lan"); } catch (e) { el.innerHTML = `${head}<p class="small">${esc(e.message)}</p>`; return; }
  let known = st.devices.length;
  // While this panel is open on the PC, keep one valid code so the QR always works.
  const ensureCode = async () => {
    if (!st.enabled || !st.running || (st.code && st.code.expires - Date.now() / 1000 > 5)) return false;
    try { st = { ...st, ...(await api("/api/lan/code", { method: "POST" })) }; return true; } catch { return false; }
  };
  await ensureCode();

  const fwNote = (fw) => {
    if (!fw) return "";
    const notes = [];
    if (fw.state === "blocked") notes.push(`<strong>Windows 防火牆擋住了這個程式，手機會連不上。</strong>請按開始，搜尋「允許應用程式通過 Windows 防火牆」，按「變更設定」，找到 python（這個資料夾 runtime 裡的那一個），勾選「私人」後按確定，再回來按「重新檢查」。`);
    else if (fw.state === "none") notes.push(`第一次開啟時 Windows 會跳出「Windows 安全性警訊」，請勾選「私人網路」並按「允許存取」。如果沒看到，看看工作列有沒有閃爍的視窗。`);
    if (fw.state !== "allowed" && fw.network === "Public") notes.push(`這台電腦連的網路被 Windows 設為「公用網路」，手機通常連不上。到「設定 → 網路和網際網路 → Wi-Fi → 這個網路的內容」改成「私人網路」。`);
    return notes.length ? `<div class="lan-warn small">${notes.map((n) => `<p>${n}</p>`).join("")}<button type="button" class="btn" data-lan-act="recheck">重新檢查</button></div>` : "";
  };

  const render = () => {
    if (!el.isConnected) { clearInterval(lanTimer); return; }
    const code = st.code;
    const left = code ? Math.max(0, Math.round(code.expires - Date.now() / 1000)) : 0;
    const on = st.enabled;
    el.innerHTML = `${head}
      <div class="segmented" role="group" aria-label="手機連線">
        <button type="button" data-lan-set="0" aria-pressed="${!on}">關閉</button>
        <button type="button" data-lan-set="1" aria-pressed="${on}">開啟</button>
      </div>
      ${on && !st.running ? `<p class="small"><span class="pill bad">無法啟動</span> ${esc(st.error || "請重新啟動翻譯工具再試")}</p>` : ""}
      ${on && st.running && !st.urls.length ? `<p class="small"><span class="pill warn">找不到網路</span> 這台電腦目前沒有連上 Wi-Fi 或區域網路。</p>` : ""}
      ${on && st.running && st.urls.length ? `
        <div class="lan-grid">
          <div class="lan-qr" aria-label="手機掃描這個 QR Code 連線">${st.qr}</div>
          <div class="lan-info">
            <ol class="lan-steps">
              <li>手機連上和這台電腦相同的 Wi-Fi</li>
              <li>用手機相機掃左邊的 QR Code，就會自動配對並開啟書庫</li>
              <li>配對過的手機之後直接開這個網址就好，可以加到主畫面</li>
            </ol>
            <div class="lan-url"><span class="mono">${esc(st.urls[0])}</span><button type="button" class="btn ghost" data-lan-act="copy">複製網址</button></div>
            <div class="lan-code">
              ${code && left > 0 ? `<span class="small muted">手動輸入時的配對碼</span>
                <span class="digits num" aria-label="配對碼 ${code.code.split("").join(" ")}">${code.code.slice(0, 3)}<i></i>${code.code.slice(3)}</span>
                <span class="small muted num" id="lan-left">${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")} 後換新</span>
                <button type="button" class="btn ghost" data-lan-act="code">換一組</button>`
              : `<span class="small muted">正在產生配對碼…</span>`}
            </div>
            ${st.urls.length > 1 ? `<p class="small muted">連不上時也可以試：${st.urls.slice(1).map((u) => `<span class="mono">${esc(u)}</span>`).join("、")}</p>` : ""}
          </div>
        </div>
        ${fwNote(st.firewall)}` : ""}
      ${st.devices.length ? `
        <h3 class="lan-sub">已配對的裝置</h3>
        <div class="profile-list">${st.devices.map((d) => `
          <div class="profile" data-dev="${esc(d.id)}">
            <div style="min-width:0"><div class="name">${esc(d.name)}</div><div class="detail">上次使用 ${esc(fmtAgo(d.last_seen))}${d.ip ? ` · ${esc(d.ip)}` : ""}</div></div>
            <div class="actions"><button type="button" class="btn ghost danger" data-lan-act="remove">移除</button></div>
          </div>`).join("")}</div>
        <p class="small muted">移除後那台裝置要重新掃碼才能連線。</p>` : on ? `<p class="small muted">還沒有配對過的裝置。</p>` : `<p class="small muted">開啟後，同一個 Wi-Fi 的手機掃 QR Code 就能連線。沒配對的裝置連不進來。</p>`}`;

    $$("[data-lan-set]", el).forEach((b) => b.onclick = async () => {
      const want = b.dataset.lanSet === "1";
      if (want === st.enabled) return;
      b.disabled = true;
      try { st = await api("/api/lan", { json: { enabled: want } }); known = st.devices.length; await ensureCode(); }
      catch (e) { toast(e.message, true); }
      render();
    });
    $$("[data-lan-act]", el).forEach((b) => b.onclick = async () => {
      const act = b.dataset.lanAct;
      try {
        if (act === "copy") { await navigator.clipboard.writeText(st.urls[0]); toast("已複製網址"); return; }
        if (act === "code") st = { ...st, ...(await api("/api/lan/code", { method: "POST" })) };
        if (act === "recheck") { b.disabled = true; b.textContent = "檢查中…"; st = await api("/api/lan"); }
        if (act === "remove") {
          if (b.dataset.confirm !== "1") { b.dataset.confirm = "1"; b.textContent = "確定移除？"; b.classList.add("solid"); return; }
          const id = b.closest("[data-dev]").dataset.dev;
          st = { ...st, ...(await api(`/api/lan/devices/${id}`, { method: "DELETE" })) };
          toast("已移除裝置");
        }
        known = st.devices.length;
      } catch (e) { toast(e.message, true); }
      render();
    });
  };
  render();

  // While a pairing code is shown, notice a phone pairing and count the code down.
  let tick = 0;
  lanTimer = setInterval(async () => {
    if (!el.isConnected) { clearInterval(lanTimer); return; }
    if (!st.enabled || !st.running) return;
    if (!st.code || st.code.expires - Date.now() / 1000 <= 5) { if (await ensureCode()) render(); return; }
    const left = Math.max(0, Math.round(st.code.expires - Date.now() / 1000));
    const out = $("#lan-left", el);
    if (out) out.textContent = `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")} 後換新`;
    if (++tick % 3) return;
    try {
      const fresh = await api("/api/lan?fw=0");
      const paired = fresh.devices.length > known;
      // The server may have restarted or the code been used; never show a stale code.
      if (paired || fresh.code?.code !== st.code?.code || fresh.running !== st.running) {
        if (paired) toast(`已配對：${fresh.devices[fresh.devices.length - 1].name}`);
        st = { ...fresh, firewall: st.firewall }; known = st.devices.length;
        await ensureCode(); render();
      }
    } catch { /* keep the panel as is */ }
  }, 1000);
}

// ---------------------------------------------------------------------------
// Updates: top-bar notice, changelog dialog, settings panel, result after restart
// ---------------------------------------------------------------------------
const UPDATE_STEP = { downloading: "下載中", verifying: "核對檔案指紋", ready: "已下載並驗證" };

// Release notes are short Markdown: headings, bullets, `code`, **bold**, links.
function mdLite(text) {
  const inline = (s) => esc(s)
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/\[([^\]]+)\]\((https:\/\/[^)\s]+)\)/g, (_, t, u) => `<a href="${u}" target="_blank" rel="noopener noreferrer">${t}</a>`);
  const out = [];
  let list = false;
  for (const raw of String(text || "").split(/\r?\n/)) {
    const line = raw.trim();
    const item = line.match(/^[-*]\s+(.*)$/);
    if (!item && list) { out.push("</ul>"); list = false; }
    if (!line) continue;
    if (item) { if (!list) { out.push("<ul>"); list = true; } out.push(`<li>${inline(item[1])}</li>`); continue; }
    const head = line.match(/^#{1,6}\s+(.*)$/);
    out.push(head ? `<h4>${inline(head[1])}</h4>` : `<p>${inline(line)}</p>`);
  }
  if (list) out.push("</ul>");
  return out.join("");
}

function changelogHtml(notes) {
  if (!notes?.length) return `<p class="small muted">這一版沒有附更新說明。</p>`;
  return `<div class="changelog">${notes.map((n) => `
    <section><div class="changelog-ver"><strong class="num">v${esc(n.version)}</strong>${n.date ? `<span class="small muted">${esc(String(n.date).slice(0, 10).replaceAll("-", "/"))}</span>` : ""}</div>
    ${mdLite(n.notes) || `<p class="small muted">沒有說明。</p>`}</section>`).join("")}</div>`;
}

function updateSummary(u) {
  return { available: u.latest?.version || null, skipped: !!u.skipped, result: u.result?.status || null };
}

let resultShown = false;
function renderUpdateChip() {
  const chip = $("#update-chip");
  if (!chip) return;
  const u = S.server?.update;
  const show = !!(u?.available && !u.skipped && S.server.client?.local);
  chip.hidden = !show;
  if (show) {
    chip.innerHTML = `${I.download}<span>新版 <span class="num">${esc(u.available)}</span></span>`;
    chip.title = `有新版本 ${u.available}，按一下看更新內容`;
    chip.onclick = () => openUpdateDialog();
  }
  if (!resultShown && S.server?.client?.local && (u?.result === "ok" || u?.result === "failed")) {
    resultShown = true;
    openUpdateResult();
  }
}

// The server checks GitHub shortly after starting; pick that up without a reload.
async function refreshUpdate() {
  try {
    const u = await api("/api/update");
    if (S.server) { S.server.update = updateSummary(u); renderUpdateChip(); }
    return u;
  } catch { return null; }
}
setTimeout(refreshUpdate, 15000);
setInterval(refreshUpdate, 30 * 60 * 1000);

async function openUpdateResult() {
  const u = await refreshUpdate();
  const r = u?.result;
  if (!r || !["ok", "failed"].includes(r.status)) return;
  const ok = r.status === "ok";
  const dlg = document.createElement("dialog");
  dlg.className = "sheet update-sheet";
  dlg.setAttribute("aria-labelledby", "update-result-title");
  dlg.innerHTML = `
    <div class="sheet-body">
      <div class="export-title"><h2 id="update-result-title">${ok ? `已更新到 ${esc(r.to)}` : "這次更新沒有完成"}</h2></div>
      ${ok ? `<div class="notice ok">從 ${esc(r.from)} 更新到 ${esc(r.to)}。書庫、設定和金鑰都沿用原本的。</div>`
        : `<div class="notice bad">${esc(r.message || "新版沒有正常啟動，已還原。")}<br>目前仍是 ${esc(u.current)}，可以照常使用。</div>`}
      ${ok ? `<div><div class="label small">這次更新的內容</div>${changelogHtml(r.notes)}</div>` : `<p class="small muted">詳細紀錄在 data\\logs\\update.log。可以稍後在「設定」→「軟體更新」再試一次，或到 <a href="${esc(u.releases_url)}" target="_blank" rel="noopener noreferrer">GitHub 發布頁</a>手動下載。</p>`}
    </div>
    <div class="sheet-foot"><button type="button" class="btn primary" id="update-result-ok" autofocus>知道了</button></div>`;
  document.body.append(dlg);
  const done = async () => {
    try { const s = await api("/api/update/dismiss", { method: "POST" }); if (S.server) { S.server.update = updateSummary(s); renderUpdateChip(); } } catch { /* shown again next time */ }
  };
  $("#update-result-ok", dlg).onclick = () => dlg.close();
  dlg.onclose = () => { dlg.remove(); done(); };
  dlg.showModal();
}

async function openUpdateDialog() {
  let u;
  try { u = await api("/api/update"); } catch (e) { toast(e.message, true); return; }
  if (!u.latest) { toast("目前已是最新版本"); return; }
  const dlg = document.createElement("dialog");
  dlg.className = "sheet update-sheet";
  dlg.setAttribute("aria-labelledby", "update-title");
  document.body.append(dlg);
  let timer = 0, applying = false;
  const draw = () => {
    const L = u.latest, d = u.download;
    const mine = d.version === L.version;
    const busy = mine && ["downloading", "verifying"].includes(d.status);
    const pct = d.total ? Math.min(100, Math.round((d.received / d.total) * 100)) : 0;
    const noAsset = !L.asset || !L.asset.sha256;
    const keep = [$(".sheet-body", dlg)?.scrollTop || 0, $(".changelog", dlg)?.scrollTop || 0];
    dlg.innerHTML = `
      <div class="sheet-body">
        <div class="export-title"><h2 id="update-title">有新版本 ${esc(L.version)}</h2>
          <button type="button" class="btn ghost" id="update-close" ${applying ? "disabled" : ""}>關閉</button></div>
        <div class="small muted">目前版本 <span class="num">${esc(u.current)}</span> → 新版本 <span class="num">${esc(L.version)}</span>${L.asset?.size ? `，下載約 ${fmtSize(L.asset.size)}` : ""}</div>
        <div><div class="label small">更新內容</div>${changelogHtml(L.notes)}</div>
        ${noAsset ? `<div class="notice warn">這一版沒有可自動安裝的檔案，請到 <a href="${esc(L.url)}" target="_blank" rel="noopener noreferrer">GitHub 發布頁</a>手動下載。</div>`
          : !u.can_apply ? `<div class="notice warn">${esc(u.blocked)}</div>`
          : `<div class="notice">更新只換程式檔，書庫、設定、金鑰和執行環境都保留。更新時服務會重新啟動約半分鐘，這個分頁會自動重新連上。舊版程式檔會先備份，新版沒有正常啟動就自動還原。</div>`}
        ${busy || (mine && d.status === "ready") ? `<div class="update-progress"><div class="progress"><span style="width:${d.status === "downloading" ? pct : 100}%"></span></div>
          <span class="small muted num">${UPDATE_STEP[d.status]}${d.status === "downloading" && d.total ? ` ${fmtSize(d.received)} / ${fmtSize(d.total)}` : ""}</span></div>` : ""}
        ${mine && d.status === "error" ? `<div class="notice bad">${esc(d.error)}</div>` : ""}
      </div>
      <div class="sheet-foot">
        <button type="button" class="btn ghost" id="update-skip" ${busy || applying ? "disabled" : ""}>略過這一版</button>
        <span class="spacer"></span>
        ${noAsset ? `<a class="btn primary" href="${esc(L.url)}" target="_blank" rel="noopener noreferrer">開啟發布頁</a>`
          : `<button type="button" class="btn primary" id="update-go" ${!u.can_apply || busy || applying ? "disabled" : ""}>${applying ? "正在重新啟動…" : busy ? "下載中…" : mine && d.status === "error" ? "重試" : "下載並更新"}</button>`}
      </div>`;
    $(".sheet-body", dlg).scrollTop = keep[0];
    const log = $(".changelog", dlg);
    if (log) log.scrollTop = keep[1];
    $("#update-close", dlg).onclick = () => dlg.close();
    $("#update-skip", dlg).onclick = async () => {
      try { const s = await api("/api/update/settings", { json: { skip: L.version } }); S.server.update = updateSummary(s); renderUpdateChip(); toast(`已略過 ${L.version}，有更新的版本時會再通知`); dlg.close(); }
      catch (e) { toast(e.message, true); }
    };
    const go = $("#update-go", dlg);
    if (go) go.onclick = async () => {
      try { u = await api("/api/update/download", { method: "POST" }); draw(); poll(); }
      catch (e) { toast(e.message, true); u = (await refreshUpdate()) || u; draw(); }
    };
  };
  const apply = async () => {
    applying = true; draw();
    try { await api("/api/update/apply", { method: "POST" }); }
    catch (e) { applying = false; toast(e.message, true); u = (await refreshUpdate()) || u; draw(); return; }
    showUpdating(u.current, u.latest.version);
  };
  const poll = () => {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      if (!dlg.isConnected) return;
      try { u = await api("/api/update"); } catch { poll(); return; }
      const d = u.download;
      if (d.version === u.latest?.version && d.status === "ready") { draw(); return apply(); }
      draw();
      if (["downloading", "verifying"].includes(d.status)) poll();
    }, 600);
  };
  dlg.oncancel = (e) => { if (applying) e.preventDefault(); };
  dlg.onclose = () => { clearTimeout(timer); dlg.remove(); };
  draw();
  if (["downloading", "verifying"].includes(u.download.status)) poll();
  dlg.showModal();
}

// The server is restarting; wait for it and reload into whichever version came up.
function showUpdating(from, to) {
  window.removeEventListener("hashchange", route);
  try { current?.cleanup?.(); } catch { /* the page is being replaced */ }
  current = null;
  document.querySelectorAll("dialog").forEach((d) => d.remove());
  document.body.innerHTML = `<div class="closed-screen"><div class="update-wait">
    <h1>正在更新到 ${esc(to)}</h1>
    <p class="muted" id="update-wait-msg">服務正在重新啟動，好了會自動重新載入這個分頁。</p>
    <div class="progress indeterminate"><span></span></div>
    <p class="small muted">桌面上會出現「PDF 雙語翻譯工具（更新中）」視窗顯示進度，不用動它。</p></div></div>`;
  const started = Date.now();
  let seen = false;
  const tick = async () => {
    try {
      const res = await fetch("/api/health", { cache: "no-store" });
      const h = await res.json();
      // replaceState does not fire hashchange, so no view renders into the replaced page.
      if (h.version !== from || seen) { history.replaceState(null, "", location.pathname); location.reload(); return; }
    } catch { seen = true; /* old server gone; keep waiting for the new one */ }
    const msg = $("#update-wait-msg");
    if (msg && Date.now() - started > 4 * 60 * 1000) {
      msg.textContent = "等待時間比平常久。請看桌面上的更新視窗；如果它已經關閉，執行「啟動翻譯工具」即可。";
    }
    setTimeout(tick, 1500);
  };
  setTimeout(tick, 2000);
}

function updatePanelHtml(u) {
  const L = u.latest;
  const status = u.error ? `<span class="pill warn">無法檢查</span> <span class="small muted">${esc(u.error)}</span>`
    : L ? `<span class="pill run">有新版 ${esc(L.version)}</span>${u.skipped ? ` <span class="small muted">（已略過）</span>` : ""}`
    : u.checked_at ? `<span class="pill ok">已是最新版本</span>` : `<span class="small muted">還沒檢查</span>`;
  return `
    <div class="panel-head"><h2 id="set-update">軟體更新</h2><span class="small muted">從 GitHub 發布頁取得新版，只換程式檔，書庫與設定保留</span></div>
    <dl class="kv">
      <dt>目前版本</dt><dd class="num">${esc(u.current)}</dd>
      <dt>狀態</dt><dd>${status}</dd>
      <dt>上次檢查</dt><dd>${u.checked_at ? esc(fmtAgo(u.checked_at)) : "—"}</dd>
    </dl>
    ${S.server.client?.local ? `
    <label class="check"><input type="checkbox" id="update-auto" ${u.auto ? "checked" : ""}><span>自動檢查新版本（啟動時和每 12 小時查一次 GitHub，有新版會在右上角提示，不會自動安裝）</span></label>
    ${!u.can_apply && u.blocked && L ? `<div class="notice warn">${esc(u.blocked)}</div>` : ""}
    <div class="actions">
      <button type="button" class="btn" id="update-check" ${u.checking ? "disabled" : ""}>${u.checking ? "檢查中…" : "檢查更新"}</button>
      ${L ? `<button type="button" class="btn primary" id="update-open">查看更新內容</button>` : ""}
      <a class="btn ghost" href="${esc(u.releases_url)}" target="_blank" rel="noopener noreferrer">所有版本與更新日誌</a>
    </div>` : `<p class="small muted">要更新請在電腦上操作。</p>`}`;
}

async function mountUpdate(el) {
  if (!el) return;
  let u;
  try { u = await api("/api/update"); } catch (e) { el.innerHTML = `<div class="panel-head"><h2 id="set-update">軟體更新</h2></div><p class="small muted">${esc(e.message)}</p>`; return; }
  const render = () => {
    if (!el.isConnected) return;
    el.innerHTML = updatePanelHtml(u);
    S.server.update = updateSummary(u); renderUpdateChip();
    const auto = $("#update-auto", el);
    if (auto) auto.onchange = async () => {
      try { u = await api("/api/update/settings", { json: { auto: auto.checked } }); toast(auto.checked ? "已開啟自動檢查" : "已關閉自動檢查"); }
      catch (e) { toast(e.message, true); }
      render();
    };
    const check = $("#update-check", el);
    if (check) check.onclick = async () => {
      check.disabled = true; check.textContent = "檢查中…";
      try {
        u = await api("/api/update?check=1");
        if (u.latest && u.skipped) u = await api("/api/update/settings", { json: { skip: null } });
        toast(u.error ? u.error : u.latest ? `有新版本 ${u.latest.version}` : "目前已是最新版本", !!u.error);
      } catch (e) { toast(e.message, true); }
      render();
    };
    const open = $("#update-open", el);
    if (open) open.onclick = () => openUpdateDialog();
  };
  render();
}

// ---------------------------------------------------------------------------
route().catch((e) => {
  app.innerHTML = `<div class="empty"><strong>無法載入</strong><span>${esc(e.message)}</span></div>`;
});
