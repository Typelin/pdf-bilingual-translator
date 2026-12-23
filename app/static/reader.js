// 閱讀器：左目錄、原文與譯文逐頁並列。同一頁的兩邊放在同一列，捲動天然同步。
import * as pdfjsLib from "/vendor/pdfjs/pdf.min.mjs";

pdfjsLib.GlobalWorkerOptions.workerSrc = "/vendor/pdfjs/pdf.worker.min.mjs";
const DOC_OPTS = {
  cMapUrl: "/vendor/pdfjs/cmaps/",
  cMapPacked: true,
  standardFontDataUrl: "/vendor/pdfjs/standard_fonts/",
  wasmUrl: "/vendor/pdfjs/wasm/",
  iccUrl: "/vendor/pdfjs/iccs/",
  isEvalSupported: false,
};

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const VIEWS = [["side", "左右對照"], ["stack", "上下對照"], ["trans", "只看譯文"], ["orig", "只看原文"]];
const ZOOM_MIN = 0.3, ZOOM_MAX = 4;
const TOC_MIN = 180, TOC_MAX = 520;
// Zoom menu: two fitted modes, then fixed steps. "custom" shows any other value.
const ZOOMS = [["fit", "符合寬度"], ["page", "整頁"], ["0.5", "50%"], ["0.75", "75%"], ["0.9", "90%"],
  ["1", "100%"], ["1.25", "125%"], ["1.5", "150%"], ["2", "200%"], ["3", "300%"]];

function specToSet(spec, total) {
  const out = new Set();
  if (!spec) { for (let i = 1; i <= total; i++) out.add(i); return out; }
  for (const part of spec.split(",")) {
    const [a, b] = part.split("-").map(Number);
    for (let i = a; i <= (b || a); i++) out.add(i);
  }
  return out;
}

const ACTIVE = (job) => ["queued", "running", "preparing", "download_failed"].includes(job?.status);
// Changes after every merged batch and every font change; older results only
// carry timestamps.
const resultVersion = (r) => (r ? `${r.version || r.finished_at || ""}-${r.styled_at || ""}-${r.variant || ""}` : undefined);

const ICON = {
  back: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M15 18l-6-6 6-6"/></svg>',
  next: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M9 18l6-6-6-6"/></svg>',
  toc: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M4 6h16M4 12h10M4 18h13"/></svg>',
  minus: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M5 12h14"/></svg>',
  plus: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M12 5v14M5 12h14"/></svg>',
  search: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><circle cx="11" cy="11" r="6.5"/><path d="m16 16 4.5 4.5"/></svg>',
  up: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m6 15 6-6 6 6"/></svg>',
  down: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m6 9 6 6 6-6"/></svg>',
  close: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M6 6l12 12M18 6 6 18"/></svg>',
  download: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 4v12M7 11l5 5 5-5"/><path d="M4 20h16"/></svg>',
  library: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M19 12H5M11 6l-6 6 6 6"/></svg>',
  chevron: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 9l6 6 6-6"/></svg>',
};

// ------------------------------------------------------------ text layer --
// Same selection handling as pdf.js's own viewer (TextLayerBuilder). Without
// it, dragging across a gap between lines lands on the empty layer, the browser
// extends the selection to the end of the page, and the highlight flickers.
const TEXT_LAYERS = new Map(); // layer div -> its .endOfContent
let selectionWatch = null;

function resetTextLayer(end, layer) {
  layer.append(end);
  end.style.width = "";
  end.style.height = "";
  layer.classList.remove("selecting");
}

// PDF.js drops leading spaces and positions each line by its x coordinate.
// DOM widths reflect browser font substitution and can move a comment by
// a whole column. Pair textDivs with the same stream that built the layer.
const codeGrids = new WeakMap();
function bindGrid(layer, spans, items) {
  const grid = new WeakMap();
  codeGrids.set(layer, grid);
  if (!spans || spans.length !== items.length || spans.some((s, i) => s.textContent !== items[i].str)) return;
  for (let i = 0; i < items.length; i++) {
    const { str, transform, dir, width, height } = items[i];
    if (!str.trim() || dir !== "ltr" || !transform || transform.length !== 6) continue;
    const [a, b, c, d, left, y] = transform;
    if (![a, d, left, y, width, height].every(Number.isFinite) || b !== 0 || c !== 0 || a <= 0 || d <= 0) continue;
    grid.set(spans[i], { str, left, top: -y, width, height });
  }
}

function gridSource(page, items) {
  const stream = page.streamTextContent({ includeMarkedContent: true });
  return stream.pipeThrough(new TransformStream({
    transform(chunk, controller) {
      for (const item of chunk.items) {
        if (typeof item.str === "string") items.push(item);
      }
      controller.enqueue(chunk);
    },
  }));
}

// A gutter is outside the text grid. Confirm a consecutive, right-aligned
// column before excluding any digits. A continuation row can have no label.
function codeGutter(rows, pitch, nextCell, prior) {
  const digits = cell => /^\d{1,6}$/.test(cell.raw);
  const first = rows[0][0];
  const start = digits(first) ? first : rows[1][0];
  if (!digits(start)) return null;
  // PDF.js may leave the browser's natural width on one-character spans.
  const edge = start.left + start.raw.length * pitch;
  const gutter = new Set();
  let next = Number(start.raw);
  for (const row of rows) {
    const cell = row[0];
    if (cell.left > edge) continue;
    if (!digits(cell) || cell.raw !== cell.text || Number(cell.raw) !== next ||
        Math.abs((edge - cell.left) / pitch - cell.raw.length) > 0.12) return null;
    next++;
    gutter.add(cell);
  }
  // A selection starting at the code, not its number, can still have
  // three verified labels. Never include the preceding span in the copy.
  const missingFirst = !digits(first) && prior && /^\d{1,6}$/.test(prior.str) &&
    Number(prior.str) + 1 === Number(start.raw) && Math.abs(prior.top - first.top) < 0.1 * prior.height &&
    Math.abs((edge - prior.left) / pitch - prior.str.length) < 0.12 &&
    Math.abs(prior.width / pitch - prior.str.length) < 0.12;
  if (gutter.size + Number(!!missingFirst) < 3 || gutter.size < rows.length * 0.6) return null;
  if (gutter.has(rows.at(-1).at(-1)) &&
      (!nextCell || Math.abs(nextCell.top - rows.at(-1)[0].top) > nextCell.height * 0.25 || nextCell.left <= edge)) return null;
  const body = rows.map(row => row[gutter.has(row[0]) ? 1 : 0]).filter(Boolean);
  const gap = (Math.min(...body.map(c => c.left)) - edge) / pitch;
  if (gap < 0.8 || gap > 6) return null;
  return gutter;
}

// A regular numeric column can also be a table. Require program structure
// on separate rows, not merely a colon, parentheses or an equals sign.
function codeStructure(lines, numbered) {
  const call = /\w\(|\)\s*(?:->|[;{])/;
  const assignment = /^\s*[\w.\[\]"'-]+\s*[-+*/]?=\s*[^=\s]/;
  const syntax = /[=<>!]=|^\s*\}|^\s*\w+\s+.+:\s*$/;
  const structured = lines.filter(line => call.test(line) || syntax.test(line));
  if (!numbered) return structured.length >= 2 || (structured.length === 1 && lines.some(line => assignment.test(line)));
  const program = /\)\s*(?:->|[:;{])|^\s*\}|^\s*\w+\s+\w+\(/;
  if (structured.length >= 2 && lines.some(line => program.test(line))) return true;
  // Flat configuration listings have no indentation or calls.
  return lines.some(line => /^\s*\[[\w.-]+\]\s*$/.test(line)) && lines.filter(line => assignment.test(line)).length >= 2;
}

// Unindented examples need both syntax and independently positioned,
// aligned inline comments. A fixed-width column alone could be a table.
function flatExamples(rows, pitch) {
  if (rows.length < 3) return false;
  const columns = new Map();
  let expressions = 0, comments = 0;
  for (const row of rows) {
    const first = row[0];
    if (row.length > 2 || Math.abs(first.left - rows[0][0].left) > 0.1 * pitch) return false;
    if (/^#/.test(first.raw)) continue;
    if (row.length === 2) {
      const note = row[1];
      if (!/^#\s+\S/.test(note.raw)) return false;
      const col = Math.round((note.left - first.left) / pitch);
      if (col < first.raw.length + 2) return false;
      columns.set(col, (columns.get(col) || 0) + 1);
      comments++;
    }
    if (/^(?:from [\w.]+ import |import \w|[\w.]+\s*=\s*[^=]|[\w.]+[[(]|\d+\s+[-+*/%<>]|\{.+\}\s*[&|])/.test(first.raw)) expressions++;
  }
  return expressions >= 2 && comments >= 2 && Math.max(...columns.values()) >= 2;
}

// Only override native copy on a single, independently measured code grid.
function copyCode(event) {
  const sel = window.getSelection();
  if (event.defaultPrevented || !event.clipboardData || !sel || sel.isCollapsed || sel.rangeCount !== 1) return;
  const r = sel.getRangeAt(0);
  const layer = r.startContainer.parentElement?.closest(".textLayer");
  if (!TEXT_LAYERS.has(layer) || !layer.contains(r.endContainer) || r.startOffset !== 0) return;
  const grid = codeGrids.get(layer);
  const rows = [], widths = [];
  let lineHeight, prior, mono = true;
  for (const span of layer.querySelectorAll("span:not(.markedContent)")) {
    if (!span.textContent.trim()) continue;
    if (!r.intersectsNode(span)) {
      if (!rows.length) prior = grid?.get(span);
      continue;
    }
    const raw = span.textContent;
    const text = span.firstChild === r.endContainer ? raw.slice(0, r.endOffset) : raw;
    if (!text) continue;
    if (!/^[ -~]+$/.test(raw)) return;
    mono &&= /monospace/i.test(span.style.fontFamily);
    const metrics = grid?.get(span);
    if (grid && metrics?.str !== raw) return;
    const { left, top, width, height } = metrics ?? span.getBoundingClientRect();
    if (!(width > 0 && height > 0)) return;
    lineHeight ??= height;
    if (Math.abs(height / lineHeight - 1) > 0.12) return;
    if (raw.length > 1) widths.push(width / raw.length);
    const prev = rows.at(-1)?.[0];
    if (!prev || Math.abs(top - prev.top) > height * 0.25) {
      if (prev && (top < prev.top || top - prev.top > 3.5 * height)) return;
      rows.push([]);
    }
    rows.at(-1).push({ left, top, text, raw });
  }
  if (rows.length < 2 || widths.length < 2) return;
  const pitch = widths.sort((a, b) => a - b)[Math.floor(widths.length / 2)];
  if (widths.some(w => Math.abs(w / pitch - 1) > (mono ? 0.04 : 0.015))) return;
  const chars = rows.flat().map(c => c.text).join("").replace(/\s/g, "");
  if (chars !== sel.toString().replace(/\s/g, "")) return;
  // The range can end just before the first character on a new row.
  // In a numbered listing the gutter on that row may already be selected.
  const nextCell = r.endOffset === 0 ? grid?.get(r.endContainer.parentElement) : null;
  const gutter = codeGutter(rows, pitch, nextCell, prior);
  // Some embedded fixed-width fonts are labelled sans-serif. Require extra
  // evidence: multiple long spans, a verified gutter and a common grid.
  if (!mono && (!gutter || rows.filter(row => row.some(c => c.raw.length >= 4)).length < 2)) return;
  const body = rows.map(row => gutter?.has(row[0]) ? row.slice(1) : row);
  const starts = body.filter(row => row.length).map(row => row[0].left);
  const base = Math.min(...starts);
  const flat = !gutter && !starts.some(x => x - base >= 1.75 * pitch);
  if (flat && !(grid && mono && flatExamples(rows, pitch))) return;
  const lines = [];
  for (const row of body) {
    let line = "";
    for (const cell of row) {
      const offset = (cell.left - base) / pitch;
      const gap = Math.round(offset) - line.length;
      if (Math.abs(offset - Math.round(offset)) > (mono ? 0.25 : 0.15) || gap < 0 || gap > 80) return;
      if (line && gap > (gutter ? 8 : 48)) return;
      line += " ".repeat(gap) + cell.text;
    }
    lines.push(line);
  }
  if (!flat && !codeStructure(lines, gutter)) return;
  // A numbered grid already represents empty rows explicitly. For plain
  // listings require repeated single steps and a consistent vertical grid
  // before interpreting an exact double step as an empty code row.
  if (!gutter && mono && rows.length >= 5) {
    const gaps = rows.slice(1).map((row, i) => row[0].top - rows[i][0].top);
    const sorted = [...gaps].sort((a, b) => a - b);
    const singles = sorted.filter(gap => gap < sorted[0] * 1.25);
    const step = singles[Math.floor(singles.length / 2)];
    const steps = gaps.map(gap => gap / step);
    if (step >= lineHeight * 0.8 && step <= lineHeight * 1.65 &&
        steps.filter(n => Math.abs(n - 1) <= 0.09).length >= 3 &&
        steps.every(n => Math.abs(n - 1) <= 0.09 || Math.abs(n - 2) <= 0.09)) {
      for (let i = 0; i < steps.length; i++) {
        if (steps[i] > 1.5) lines[i + 1] = "\n" + lines[i + 1];
      }
    }
  }
  const trailing = !gutter && r.endOffset === 0 && /\n$/.test(sel.toString());
  event.clipboardData.setData("text/plain", lines.join("\n") + (trailing ? "\n" : ""));
  event.preventDefault();
}

function watchSelection() {
  if (selectionWatch) return;
  selectionWatch = new AbortController();
  const { signal } = selectionWatch;
  document.addEventListener("copy", copyCode, { signal });
  let pointerDown = false, prevRange = null;
  document.addEventListener("pointerdown", () => { pointerDown = true; }, { signal });
  document.addEventListener("pointerup", () => { pointerDown = false; TEXT_LAYERS.forEach(resetTextLayer); }, { signal });
  window.addEventListener("blur", () => { pointerDown = false; TEXT_LAYERS.forEach(resetTextLayer); }, { signal });
  document.addEventListener("keyup", () => { if (!pointerDown) TEXT_LAYERS.forEach(resetTextLayer); }, { signal });
  document.addEventListener("selectionchange", () => {
    const sel = document.getSelection();
    if (!sel.rangeCount) { TEXT_LAYERS.forEach(resetTextLayer); return; }
    const active = new Set();
    for (let i = 0; i < sel.rangeCount; i++) {
      const range = sel.getRangeAt(i);
      for (const layer of TEXT_LAYERS.keys()) if (!active.has(layer) && range.intersectsNode(layer)) active.add(layer);
    }
    for (const [layer, end] of TEXT_LAYERS) {
      if (active.has(layer)) layer.classList.add("selecting");
      else resetTextLayer(end, layer);
    }
    // Keep .endOfContent right next to the moving end of the selection, so a
    // pointer over empty space extends it by at most one span.
    const range = sel.getRangeAt(0);
    const modifyStart = prevRange && (range.compareBoundaryPoints(Range.END_TO_END, prevRange) === 0
      || range.compareBoundaryPoints(Range.START_TO_END, prevRange) === 0);
    let anchor = modifyStart ? range.startContainer : range.endContainer;
    if (anchor.nodeType === Node.TEXT_NODE) anchor = anchor.parentNode;
    if (!modifyStart && range.endOffset === 0) {
      do {
        while (anchor && !anchor.previousSibling) anchor = anchor.parentNode;
        anchor = anchor?.previousSibling;
      } while (anchor && !anchor.childNodes.length);
    }
    const layer = anchor?.parentElement?.closest(".textLayer");
    const end = layer && TEXT_LAYERS.get(layer);
    if (end) {
      end.style.width = layer.style.width;
      end.style.height = layer.style.height;
      anchor.parentElement.insertBefore(end, modifyStart ? anchor : anchor.nextSibling);
    }
    prevRange = range.cloneRange();
  }, { signal });
}

function addTextLayer(layer) {
  const end = document.createElement("div");
  end.className = "endOfContent";
  layer.append(end);
  layer.addEventListener("mousedown", () => layer.classList.add("selecting"));
  TEXT_LAYERS.set(layer, end);
  watchSelection();
}

function dropTextLayer(el) {
  el.querySelectorAll(".pdf-reference").forEach((link) => link.remove());
  const layer = el.querySelector(".textLayer");
  if (!layer) return;
  TEXT_LAYERS.delete(layer);
  layer.remove();
  if (!TEXT_LAYERS.size) { selectionWatch?.abort(); selectionWatch = null; }
}

const FONT_LABEL = { auto: "字體：原稿風格", kai: "字體：標楷體", jhenghei: "字體：微軟正黑體", ming: "字體：新細明體" };
const REDUCED_MOTION = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;

export class Reader {
  constructor(host, doc, opts) {
    this.host = host;
    this.doc = doc;
    this.opts = opts;
    this.view = opts.view || "side";
    this.zoom = doc.reading?.zoom ?? "fit";
    this.scale = 1;
    this.page = doc.reading?.page || 1;
    this.tocOpen = !!opts.tocOpen;
    this.tocWidth = Math.max(TOC_MIN, Math.min(TOC_MAX, Number(opts.tocWidth) || 260));
    this.tocLang = opts.tocLang === "orig" ? "orig" : "zh";
    this.tocExtra = {};
    this.sideTab = opts.sideTab === "thumbs" ? "thumbs" : "toc";
    this.narrow = !!opts.narrow;
    this.orig = null;
    this.trans = null;
    this.dims = [];
    this.rows = [];
    this.visible = new Set();
    this.renderTasks = new Map();
    this.alive = true;
    this.timers = [];
    this.build();
    this.load().catch((e) => this.fail(e));
  }

  // ---------------------------------------------------------------- layout --
  build() {
    const d = this.doc;
    this.host.innerHTML = `
      <div class="reader" data-view="${this.view}">
        <div class="reader-bar">
          <div class="reader-heading">
          <a class="btn ghost back-link" href="#/" title="回到書庫" aria-label="回到書庫">${ICON.library}<span>書庫</span></a>
          <span class="bar-sep" aria-hidden="true"></span>
          <button type="button" class="btn ghost icon" data-r="toc" title="目錄" aria-label="顯示或隱藏目錄" aria-pressed="${this.tocOpen}">${ICON.toc}</button>
          <button type="button" class="btn ghost icon" data-r="find" title="搜尋（Ctrl＋F）" aria-label="搜尋原文與譯文" aria-expanded="false">${ICON.search}</button>
          <span class="title" title="${esc(d.filename)}">${esc(d.name)}</span>
          <span class="reader-status" data-r="status"></span>
          </div>
          <div class="reader-tools">
          <div class="pager page-picker">
            <button type="button" class="btn ghost icon" data-r="prev" title="上一頁（←）" aria-label="上一頁">${ICON.back}</button>
            <input class="input num" data-r="page" inputmode="numeric" enterkeyhint="go" autocomplete="off" aria-label="目前頁碼" title="輸入頁碼，按 Enter 跳頁" value="${this.page}">
            ${d.pages <= 10 ? `<span class="muted num">/ ${d.pages}</span>` : `
              <button type="button" class="page-jump num" data-r="jump" popovertarget="page-shortcuts"
                      title="快速跳頁" aria-label="共 ${d.pages} 頁，快速跳頁">/ ${d.pages} ${ICON.down}</button>
              <div id="page-shortcuts" popover data-r="shortcuts" role="group" aria-label="快速跳頁">
                ${[["首頁", 1], ["中間頁", Math.ceil(d.pages / 2)], ["末頁", d.pages]].map(([label, n]) =>
                  `<button type="button" data-jump="${n}">${label}<span class="num">第 ${n} 頁</span></button>`).join("")}
              </div>`}
            <button type="button" class="btn ghost icon" data-r="next" title="下一頁（→）" aria-label="下一頁">${ICON.next}</button>
          </div>
          <div class="pager zoom">
            <button type="button" class="btn ghost icon" data-r="zout" title="縮小（Ctrl＋滾輪）" aria-label="縮小">${ICON.minus}</button>
            <select class="select zoom-select num" data-r="zoom" aria-label="縮放比例">
              ${ZOOMS.map(([v, t]) => `<option value="${v}">${t}</option>`).join("")}<option value="custom" hidden>100%</option>
            </select>
            <button type="button" class="btn ghost icon" data-r="zin" title="放大（Ctrl＋滾輪）" aria-label="放大">${ICON.plus}</button>
          </div>
          <select class="select view-select" data-r="view" aria-label="閱讀模式">
            ${VIEWS.map(([v, t]) => `<option value="${v}" ${v === this.view ? "selected" : ""}>${t}</option>`).join("")}
          </select>
          <span class="font-pick" data-r="font-pick" hidden>
            <select class="select font-select" data-r="font" aria-label="譯文字體"></select>
          </span>
          <span data-r="actions" class="actions"></span>
          <span data-r="slot" class="bar-slot"></span>
          </div>
        </div>
        <div class="reader-body ${this.tocOpen ? "" : "toc-closed"}" data-r="body" style="--toc-w:${this.tocWidth}px">
          <nav class="toc" data-r="toc-panel" aria-label="目錄"></nav>
          <div class="toc-resizer" data-r="toc-resizer" role="separator" aria-orientation="vertical" aria-label="目錄寬度" aria-valuemin="${TOC_MIN}" aria-valuemax="${TOC_MAX}" aria-valuenow="${this.tocWidth}" tabindex="0" title="拖曳調整目錄寬度，按兩下收起目錄"></div>
          <div class="toc-backdrop" data-r="backdrop" hidden></div>
          <div class="find" data-r="find-panel" role="search" hidden>
            <div class="find-box">
              <span class="find-icon" aria-hidden="true">${ICON.search}</span>
              <input type="search" data-r="find-input" placeholder="搜尋原文與譯文" aria-label="搜尋原文與譯文" enterkeyhint="search" autocomplete="off" spellcheck="false">
              <button type="button" class="find-count num" data-r="find-count" aria-live="polite" title="顯示或隱藏結果清單"></button>
              <button type="button" class="btn ghost icon" data-r="find-prev" title="上一筆（Shift＋Enter）" aria-label="上一筆">${ICON.up}</button>
              <button type="button" class="btn ghost icon" data-r="find-next" title="下一筆（Enter）" aria-label="下一筆">${ICON.down}</button>
              <button type="button" class="btn ghost icon" data-r="find-close" title="關閉（Esc）" aria-label="關閉搜尋">${ICON.close}</button>
            </div>
            <div class="find-results" data-r="find-results" hidden></div>
          </div>
          <div class="pages" data-r="pages" tabindex="0" aria-label="文件頁面">
            <div class="empty"><strong>正在開啟文件…</strong></div>
          </div>
        </div>
      </div>`;
    const q = (name) => this.host.querySelector(`[data-r="${name}"]`);
    this.el = {
      root: this.host.querySelector(".reader"), body: q("body"), toc: q("toc-panel"), pages: q("pages"),
      page: q("page"), status: q("status"), actions: q("actions"), zoom: q("zoom"), view: q("view"),
      font: q("font"), fontPick: q("font-pick"), slot: q("slot"),
      tocBtn: q("toc"), backdrop: q("backdrop"),
      find: q("find-panel"), findBtn: q("find"), findInput: q("find-input"), findCount: q("find-count"),
      findResults: q("find-results"),
    };
    this.setupFind(q);
    q("prev").onclick = () => this.goto(this.page - 1);
    q("next").onclick = () => this.goto(this.page + 1);
    q("zin").onclick = () => this.setZoom(this.scale * 1.15);
    q("zout").onclick = () => this.setZoom(this.scale / 1.15);
    this.el.zoom.onchange = () => {
      const v = this.el.zoom.value;
      if (v !== "custom") this.setZoom(v === "fit" || v === "page" ? v : Number(v));
    };
    this.el.font.onchange = () => this.opts.onFont?.(this.el.font.value);
    this.el.tocBtn.onclick = () => this.toggleToc();
    this.setupTocResize(q("toc-resizer"));
    this.el.backdrop.onclick = () => this.toggleToc(false);
    this.el.view.onchange = (e) => this.setView(e.target.value);
    this.setupPagePicker(q);
    this.el.pages.addEventListener("scroll", () => this.onScroll(), { passive: true });
    const unpin = () => { if (this.pinned) { this.pinned = null; this.onScroll(); } };
    for (const ev of ["wheel", "touchstart", "pointerdown", "keydown"]) this.el.pages.addEventListener(ev, unpin, { passive: true });
    this.el.pages.addEventListener("wheel", (e) => {
      if (!e.ctrlKey) return;
      e.preventDefault();
      this.setZoom(this.scale * (e.deltaY < 0 ? 1.1 : 1 / 1.1));
    }, { passive: false });
    this.onKey = (e) => {
      if ((e.ctrlKey || e.metaKey) && !e.altKey && e.key.toLowerCase() === "f") { e.preventDefault(); this.openFind(); return; }
      if (e.key === "F3") { e.preventDefault(); if (this.find.hits.length) this.stepHit(e.shiftKey ? -1 : 1); else this.openFind(); return; }
      if (e.target.closest?.("input, select, textarea, dialog")) return;
      if (e.key === "ArrowRight") { e.preventDefault(); this.goto(this.page + 1); }
      else if (e.key === "ArrowLeft") { e.preventDefault(); this.goto(this.page - 1); }
      else if ((e.ctrlKey || e.metaKey) && (e.key === "=" || e.key === "+")) { e.preventDefault(); this.setZoom(this.scale * 1.15); }
      else if ((e.ctrlKey || e.metaKey) && e.key === "-") { e.preventDefault(); this.setZoom(this.scale / 1.15); }
      else if ((e.ctrlKey || e.metaKey) && e.key === "0") { e.preventDefault(); this.setZoom("fit"); }
    };
    window.addEventListener("keydown", this.onKey);
    this.resizeObs = new ResizeObserver(() => {
      if (!this.rows.length) return;
      const narrow = window.matchMedia("(max-width: 760px)").matches;
      if (narrow !== this.narrow) { this.narrow = narrow; if (narrow && this.tocOpen) this.toggleToc(false, true); }
      if (this.zoom === "fit" || this.zoom === "page") this.relayout();
    });
    this.resizeObs.observe(this.el.pages);
    this.tocResizeObs = new ResizeObserver(() => this.moveIndicator(false));
    this.tocResizeObs.observe(this.el.toc);
    this.drawToc();
    this.drawStatus();
  }

  // Drag the outline's right edge to resize it; the width is remembered.
  setupTocResize(handle) {
    const body = this.el.body;
    const apply = (w, save) => {
      this.tocWidth = Math.round(Math.max(TOC_MIN, Math.min(TOC_MAX, w)));
      body.style.setProperty("--toc-w", `${this.tocWidth}px`);
      handle.setAttribute("aria-valuenow", String(this.tocWidth));
      if (save) {
        this.opts.onTocWidth?.(this.tocWidth);
        if (this.zoom === "fit" || this.zoom === "page") this.relayout();
      }
    };
    handle.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      e.preventDefault();
      handle.setPointerCapture(e.pointerId);
      body.classList.add("toc-resizing");
      const left = body.getBoundingClientRect().left;
      const move = (ev) => apply(ev.clientX - left, false);
      const up = () => {
        handle.removeEventListener("pointermove", move);
        body.classList.remove("toc-resizing");
        apply(this.tocWidth, true);
      };
      handle.addEventListener("pointermove", move);
      handle.addEventListener("pointerup", up, { once: true });
      handle.addEventListener("pointercancel", up, { once: true });
    });
    handle.addEventListener("dblclick", () => this.toggleToc(false));
    handle.addEventListener("keydown", (e) => {
      const step = e.shiftKey ? 48 : 16;
      if (e.key === "ArrowLeft") { e.preventDefault(); apply(this.tocWidth - step, true); }
      else if (e.key === "ArrowRight") { e.preventDefault(); apply(this.tocWidth + step, true); }
    });
  }

  toggleToc(force, silent = false) {
    this.tocOpen = force ?? !this.tocOpen;
    this.el.body.classList.toggle("toc-closed", !this.tocOpen);
    this.el.body.classList.toggle("toc-open-mobile", this.tocOpen && this.narrow);
    this.el.backdrop.hidden = !(this.tocOpen && this.narrow);
    this.el.tocBtn.setAttribute("aria-pressed", String(this.tocOpen));
    if (!silent) this.opts.onTocToggle?.(this.tocOpen);
    if (!this.narrow && (this.zoom === "fit" || this.zoom === "page")) requestAnimationFrame(() => this.relayout());
    if (this.tocOpen) { this.highlightToc(true); this.followIndicator(300); }
  }

  drawToc() {
    const toc = this.doc.toc || [];
    const extra = this.tocExtra || {};
    const zhTitles = extra.titles || [];
    const pageLabels = extra.pages || [];
    const hasZh = toc.length ? zhTitles.some(Boolean) : pageLabels.some((p) => p.zh);
    const zh = hasZh && this.tocLang === "zh";
    const seg = hasZh ? `<div class="segmented toc-lang" role="group" aria-label="目錄語言">
        <button type="button" data-lang="zh" aria-pressed="${zh}" title="顯示譯文標題">中</button>
        <button type="button" data-lang="orig" aria-pressed="${!zh}" title="顯示原文標題">原</button></div>` : "";
    let entries;
    if (toc.length) {
      const numbers = extra.numbers || [];
      const ys = extra.ys || [];
      entries = toc.map((t, i) => ({
        page: t.page, level: t.level, no: numbers[i] || "", y: ys[i] || 0,
        title: (zh && zhTitles[i]) || t.title || `第 ${t.page} 頁`,
        // tooltip offers the other language only
        tip: zh && zhTitles[i] ? t.title : (zhTitles[i] || ""),
      }));
    } else {
      entries = Array.from({ length: this.doc.pages }, (_, i) => {
        const lab = pageLabels[i] || {};
        const title = (zh && lab.zh) || lab.orig || "";
        return { page: i + 1, level: 1, no: "", y: 0, title: title || `第 ${i + 1} 頁`, tip: zh && lab.zh ? (lab.orig || "") : (lab.zh || "") };
      });
    }
    // Tree structure: parent of each entry and whether it has children.
    const base = Math.min(...entries.map((e) => e.level), 1);
    const stack = [];
    entries.forEach((e, i) => {
      e.depth = Math.max(0, e.level - base);
      while (stack.length && entries[stack[stack.length - 1]].level >= e.level) stack.pop();
      e.parent = stack.length ? stack[stack.length - 1] : -1;
      if (e.parent >= 0) entries[e.parent].kids = true;
      stack.push(i);
    });
    // Keep the reader's own expand/collapse choices across redraws (e.g. language switch).
    if (!this.tocCollapsed || this.tocCollapsedFor !== entries.length) {
      this.tocCollapsed = new Set(entries.flatMap((e, i) => (e.kids && e.depth >= 1 ? [i] : [])));
      this.tocCollapsedFor = entries.length;
    }
    this.tocEntries = entries;
    const tabs = `<div class="segmented side-tabs" role="tablist" aria-label="側欄內容">
        <button type="button" role="tab" data-tab="toc" aria-selected="${this.sideTab === "toc"}" aria-pressed="${this.sideTab === "toc"}">${toc.length ? "目錄" : "頁面標題"}</button>
        <button type="button" role="tab" data-tab="thumbs" aria-selected="${this.sideTab === "thumbs"}" aria-pressed="${this.sideTab === "thumbs"}">縮圖</button></div>`;
    if (this.sideTab === "thumbs") { this.drawThumbs(tabs); return; }
    const note = toc.length ? "" : `<div class="empty-toc">這份 PDF 沒有內建目錄，改列出每頁的標題。</div>`;
    const chevron = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="m9 6 6 6-6 6"/></svg>';
    this.thumbIO?.disconnect();
    this.el.toc.innerHTML = `<div class="toc-head">${tabs}${seg}</div>${note}<div class="toc-tree" role="tree"><div class="toc-indicator" aria-hidden="true"></div>` +
      entries.map((e, i) => `<div class="toc-row" role="treeitem" data-row="${i}"${e.kids ? ` aria-expanded="${!this.tocCollapsed.has(i)}"` : ""}><div class="toc-row-in" style="--depth:${Math.min(e.depth, 6)}">
        ${e.kids ? `<button type="button" class="toc-twist" data-twist="${i}" aria-label="展開或收合「${esc(e.title)}」">${chevron}</button>` : `<span class="toc-twist-gap"></span>`}
        <a href="#" data-page="${e.page}" data-idx="${i}" ${e.tip ? `title="${esc(e.tip)}"` : ""}><span class="toc-title">${e.no ? `<span class="toc-no num">${esc(e.no)}</span>` : ""}${esc(e.title)}</span><span class="pg num"></span></a>
      </div></div>`).join("") + "</div>";
    this.el.tree = this.el.toc.querySelector(".toc-tree");
    this.el.indicator = this.el.toc.querySelector(".toc-indicator");
    this.applyTocVisibility();
    this.tocIdx = undefined;
    this.indicatorAt = null;
    if (this.rows?.length) this.highlightToc(false);
    // Reader scrolling the outline by hand: do not pull it back for a moment.
    const userScroll = () => { this.tocUserScrollAt = performance.now(); };
    this.el.toc.onwheel = userScroll;
    this.el.toc.ontouchmove = userScroll;
    this.el.toc.onclick = (e) => {
      if (this.onSideTab(e)) return;
      const lang = e.target.closest("button[data-lang]");
      if (lang) {
        if (lang.dataset.lang !== this.tocLang) {
          this.tocLang = lang.dataset.lang;
          this.opts.onTocLang?.(this.tocLang);
          const top = this.el.toc.scrollTop;
          this.drawToc();
          this.el.toc.scrollTop = top;
        }
        return;
      }
      const twist = e.target.closest("button[data-twist]");
      if (twist) {
        const i = Number(twist.dataset.twist);
        if (this.tocCollapsed.has(i)) this.tocCollapsed.delete(i); else this.tocCollapsed.add(i);
        this.applyTocVisibility();
        return;
      }
      const a = e.target.closest("a[data-idx]");
      if (!a) return;
      e.preventDefault();
      const entry = this.tocEntries[Number(a.dataset.idx)];
      this.gotoSection(entry);
      if (this.narrow) this.toggleToc(false, true);
    };
  }

  onSideTab(e) {
    const tab = e.target.closest("button[data-tab]");
    if (!tab) return false;
    if (tab.dataset.tab !== this.sideTab) {
      this.sideTab = tab.dataset.tab;
      this.opts.onSideTab?.(this.sideTab);
      this.drawToc();
      this.el.toc.scrollTop = 0;
      if (this.sideTab === "toc") this.highlightToc(true);
      else this.markThumb(true);
    }
    return true;
  }

  // ---------------------------------------------------------- thumbnails --
  thumbKind(n) {
    if (this.view === "orig" || !this.trans) return "orig";
    return this.translatedSet && !this.translatedSet.has(n) ? "orig" : "trans";
  }

  // Rendered thumbnails remember which file (and translation version) they came from.
  thumbKey(n) {
    const kind = this.thumbKind(n);
    return kind === "trans" ? `trans@${this.loadedVer}` : kind;
  }

  // Pages still being translated keep the original thumbnail, marked with the job state.
  markThumbState(b) {
    const n = Number(b.dataset.thumb);
    const p = this.isPending(n);
    b.classList.toggle("pending", p);
    b.setAttribute("aria-label", p ? `第 ${n} 頁（${this.pending.word}）` : `第 ${n} 頁`);
    if (p) b.title = this.pending.word; else b.removeAttribute("title");
  }

  // Same layout, new translation or job state: re-mark, and re-observe so the
  // visible thumbnails whose source changed are rendered again.
  refreshThumbs() {
    if (!this.thumbIO) return;
    this.el.toc.querySelectorAll(".thumb").forEach((b) => {
      this.markThumbState(b);
      this.thumbIO.unobserve(b);
      this.thumbIO.observe(b);
    });
  }

  drawThumbs(tabs) {
    const n = this.dims.length;
    const key = n ? `${this.view}:${!!this.trans}:${n}` : "";
    // Same pages already drawn (e.g. translated titles arrived): keep the rendered thumbnails.
    if (key && key === this.thumbsFor && this.el.toc.querySelector(".thumbs")) { this.refreshThumbs(); return; }
    this.thumbIO?.disconnect();
    this.el.tree = null;
    this.el.indicator = null;
    this.thumbsFor = key;
    this.el.toc.innerHTML = `<div class="toc-head">${tabs}</div>` + (n
      ? `<div class="thumbs" role="list">${this.dims.map((d, i) => `<button type="button" class="thumb" role="listitem" data-thumb="${i + 1}" aria-label="第 ${i + 1} 頁">
          <span class="thumb-img" style="aspect-ratio:${d.w} / ${d.h}"></span><span class="thumb-no num">${i + 1}</span></button>`).join("")}</div>`
      : `<div class="empty-toc">正在載入頁面…</div>`);
    this.el.toc.onclick = (e) => {
      if (this.onSideTab(e)) return;
      const b = e.target.closest("button[data-thumb]");
      if (!b) return;
      this.goto(Number(b.dataset.thumb));
      if (this.narrow) this.toggleToc(false, true);
    };
    const userScroll = () => { this.tocUserScrollAt = performance.now(); };
    this.el.toc.onwheel = userScroll;
    this.el.toc.ontouchmove = userScroll;
    if (!n) return;
    this.thumbIO = new IntersectionObserver((entries) => {
      for (const en of entries) if (en.isIntersecting) this.renderThumb(en.target);
    }, { root: this.el.toc, rootMargin: "300px 0px" });
    this.el.toc.querySelectorAll(".thumb").forEach((b) => { this.markThumbState(b); this.thumbIO.observe(b); });
    this.thumbAt = null;
    this.markThumb(false);
  }

  async renderThumb(btn) {
    const n = Number(btn.dataset.thumb);
    const kind = this.thumbKind(n);
    const tk = this.thumbKey(n);
    if (btn.dataset.kind === tk) return;
    btn.dataset.kind = tk;
    const box = btn.querySelector(".thumb-img");
    const page = await this.pageProxy(kind, n);
    if (!page || !this.alive || btn.dataset.kind !== tk || !btn.isConnected) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const width = Math.max(60, box.clientWidth) * dpr;
    const viewport = page.getViewport({ scale: width / this.dims[n - 1].w });
    const canvas = document.createElement("canvas");
    canvas.width = Math.floor(viewport.width);
    canvas.height = Math.floor(viewport.height);
    try {
      await page.render({ canvas, canvasContext: canvas.getContext("2d", { alpha: false }), viewport }).promise;
    } catch { btn.dataset.kind = ""; return; }
    if (btn.dataset.kind !== tk || !btn.isConnected) return;
    box.replaceChildren(canvas);
  }

  markThumb(scroll) {
    if (this.sideTab !== "thumbs") return;
    const n = this.page;
    if (this.thumbAt === n && !scroll) return;
    this.thumbAt = n;
    this.el.toc.querySelectorAll('.thumb[aria-current="true"]').forEach((b) => b.removeAttribute("aria-current"));
    const b = this.el.toc.querySelector(`.thumb[data-thumb="${n}"]`);
    if (!b) return;
    b.setAttribute("aria-current", "true");
    if (!this.tocOpen || performance.now() - (this.tocUserScrollAt || 0) < 1500) return;
    const toc = this.el.toc;
    const top = b.offsetTop, bottom = top + b.offsetHeight;
    if (top - 40 < toc.scrollTop || bottom + 40 > toc.scrollTop + toc.clientHeight) {
      toc.scrollTo({ top: Math.max(0, top - toc.clientHeight / 3), behavior: scroll && !REDUCED_MOTION() ? "smooth" : "auto" });
    }
  }

  // Hide rows under collapsed parents; show a page number only where the page
  // changes between visible rows, so the column reads as page breaks.
  applyTocVisibility() {
    const entries = this.tocEntries || [];
    let lastPage = null;
    entries.forEach((e, i) => {
      let hidden = false;
      for (let p = e.parent; p >= 0; p = entries[p].parent) if (this.tocCollapsed.has(p)) { hidden = true; break; }
      const row = this.el.toc.querySelector(`[data-row="${i}"]`);
      if (!row) return;
      row.classList.toggle("is-collapsed", hidden);
      row.inert = hidden;
      if (e.kids) row.setAttribute("aria-expanded", String(!this.tocCollapsed.has(i)));
      const pg = row.querySelector(".pg");
      if (!hidden) {
        pg.textContent = e.page !== lastPage ? `p.${e.page}` : "";
        pg.title = `第 ${e.page} 頁`;
        lastPage = e.page;
      }
    });
    this.followIndicator(320);
  }

  expandTocTo(idx) {
    const entries = this.tocEntries || [];
    let changed = false;
    for (let p = entries[idx]?.parent ?? -1; p >= 0; p = entries[p].parent) {
      if (this.tocCollapsed.delete(p)) changed = true;
    }
    if (changed) this.applyTocVisibility();
  }

  // Reading point: a line a quarter down the viewport, as page number and
  // fraction of that page's height.
  readingPoint() {
    if (!this.rows?.length) return { page: this.page, frac: 0 };
    const box = this.el.pages;
    const point = box.scrollTop + box.clientHeight * 0.25;
    let lo = 0, hi = this.rows.length - 1;
    while (lo < hi) {
      const mid = (lo + hi + 1) >> 1;
      if (this.rows[mid].offsetTop <= point) lo = mid; else hi = mid - 1;
    }
    const page = this.rows[lo].querySelector(".page");
    const top = this.pageTop(page);
    return { page: lo + 1, frac: Math.max(0, Math.min(1, (point - top) / Math.max(1, page.offsetHeight))) };
  }

  pageTop(pageEl) {
    const box = this.el.pages;
    return pageEl.getBoundingClientRect().top - box.getBoundingClientRect().top + box.scrollTop;
  }

  // Sections in document order; the current one is the last whose heading the
  // reading point has passed, stopping at the first one not reached yet so a
  // heading in the right-hand column does not win while the left one is read.
  currentSection() {
    if (this.pinned && this.tocEntries?.includes(this.pinned)) return this.pinned;
    const { page, frac } = this.readingPoint();
    let found = null;
    for (const t of this.tocEntries || []) {
      if (t.page < page || (t.page === page && (t.y || 0) <= frac + 0.01)) found = t; else break;
    }
    return found;
  }

  gotoSection(entry) {
    // Two-column pages make the position ambiguous: show the section the reader
    // picked until they scroll on their own.
    this.pinned = entry;
    this.highlightToc();
    const row = this.rows?.[entry.page - 1];
    if (!row) { this.goto(entry.page); return; }
    const page = row.querySelector(".page");
    const target = Math.max(0, this.pageTop(page) + (entry.y || 0) * page.offsetHeight - 24);
    const box = this.el.pages;
    const far = Math.abs(target - box.scrollTop) > box.clientHeight * 6;
    box.scrollTo({ top: target, behavior: far || REDUCED_MOTION() ? "auto" : "smooth" });
  }

  highlightToc(scroll = false) {
    const sec = this.currentSection();
    const idx = sec ? this.tocEntries.indexOf(sec) : -1;
    if (idx === this.tocIdx && !scroll) return;
    this.tocIdx = idx;
    if (idx >= 0) this.expandTocTo(idx);
    this.el.toc.querySelectorAll('a[aria-current="true"]').forEach((a) => a.removeAttribute("aria-current"));
    const a = this.el.toc.querySelector(`a[data-idx="${idx}"]`);
    if (a) a.setAttribute("aria-current", "true");
    this.moveIndicator(true);
  }

  // The highlight is one element that glides between rows. While rows expand
  // or collapse it is re-measured every frame so it stays glued to its row.
  moveIndicator(animate) {
    const ind = this.el.indicator;
    if (!ind) return;
    let idx = this.tocIdx ?? -1;
    const entries = this.tocEntries || [];
    // a collapsed branch: mark its nearest visible parent instead
    while (idx >= 0 && this.el.toc.querySelector(`[data-row="${idx}"]`)?.classList.contains("is-collapsed")) idx = entries[idx].parent;
    const a = idx >= 0 ? this.el.toc.querySelector(`a[data-idx="${idx}"]`) : null;
    if (!a) { ind.style.opacity = "0"; this.indicatorAt = null; return; }
    const tree = this.el.tree.getBoundingClientRect();
    const r = a.getBoundingClientRect();
    const box = { y: r.top - tree.top, x: r.left - tree.left, w: r.width, h: r.height };
    ind.classList.toggle("instant", !animate || this.indicatorAt === null);
    ind.style.transform = `translate(${box.x}px, ${box.y}px)`;
    ind.style.width = `${box.w}px`;
    ind.style.height = `${box.h}px`;
    ind.style.opacity = "1";
    this.indicatorAt = box;
    if (animate) this.revealIndicator(box);
  }

  followIndicator(ms) {
    cancelAnimationFrame(this.followRaf);
    const until = performance.now() + ms;
    const step = () => {
      this.moveIndicator(false);
      if (performance.now() < until) this.followRaf = requestAnimationFrame(step);
      else this.revealIndicator(this.indicatorAt);
    };
    this.followRaf = requestAnimationFrame(step);
  }

  // Keep the highlighted row inside the outline viewport, scrolling smoothly.
  revealIndicator(box) {
    if (!box || !this.tocOpen) return;
    if (performance.now() - (this.tocUserScrollAt || 0) < 1500) return;
    const toc = this.el.toc;
    const top = this.el.tree.offsetTop + box.y;
    const margin = Math.min(80, toc.clientHeight / 4);
    let dest = null;
    if (top - margin < toc.scrollTop) dest = top - margin;
    else if (top + box.h + margin > toc.scrollTop + toc.clientHeight) dest = top + box.h + margin - toc.clientHeight;
    if (dest !== null) toc.scrollTo({ top: Math.max(0, dest), behavior: REDUCED_MOTION() ? "auto" : "smooth" });
  }

  drawStatus() {
    const d = this.doc;
    const job = d.job || {};
    const active = ACTIVE(job);
    const resumable = ["cancelled", "interrupted", "error"].includes(job.status);
    let s = "";
    if (job.status === "download_failed") {
      s = `<span class="pill bad" role="alert">下載失敗</span><span class="stage">${esc(job.stage)}</span>`;
    } else if (job.status === "preparing") {
      s = `<span class="pill run">準備中</span><span class="stage">${esc(job.stage)}</span>`;
    } else if (active) {
      s = `<span class="pill run">${job.status === "queued" ? "排隊中" : `翻譯中 ${Math.round(job.progress || 0)}%`}</span>
           <span class="progress" aria-hidden="true"><span style="width:${job.progress || 0}%"></span></span>
           <span class="stage">${esc(job.stage || "")}</span>`;
    } else if (job.status === "error") {
      s = `<span class="pill bad" title="${esc(job.error || "")}">翻譯失敗</span><span class="stage" title="${esc(job.error || "")}">${esc(job.error || "")}</span>`;
    } else if (!d.result) {
      s = `<span class="pill">尚未翻譯</span>`;
    } else {
      const u = Object.values(d.result.token_usage || {}).reduce((a, x) => ({ t: a.t + (x?.total || 0), p: a.p + (x?.prompt || 0), c: a.c + (x?.completion || 0) }), { t: 0, p: 0, c: 0 });
      if (u.t) s = `<span class="token-chip" title="輸入 ${u.p.toLocaleString("zh-TW")}／輸出 ${u.c.toLocaleString("zh-TW")}">翻譯 ${u.t.toLocaleString("zh-TW")} token</span>`;
    }
    this.el.status.innerHTML = s;
    const r = d.result;
    this.el.actions.innerHTML = `
      ${job.status === "download_failed" ? `<button type="button" class="btn primary" data-r="retry-download">重試下載</button>` : ""}
      ${active ? "" : `<button type="button" class="btn ${r ? "" : "primary"}" data-r="translate">${resumable ? "接續翻譯" : r ? "重新翻譯" : "翻譯"}</button>`}
      ${r?.has_mono ? `<span class="menu-wrap">
        <button type="button" class="btn" data-r="download" aria-haspopup="menu" aria-expanded="false">${ICON.download}下載</button>
        <div class="pop-menu" role="menu" data-r="download-menu" hidden>
          <a role="menuitem" href="/api/docs/${d.id}/file/mono?download=1" download><strong>譯文 PDF</strong><small>原本頁寬，每頁只放譯文</small></a>
          <a role="menuitem" href="/api/docs/${d.id}/file/dual?download=1" download><strong>雙語 PDF</strong><small>每頁加寬，左邊原文、右邊譯文</small></a>
        </div></span>` : ""}`;
    const retry = this.el.actions.querySelector('[data-r="retry-download"]');
    if (retry) retry.onclick = () => this.opts.onRetryDownload?.(retry);
    this.setupDownloadMenu();
    this.drawFont();
    const t = this.el.actions.querySelector('[data-r="translate"]');
    if (t) t.onclick = () => this.opts.onTranslate?.(this.doc);
    // During a refresh the poll is re-armed once the refresh has settled.
    if (active && !this.refreshing) this.pollSoon();
  }

  setupPagePicker(q) {
    const input = this.el.page;
    input.onfocus = () => input.select();
    input.onkeydown = (e) => {
      if (e.isComposing || !["Enter", "Escape"].includes(e.key)) return;
      e.preventDefault();
      if (e.key === "Escape") input.value = this.page;
      input.blur();
    };
    input.onchange = () => {
      const value = input.value.trim().normalize("NFKC");
      if (/^\d+$/.test(value)) this.goto(Number(value));
      else input.value = this.page;
    };
    input.onblur = () => { input.value = this.page; };

    const jump = q("jump"), menu = q("shortcuts");
    if (!menu) return;
    menu.onbeforetoggle = (e) => {
      if (e.newState !== "open") return;
      const rect = jump.getBoundingClientRect();
      menu.style.setProperty("--jump-center", `${rect.left + rect.width / 2}px`);
      menu.style.setProperty("--jump-top", `${rect.bottom + 8}px`);
      for (const b of menu.children) b.setAttribute("aria-current", Number(b.dataset.jump) === this.page ? "page" : "false");
    };
    menu.onclick = (e) => {
      const button = e.target.closest("[data-jump]");
      if (!button) return;
      menu.hidePopover();
      this.goto(Number(button.dataset.jump));
    };
    jump.closest(".reader-tools").addEventListener("scroll", () => menu.hidePopover(), { passive: true });
  }

  setupDownloadMenu() {
    const btn = this.el.actions.querySelector('[data-r="download"]');
    const menu = this.el.actions.querySelector('[data-r="download-menu"]');
    this.menuAbort?.abort();
    if (!btn) return;
    const ac = this.menuAbort = new AbortController();
    const close = () => { menu.hidden = true; btn.setAttribute("aria-expanded", "false"); };
    btn.onclick = () => {
      const open = menu.hidden;
      menu.hidden = !open;
      btn.setAttribute("aria-expanded", String(open));
      if (open) menu.querySelector("a")?.focus();
    };
    menu.onclick = (e) => { if (e.target.closest("a")) setTimeout(close, 0); };
    document.addEventListener("pointerdown", (e) => { if (!e.target.closest(".menu-wrap")) close(); }, { signal: ac.signal });
    document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !menu.hidden) { e.stopPropagation(); close(); btn.focus(); } }, { signal: ac.signal, capture: true });
  }

  // Translation font: one menu, applied right away. Fonts already prepared
  // switch at once; the first use of a font on a long paper takes a while.
  drawFont() {
    const r = this.doc.result;
    const fonts = this.opts.fonts?.() || [];
    const show = !!r?.has_mono && fonts.length > 1;
    this.el.fontPick.hidden = !show;
    if (!show) return;
    const current = r.font || "auto";
    const key = fonts.map((f) => f.id + f.available).join() + current + (this.fontBusy ? "busy" : "") + ACTIVE(this.doc.job);
    if (this.fontKey === key) return;
    this.fontKey = key;
    this.el.font.innerHTML = fonts.map((f) => `<option value="${f.id}" ${f.id === current ? "selected" : ""} ${f.available ? "" : "disabled"}>${esc(FONT_LABEL[f.id] || f.name)}${f.available ? "" : "（未安裝）"}</option>`).join("");
    this.el.font.disabled = !!this.fontBusy || ACTIVE(this.doc.job);
  }

  setFontBusy(busy) {
    this.fontBusy = busy;
    this.fontKey = null;
    this.drawFont();
  }

  pollSoon() {
    clearTimeout(this.pollTimer);
    this.pollTimer = setTimeout(() => this.refreshDoc(), 1500);
  }

  // Every merged batch bumps result.version: reload the translation and rebuild
  // in place (rebuild keeps the reading position). A job state change alone
  // (queued → running → done) only redraws the pending placeholders.
  async refreshDoc() {
    if (!this.alive) return;
    if (this.refreshing) { this.refreshAgain = true; return; }
    this.refreshing = true;
    clearTimeout(this.pollTimer);
    let failed = false;
    try {
      let fresh;
      try { fresh = await this.opts.fetchDoc(); } catch { failed = true; return; }
      if (!this.alive) return;
      this.doc = { ...fresh, reading: this.doc.reading };
      this.drawStatus();
      // First load still running: it reads this.doc when it reaches the translation.
      if (!this.ready) return;
      if (resultVersion(fresh.result) !== this.loadedVer) {
        await this.loadTranslation();
        if (!this.alive) return;
        this.rebuild();
        this.loadTocZh();
      } else if (this.computePending().key !== this.pending?.key) {
        this.rebuild();
      }
    } finally {
      this.refreshing = false;
      if (this.alive) {
        if (this.refreshAgain) { this.refreshAgain = false; this.refreshDoc(); }
        else if (failed || ACTIVE(this.doc.job)) this.pollSoon();
      }
    }
  }

  // ------------------------------------------------------------ documents --
  async load() {
    const id = this.doc.id;
    this.origTask = pdfjsLib.getDocument({ url: `/api/docs/${id}/file/original`, ...DOC_OPTS });
    this.orig = await this.origTask.promise;
    if (!this.alive) return;
    // Page sizes up front so every row has its final height before rendering.
    const n = this.orig.numPages;
    this.dims = new Array(n);
    this.origPages = new Array(n);
    for (let start = 1; start <= n; start += 16) {
      const batch = [];
      for (let i = start; i < Math.min(start + 16, n + 1); i++) {
        batch.push(this.orig.getPage(i).then((p) => {
          this.origPages[i - 1] = p;
          const vp = p.getViewport({ scale: 1 });
          this.dims[i - 1] = { w: vp.width, h: vp.height };
        }).catch((e) => {
          if (this.alive && !/Transport destroyed/i.test(String(e?.message || e))) throw e;
        }));
      }
      await Promise.all(batch);
      if (!this.alive) return;
    }
    await this.loadTranslation();
    if (!this.alive) return;
    this.rebuild(true);
    this.ready = true;
    this.loadTocZh();
    // A batch merged while the first load was opening the previous file.
    if (resultVersion(this.doc.result) !== this.loadedVer) this.refreshDoc();
  }

  async loadTocZh() {
    let extra = {};
    try {
      const r = await fetch(`/api/docs/${this.doc.id}/toc-extra`);
      if (r.ok) extra = await r.json();
    } catch { /* keep the plain outline */ }
    if (!this.alive) return;
    this.tocExtra = extra;
    const top = this.el.toc.scrollTop;
    this.drawToc();
    this.el.toc.scrollTop = top;
  }

  // The new file is opened first and swapped in afterwards, so pages already on
  // screen never go blank while a batch is merged.
  async loadTranslation() {
    const r = this.doc.result;
    const ver = resultVersion(r);
    this.loadedVer = ver;
    let task = null, trans = null;
    if (r?.has_mono) {
      task = pdfjsLib.getDocument({ url: `/api/docs/${this.doc.id}/file/mono?v=${encodeURIComponent(ver ?? "")}`, ...DOC_OPTS });
      try {
        trans = await task.promise;
      } catch {
        task.destroy().catch(() => {});
        task = null;
        if (this.alive) this.opts.toast?.(this.trans ? "新的譯文暫時無法開啟，先顯示上一版" : "譯文檔案無法開啟，只顯示原文");
        // Keep the previous version on screen; the next batch tries again.
        if (this.trans) return;
      }
    }
    if (!this.alive) { task?.destroy().catch(() => {}); return; }
    this.transTask?.destroy().catch(() => {});
    this.transTask = task;
    this.trans = trans;
    this.transPages = trans ? new Array(trans.numPages) : null;
    this.translatedSet = trans ? specToSet(r.pages, this.doc.pages) : null;
  }

  // Pages of the running job that have no translation yet (job.todo null = every page).
  computePending() {
    const job = this.doc.job;
    if (!ACTIVE(job)) return { set: new Set(), word: "", key: "" };
    const total = this.dims.length || this.doc.pages;
    const todo = specToSet(job.todo !== undefined ? job.todo : job.pages, total);
    const have = this.trans && this.translatedSet ? this.translatedSet : new Set();
    const set = new Set([...todo].filter((n) => n >= 1 && n <= total && !have.has(n)));
    const word = { queued: "排隊中", preparing: "準備版面模型與字型", download_failed: "下載失敗" }[job.status] || "正在翻譯中";
    return { set, word, key: `${word}:${[...set].join(",")}` };
  }

  isPending(n) {
    return !!this.pending?.set.has(n);
  }

  fail(e) {
    this.el.pages.innerHTML = `<div class="empty"><strong>無法開啟這份文件</strong><span>${esc(e?.message || e)}</span></div>`;
  }

  // ------------------------------------------------------------- geometry --
  columns() {
    const hasTrans = !!this.trans;
    if (this.view === "orig" || (!hasTrans && this.view === "trans")) return ["orig"];
    if (this.view === "trans") return ["trans"];
    return ["orig", "trans"];
  }

  fitScale(mode = "fit") {
    const cols = this.view === "side" ? 2 : 1;
    const cs = getComputedStyle(this.el.pages);
    const pad = parseFloat(cs.paddingLeft) + parseFloat(cs.paddingRight);
    const avail = this.el.pages.clientWidth - pad - (cols - 1) * 16 - 4;
    const maxW = Math.max(...this.dims.map((d) => d.w));
    let s = avail / (cols * maxW);
    if (mode === "page") {
      // Whole page in view: label row above, page number row below.
      const maxH = Math.max(...this.dims.map((d) => d.h));
      const availH = this.el.pages.clientHeight - parseFloat(cs.paddingTop) - 64;
      s = Math.min(s, availH / maxH);
    }
    return Math.max(ZOOM_MIN, Math.min(ZOOM_MAX, s));
  }

  scaleFor(zoom) {
    return zoom === "fit" || zoom === "page" ? this.fitScale(zoom) : zoom;
  }

  rebuild(initial = false) {
    const pos = initial ? { page: this.page, offset: this.doc.reading?.offset || 0 } : this.position();
    this.pending = this.computePending();
    this.el.root.dataset.view = this.view;
    this.scale = this.scaleFor(this.zoom);
    this.updateZoomLabel();
    this.releaseAll();
    this.io?.disconnect();
    const cols = this.columns();
    const twoUp = cols.length === 2;
    const showLabels = twoUp || (this.view === "trans" && !!this.trans);
    const blocked = this.doc.job?.status === "download_failed";
    const banner = (this.view === "trans" || this.view === "side" || this.view === "stack") && !this.trans
      ? `<div class="notice reader-notice">${blocked ? "請按「重試下載」，完成後會繼續翻譯。" : ACTIVE(this.doc.job) ? "譯文會一頁一頁出現，先翻好的頁面會先顯示，可以先讀原文。" : "這份文件還沒有譯文。按右上角「翻譯」開始，翻譯期間可以先讀原文。"}</div>` : "";
    const html = [banner];
    const word = this.pending.word;
    const queued = this.doc.job?.status === "queued";
    const waiting = `<span class="translating-note"><span>${word}</span><span class="translating-dots" aria-hidden="true"><i></i><i></i><i></i></span></span>`;
    for (let i = 0; i < this.dims.length; i++) {
      const { w, h } = this.dims[i];
      const style = `width:${Math.floor(w * this.scale)}px;height:${Math.floor(h * this.scale)}px`;
      const n = i + 1;
      const pending = this.isPending(n);
      const untranslated = !pending && this.trans && this.translatedSet && !this.translatedSet.has(n);
      html.push(`<div class="page-row ${twoUp && this.view === "stack" ? "stacked" : ""}" data-page="${n}">` + cols.map((c) => {
        const busy = c === "trans" && pending && !blocked;
        const pendingTrans = c === "trans" && (!this.trans || pending);
        const label = c === "orig" ? "原文" : pending ? word : untranslated ? "此頁未翻譯，顯示原文" : "譯文";
        const tone = c !== "trans" ? "" : busy ? "run" : untranslated ? "warn" : "";
        return `<div class="page-col">
          ${showLabels && (twoUp || untranslated || pending) ? `<span class="label ${tone}">${label}</span>` : ""}
          <div class="page ${pendingTrans ? "pending" : ""} ${busy ? `translating${queued ? " queued" : ""}` : ""}" data-kind="${c}" data-page="${n}" style="${style}"${busy ? ' aria-busy="true"' : ""}>
            <div class="placeholder">${busy ? waiting : pending ? word : pendingTrans ? "尚未翻譯" : `第 ${n} 頁`}</div>
          </div></div>`;
      }).join("") + `</div><div class="page-num num">第 ${n} / ${this.dims.length} 頁</div>`);
    }
    this.el.pages.innerHTML = html.join("");
    this.rows = [...this.el.pages.querySelectorAll(".page-row")];
    this.visible.clear();
    this.io = new IntersectionObserver((entries) => {
      for (const e of entries) {
        const n = Number(e.target.dataset.page);
        // Placeholder animations only run near the viewport.
        e.target.classList.toggle("in-view", e.isIntersecting);
        if (e.isIntersecting) { this.visible.add(n); this.renderRow(n); }
        else { this.visible.delete(n); this.releaseRow(n); }
      }
    }, { root: this.el.pages, rootMargin: "600px 0px" });
    this.rows.forEach((r) => this.io.observe(r));
    this.scrollToPos(pos);
    this.onScroll(true);
    if (this.find?.all.length) this.applyHits(false);
    if (this.sideTab === "thumbs") {
      if (this.thumbsFor !== `${this.view}:${!!this.trans}:${this.dims.length}`) this.drawToc();
      else this.refreshThumbs();
    }
  }

  relayout() {
    if (!this.rows.length) return;
    const pos = this.position();
    const s = this.scaleFor(this.zoom);
    if (Math.abs(s - this.scale) < 0.002) return;
    this.scale = s;
    this.updateZoomLabel();
    for (const el of this.el.pages.querySelectorAll(".page")) {
      const { w, h } = this.dims[Number(el.dataset.page) - 1];
      el.style.width = Math.floor(w * s) + "px";
      el.style.height = Math.floor(h * s) + "px";
    }
    this.releaseAll();
    this.scrollToPos(pos);
    clearTimeout(this.rerenderTimer);
    this.rerenderTimer = setTimeout(() => { for (const n of this.visible) this.renderRow(n); }, 120);
  }

  updateZoomLabel() {
    const sel = this.el.zoom;
    const pct = Math.round(this.scale * 100);
    const fixed = typeof this.zoom === "number" && ZOOMS.find(([v]) => Number(v) === this.zoom);
    const custom = sel.querySelector('option[value="custom"]');
    custom.textContent = `${pct}%`;
    sel.value = typeof this.zoom === "string" ? this.zoom : fixed ? fixed[0] : "custom";
    sel.title = `目前 ${pct}%`;
  }

  setZoom(z) {
    this.zoom = z === "fit" || z === "page" ? z : Math.max(ZOOM_MIN, Math.min(ZOOM_MAX, Math.round(z * 100) / 100));
    this.relayout();
    this.report();
  }

  setView(v) {
    this.view = v;
    this.el.view.value = v;
    this.rebuild();
    this.report();
  }

  // ------------------------------------------------------------- position --
  position() {
    if (!this.rows.length) return { page: this.page, offset: 0 };
    const top = this.el.pages.scrollTop + 8;
    let lo = 0, hi = this.rows.length - 1;
    while (lo < hi) {
      const mid = (lo + hi + 1) >> 1;
      if (this.rows[mid].offsetTop <= top) lo = mid; else hi = mid - 1;
    }
    const row = this.rows[lo];
    const offset = Math.max(0, Math.min(1, (top - row.offsetTop) / Math.max(1, row.offsetHeight)));
    return { page: lo + 1, offset };
  }

  scrollToPos({ page, offset = 0 }) {
    const row = this.rows[Math.max(0, Math.min(this.rows.length - 1, page - 1))];
    if (!row) return;
    this.el.pages.scrollTop = row.offsetTop + offset * row.offsetHeight - 8;
  }

  goto(n) {
    this.pinned = null;
    n = Math.max(1, Math.min(this.dims.length || this.doc.pages, n));
    this.scrollToPos({ page: n, offset: 0 });
    this.onScroll(true);
  }

  visiblePage() {
    if (!this.rows.length) return this.page;
    const p = this.el.pages;
    if (p.scrollTop > 0 && p.scrollTop + p.clientHeight >= p.scrollHeight - 4) return this.rows.length;
    const probe = p.scrollTop + Math.min(p.clientHeight * 0.3, 180);
    let lo = 0, hi = this.rows.length - 1;
    while (lo < hi) {
      const mid = (lo + hi + 1) >> 1;
      if (this.rows[mid].offsetTop <= probe) lo = mid; else hi = mid - 1;
    }
    return lo + 1;
  }

  onScroll(force = false) {
    if (this.scrollRaf && !force) return;
    this.scrollRaf = requestAnimationFrame(() => {
      this.scrollRaf = null;
      const pos = this.position();
      const shown = this.visiblePage();
      if (shown !== this.page || force) {
        this.page = shown;
        if (document.activeElement !== this.el.page) this.el.page.value = shown;
      }
      this.highlightToc();
      this.markThumb(true);
      this.lastPos = pos;
      this.report();
    });
  }

  report() {
    if (!this.rows.length) return;
    const pos = this.lastPos || this.position();
    const sec = this.currentSection();
    this.opts.onPosition?.({
      page: pos.page, offset: Number(pos.offset.toFixed(4)), section: sec?.title || "",
      zoom: typeof this.zoom === "string" ? this.zoom : Number(this.zoom.toFixed(3)), view: this.view,
    });
  }

  // ------------------------------------------------------------ rendering --
  async pageProxy(kind, n) {
    if (kind === "orig") return this.origPages[n - 1];
    if (!this.trans || n > this.trans.numPages) return null;
    if (!this.transPages[n - 1]) {
      this.transPages[n - 1] = await this.trans.getPage(n).catch((e) => {
        if (this.alive && !/Transport destroyed/i.test(String(e?.message || e))) throw e;
        return null;
      });
    }
    return this.transPages[n - 1];
  }

  renderRow(n) {
    const row = this.rows[n - 1];
    if (!row) return;
    for (const el of row.querySelectorAll(".page:not(.pending)")) this.renderPage(el);
  }

  async renderPage(el) {
    const kind = el.dataset.kind, n = Number(el.dataset.page);
    const key = `${kind}:${n}`;
    const scale = this.scale;
    if (el.dataset.scale === String(scale) && el.querySelector("canvas")) return;
    this.renderTasks.get(key)?.cancel();
    el.dataset.scale = String(scale);
    const page = await this.pageProxy(kind, n);
    if (!page || !this.alive || el.dataset.scale !== String(scale)) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 3);
    const viewport = page.getViewport({ scale });
    // One canvas pixel per device pixel: the element box is rounded to whole
    // CSS pixels, so draw exactly that many device pixels and stretch the page
    // by the tiny remainder instead of letting the browser resample the bitmap.
    const cssW = parseFloat(el.style.width) || viewport.width, cssH = parseFloat(el.style.height) || viewport.height;
    const canvas = document.createElement("canvas");
    canvas.width = Math.round(cssW * dpr);
    canvas.height = Math.round(cssH * dpr);
    const task = page.render({
      canvas,
      canvasContext: canvas.getContext("2d", { alpha: false }),
      viewport,
      transform: [canvas.width / viewport.width, 0, 0, canvas.height / viewport.height, 0, 0],
    });
    this.renderTasks.set(key, task);
    try {
      await task.promise;
    } catch (e) {
      if (e?.name !== "RenderingCancelledException") console.warn(e);
      return;
    } finally {
      if (this.renderTasks.get(key) === task) this.renderTasks.delete(key);
    }
    if (!this.alive || el.dataset.scale !== String(scale)) return;
    el.querySelector("canvas")?.remove();
    dropTextLayer(el);
    el.querySelector(".placeholder")?.setAttribute("hidden", "");
    el.prepend(canvas);
    this.snap(canvas);
    // Text layer: lets the reader select and copy text on both sides.
    el.style.setProperty("--scale-factor", String(scale));
    el.style.setProperty("--total-scale-factor", String(scale));
    const layer = document.createElement("div");
    layer.className = "textLayer";
    el.append(layer);
    try {
      const items = [];
      const tl = new pdfjsLib.TextLayer({ textContentSource: gridSource(page, items), container: layer, viewport });
      await tl.render();
      if (layer.isConnected) {
        bindGrid(layer, tl.textDivs, items);
        addTextLayer(layer);
      }
    } catch { layer.remove(); }
    // Canvas and TextLayer don't expose PDF links. Only enable internal
    // destinations, never actions or scripts embedded in a document.
    const pdf = kind === "orig" ? this.orig : this.trans;
    const annotations = await page.getAnnotations({ intent: "display" }).catch(() => []);
    if (!this.alive || !canvas.isConnected || el.dataset.scale !== String(scale)) return;
    for (const a of annotations) {
      if (a.subtype !== "Link" || !a.dest || !a.rect) continue;
      const [x, y] = viewport.convertToViewportPoint(a.rect[0], a.rect[1]);
      const [u, v] = viewport.convertToViewportPoint(a.rect[2], a.rect[3]);
      const link = document.createElement("button");
      link.className = "pdf-reference";
      link.type = "button";
      link.title = "跳至文件內的引用位置";
      Object.assign(link.style, {
        left: Math.min(x, u) / viewport.width * 100 + "%",
        top: Math.min(y, v) / viewport.height * 100 + "%",
        width: Math.abs(u - x) / viewport.width * 100 + "%",
        height: Math.abs(v - y) / viewport.height * 100 + "%",
      });
      link.onclick = () => this.followReference(pdf, kind, a.dest).catch(() => {});
      el.append(link);
    }
  }

  async followReference(pdf, kind, dest) {
    if (typeof dest === "string") dest = await pdf.getDestination(dest);
    if (!Array.isArray(dest)) return;
    const index = Number.isInteger(dest[0]) ? dest[0] : await pdf.getPageIndex(dest[0]);
    if (!this.rows[index]) return;
    const page = await pdf.getPage(index + 1).catch((e) => {
      if (this.alive && !/Transport destroyed/i.test(String(e?.message || e))) throw e;
      return null;
    });
    if (!page || !this.alive || pdf !== (kind === "orig" ? this.orig : this.trans)) return;
    const el = this.rows[index]?.querySelector(`.page[data-kind="${kind}"]`);
    if (!el) return;
    const vp = page.getViewport({ scale: 1 });
    const y = dest[1]?.name === "XYZ" ? dest[3] : dest[1]?.name === "FitH" ? dest[2] : null;
    const frac = Number.isFinite(y) ? vp.convertToViewportPoint(dest[2] || 0, y)[1] / vp.height : 0;
    this.pinned = null;
    this.el.pages.scrollTop = this.pageTop(el) + Math.min(1, Math.max(0, frac)) * el.offsetHeight - 24;
    this.onScroll(true);
  }

  // Shift the bitmap by the sub-pixel part of its position so every canvas
  // pixel lands on a device pixel (a page centred at x.5 CSS px, or a row at a
  // fractional offset under 125 % / 150 % display scaling, is otherwise
  // resampled and the text goes soft).
  snap(canvas) {
    const dpr = Math.min(window.devicePixelRatio || 1, 3);
    canvas.style.transform = "";
    const r = canvas.getBoundingClientRect();
    const frac = (v) => ((v * dpr) % 1 + 1) % 1;
    const fx = frac(r.left), fy = frac(r.top);
    const dx = fx > 0.5 ? 1 - fx : -fx, dy = fy > 0.5 ? 1 - fy : -fy;
    if (Math.abs(dx) > 0.01 || Math.abs(dy) > 0.01) canvas.style.transform = `translate(${dx / dpr}px, ${dy / dpr}px)`;
  }

  releaseRow(n) {
    const row = this.rows[n - 1];
    if (!row) return;
    for (const el of row.querySelectorAll(".page")) {
      this.renderTasks.get(`${el.dataset.kind}:${n}`)?.cancel();
      const c = el.querySelector("canvas");
      if (c) { c.width = 0; c.height = 0; c.remove(); }
      dropTextLayer(el);
      el.querySelector(".placeholder")?.removeAttribute("hidden");
      delete el.dataset.scale;
    }
  }

  releaseAll() {
    for (const t of this.renderTasks.values()) t.cancel();
    this.renderTasks.clear();
    for (let n = 1; n <= this.rows.length; n++) this.releaseRow(n);
  }

  // --------------------------------------------------------------- search --
  // One box, no options: exact phrase first (case, width, spacing and line
  // breaks ignored); when nothing matches the server falls back to close
  // matches and says so.
  setupFind(q) {
    this.find = { q: "", all: [], hits: [], idx: -1, approx: false, hidden: 0, ctrl: null, timer: 0 };
    const input = this.el.findInput;
    this.el.findBtn.onclick = () => (this.el.find.hidden ? this.openFind() : this.closeFind());
    q("find-close").onclick = () => this.closeFind();
    q("find-next").onclick = () => this.stepHit(1);
    q("find-prev").onclick = () => this.stepHit(-1);
    this.el.findCount.onclick = () => { if (this.find.all.length || this.find.q) this.showResults(this.el.findResults.hidden); };
    input.addEventListener("input", () => {
      clearTimeout(this.find.timer);
      this.find.timer = setTimeout(() => this.runSearch(input.value), 220);
    });
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        clearTimeout(this.find.timer);
        if (input.value.trim() !== this.find.q) this.runSearch(input.value, true);
        else { this.stepHit(e.shiftKey ? -1 : 1); this.showResults(false); }
      } else if (e.key === "Escape") { e.preventDefault(); this.closeFind(); }
      else if (e.key === "ArrowDown" && !this.el.findResults.hidden) { e.preventDefault(); this.el.findResults.querySelector("button")?.focus(); }
    });
    // The input and the result list handle Escape themselves; this covers the buttons.
    this.el.find.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !e.defaultPrevented) { e.preventDefault(); this.closeFind(); }
    });
    this.el.findResults.addEventListener("click", (e) => {
      const b = e.target.closest("button[data-hit]");
      if (!b) return;
      this.showHit(Number(b.dataset.hit));
      this.showResults(false);
      if (this.narrow) input.blur();
    });
    this.el.findResults.addEventListener("keydown", (e) => {
      const items = [...this.el.findResults.querySelectorAll("button[data-hit]")];
      const i = items.indexOf(document.activeElement);
      if (e.key === "ArrowDown") { e.preventDefault(); items[Math.min(items.length - 1, i + 1)]?.focus(); }
      else if (e.key === "ArrowUp") { e.preventDefault(); if (i <= 0) input.focus(); else items[i - 1].focus(); }
      else if (e.key === "Escape") { e.preventDefault(); this.showResults(false); input.focus(); }
    });
  }

  openFind() {
    const panel = this.el.find;
    const sel = String(window.getSelection?.() || "").trim();
    panel.hidden = false;
    this.el.findBtn.setAttribute("aria-expanded", "true");
    const input = this.el.findInput;
    if (sel && sel.length <= 80 && !sel.includes("\n") && sel !== input.value) { input.value = sel; this.runSearch(sel); }
    input.focus();
    input.select();
  }

  closeFind() {
    this.el.find.hidden = true;
    this.el.findBtn.setAttribute("aria-expanded", "false");
    this.find.ctrl?.abort();
    clearTimeout(this.find.timer);
    Object.assign(this.find, { q: "", all: [], hits: [], idx: -1, approx: false, hidden: 0 });
    this.el.findInput.value = "";
    this.el.findResults.hidden = true;
    this.el.findCount.textContent = "";
    this.clearHighlights();
    this.el.pages.focus({ preventScroll: true });
  }

  async runSearch(raw, jump = false) {
    const q = raw.trim();
    const f = this.find;
    f.ctrl?.abort();
    if (!q) {
      Object.assign(f, { q: "", all: [], hits: [], idx: -1, approx: false, hidden: 0 });
      this.clearHighlights(); this.el.findCount.textContent = ""; this.showResults(false);
      return;
    }
    f.q = q;
    f.ctrl = new AbortController();
    this.el.findCount.textContent = "搜尋中";
    let data;
    try {
      const r = await fetch(`/api/docs/${this.doc.id}/search?q=${encodeURIComponent(q)}`, { signal: f.ctrl.signal });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      data = await r.json();
    } catch (e) {
      if (e.name === "AbortError") return;
      this.el.findCount.textContent = "搜尋失敗";
      return;
    }
    if (!this.alive || f.q !== q) return;
    f.all = data.hits || [];
    f.approx = !!data.approx;
    f.truncated = !!data.truncated;
    this.applyHits(true, jump);
  }

  // Keep the hits of the sides currently shown; start from the reading position.
  applyHits(fresh, jump = false) {
    const f = this.find;
    const cols = new Set(this.columns());
    const prev = f.hits[f.idx];
    // In a single pane navigate directly to the visible counterpart. In
    // parallel views the two highlights share a single result and step.
    f.hits = f.all.map((h) => cols.has(h.kind) ? h : h.peer).filter(Boolean);
    f.hidden = f.all.length - f.hits.length;
    if (fresh || !prev) {
      const here = this.lastPos?.page || this.page;
      const at = f.hits.findIndex((h) => h.page >= here);
      f.idx = f.hits.length ? (at < 0 ? 0 : at) : -1;
    } else {
      f.idx = Math.max(0, f.hits.indexOf(prev));
    }
    this.paintHighlights();
    this.drawResults();
    this.updateCount();
    if (fresh) this.showResults(!jump && f.hits.length > 0 && document.activeElement === this.el.findInput);
    // Jump when results first become visible (new search, or a view that now shows them).
    if (f.idx >= 0 && (fresh || jump || !prev)) this.showHit(f.idx, true);
  }

  updateCount() {
    const f = this.find;
    const c = this.el.findCount;
    if (!f.q) { c.textContent = ""; return; }
    if (!f.hits.length) { c.textContent = f.hidden ? `${f.hidden} 筆在${f.all[0].kind === "orig" ? "原文" : "譯文"}` : "找不到"; c.classList.add("none"); return; }
    c.classList.remove("none");
    c.textContent = `${f.approx ? "相近 " : ""}${f.idx + 1} / ${f.hits.length}${f.truncated ? "+" : ""}`;
  }

  drawResults() {
    const f = this.find;
    const side = (k) => (k === "orig" ? "原文" : "譯文");
    const other = f.hidden ? `<p class="find-note">${side(f.all.find((h) => !this.columns().includes(h.kind)).kind)}另有 ${f.hidden} 筆，切換到「左右對照」就能看到。</p>` : "";
    const head = f.approx ? `<p class="find-note">沒有完全相同的字，以下是相近的結果。</p>` : "";
    if (!f.hits.length) {
      this.el.findResults.innerHTML = head + (other || `<p class="find-note">找不到「${esc(f.q)}」。可以試試較短的關鍵字。</p>`);
      return;
    }
    const twoSides = new Set(f.hits.map((h) => h.kind)).size > 1;
    this.el.findResults.innerHTML = head + f.hits.map((h, i) => `<button type="button" class="find-item" data-hit="${i}"${i === f.idx ? ' aria-current="true"' : ""}>
        <span class="find-where num">第 ${h.page} 頁${twoSides ? ` · ${side(h.kind)}` : ""}${h.peer ? ` · 對照「${esc(h.peer.snippet.match)}」` : ""}</span>
        <span class="find-snip">${esc(h.snippet.pre)}<mark>${esc(h.snippet.match)}</mark>${esc(h.snippet.post)}</span>
      </button>`).join("") + other;
  }

  showResults(show) {
    const r = this.el.findResults;
    r.hidden = !show;
    if (show) r.querySelector('[aria-current="true"]')?.scrollIntoView({ block: "nearest" });
  }

  clearHighlights() {
    for (const el of this.el.pages.querySelectorAll(".hl-layer")) el.remove();
  }

  paintHighlights() {
    this.clearHighlights();
    const byPage = new Map();
    this.find.hits.forEach((h, i) => {
      for (const item of h.peer ? [h, h.peer] : [h]) {
        const key = `${item.kind}:${item.page}`;
        if (!byPage.has(key)) byPage.set(key, []);
        byPage.get(key).push([item, i]);
      }
    });
    for (const [key, list] of byPage) {
      const [kind, page] = key.split(":");
      const el = this.el.pages.querySelector(`.page[data-kind="${kind}"][data-page="${page}"]`);
      if (!el) continue;
      const layer = document.createElement("div");
      layer.className = "hl-layer";
      layer.setAttribute("aria-hidden", "true");
      layer.innerHTML = list.map(([h, i]) => h.rects.map(([x0, y0, x1, y1]) =>
        `<i data-hit="${i}" style="left:${(x0 * 100).toFixed(3)}%;top:${(y0 * 100).toFixed(3)}%;width:${((x1 - x0) * 100).toFixed(3)}%;height:${((y1 - y0) * 100).toFixed(3)}%"></i>`).join("")).join("");
      el.append(layer);
    }
    this.markCurrent();
  }

  markCurrent() {
    for (const el of this.el.pages.querySelectorAll(".hl-layer i.current")) el.classList.remove("current");
    for (const el of this.el.pages.querySelectorAll(`.hl-layer i[data-hit="${this.find.idx}"]`)) el.classList.add("current");
    for (const el of this.el.findResults.querySelectorAll("[aria-current]")) el.removeAttribute("aria-current");
    this.el.findResults.querySelector(`[data-hit="${this.find.idx}"]`)?.setAttribute("aria-current", "true");
  }

  stepHit(d) {
    const f = this.find;
    if (!f.hits.length) return;
    this.showHit((f.idx + d + f.hits.length) % f.hits.length);
  }

  showHit(i, scroll = true) {
    const f = this.find;
    const h = f.hits[i];
    if (!h) return;
    f.idx = i;
    this.updateCount();
    this.markCurrent();
    if (!scroll) return;
    const el = this.el.pages.querySelector(`.page[data-kind="${h.kind}"][data-page="${h.page}"]`);
    if (!el) return;
    this.pinned = null;
    const box = this.el.pages.getBoundingClientRect();
    const r = el.getBoundingClientRect();
    const y = r.top - box.top + this.el.pages.scrollTop + (h.rects[0]?.[1] || 0) * r.height;
    const x = r.left - box.left + this.el.pages.scrollLeft + (h.rects[0]?.[0] || 0) * r.width;
    const top = Math.max(0, y - this.el.pages.clientHeight * 0.35);
    const far = Math.abs(top - this.el.pages.scrollTop) > this.el.pages.clientHeight * 6;
    const left = x < this.el.pages.scrollLeft || x > this.el.pages.scrollLeft + this.el.pages.clientWidth - 40
      ? Math.max(0, x - this.el.pages.clientWidth * 0.3) : this.el.pages.scrollLeft;
    this.el.pages.scrollTo({ top, left, behavior: far || REDUCED_MOTION() ? "instant" : "smooth" });
  }

  destroy() {
    this.alive = false;
    this.find?.ctrl?.abort();
    clearTimeout(this.find?.timer);
    clearTimeout(this.pollTimer);
    clearTimeout(this.rerenderTimer);
    window.removeEventListener("keydown", this.onKey);
    this.resizeObs?.disconnect();
    this.tocResizeObs?.disconnect();
    cancelAnimationFrame(this.followRaf);
    this.io?.disconnect();
    this.thumbIO?.disconnect();
    this.menuAbort?.abort();
    this.releaseAll();
    this.origTask?.destroy().catch(() => {});
    this.transTask?.destroy().catch(() => {});
  }
}
