// 自訂下拉選單：把 <select class="select"> 換成圓角按鈕＋浮層清單。
// 原生 select 保留在 DOM 裡（隱藏），讀寫 .value、監聽 change 的程式碼都不用改。

const CHEVRON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 9l6 6 6-6"/></svg>';
const CHECK = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>';
const VALUE = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value");
const INDEX = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "selectedIndex");
const PILL_CONTEXT = ".topbar, .reader-bar";
let seq = 0;
let openMenu = null; // { sel, btn, menu, active, cleanup }

function sync(sel) {
  const btn = sel._selBtn;
  if (!btn) return;
  const opt = sel.options[INDEX.get.call(sel)];
  btn.querySelector(".sel-value").textContent = opt ? opt.textContent : "";
  btn.disabled = sel.disabled;
  if (openMenu?.sel === sel) close(false);
}

export function enhanceSelect(sel) {
  if (sel._selBtn) return;
  const id = sel.id || `sel-${++seq}`;
  const wrap = document.createElement("span");
  wrap.className = "sel";
  for (const c of sel.classList) if (c !== "select") wrap.classList.add(c);
  if (sel.closest(PILL_CONTEXT)) wrap.classList.add("sel-pill");
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "sel-trigger";
  btn.id = `${id}-btn`;
  btn.setAttribute("aria-haspopup", "listbox");
  btn.setAttribute("aria-expanded", "false");
  btn.innerHTML = `<span class="sel-value"></span>${CHEVRON}`;
  const label = sel.getAttribute("aria-label");
  if (label) btn.setAttribute("aria-label", label);
  if (sel.id) {
    for (const l of document.querySelectorAll(`label[for="${CSS.escape(sel.id)}"]`)) {
      l.htmlFor = btn.id;
      if (!label) { l.id ||= `${id}-label`; btn.setAttribute("aria-labelledby", `${l.id} ${btn.id}`); }
    }
  }
  if (sel.title) btn.title = sel.title;
  sel.replaceWith(wrap);
  wrap.append(sel, btn);
  sel._selBtn = btn;

  Object.defineProperty(sel, "value", {
    configurable: true,
    get() { return VALUE.get.call(sel); },
    set(v) { VALUE.set.call(sel, v); sync(sel); },
  });
  Object.defineProperty(sel, "selectedIndex", {
    configurable: true,
    get() { return INDEX.get.call(sel); },
    set(v) { INDEX.set.call(sel, v); sync(sel); },
  });
  new MutationObserver(() => sync(sel)).observe(sel, { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ["disabled"] });

  btn.addEventListener("click", () => (openMenu?.sel === sel ? close() : open(sel)));
  btn.addEventListener("keydown", (e) => {
    if (["ArrowDown", "ArrowUp", "Enter", " "].includes(e.key)) { e.preventDefault(); open(sel); }
  });
  sync(sel);
}

function enabledIndexes(sel) {
  return [...sel.options].map((o, i) => (o.disabled || openMenu?.items[i].hidden ? -1 : i)).filter((i) => i >= 0);
}

function open(sel) {
  close(false);
  const btn = sel._selBtn;
  if (btn.disabled) return;
  const menu = document.createElement("div");
  menu.className = "sel-menu";
  menu.setAttribute("role", "listbox");
  menu.tabIndex = -1;
  const lbl = btn.getAttribute("aria-label");
  if (lbl) menu.setAttribute("aria-label", lbl);
  const current = INDEX.get.call(sel);
  menu.innerHTML = [...sel.options].map((o, i) =>
    `<div class="sel-opt" role="option" id="${btn.id}-o${i}" data-i="${i}" aria-selected="${i === current}" ${o.disabled ? 'aria-disabled="true"' : ""}${o.hidden ? " hidden" : ""}>${CHECK}<span></span></div>`).join("");
  const items = [...menu.children];
  const labels = items.map((el, i) => {
    const option = sel.options[i];
    const name = option.dataset.name;
    el.lastChild.textContent = option.textContent;
    if (name && name !== option.textContent) {
      const subtitle = document.createElement("small");
      subtitle.textContent = name;
      el.lastChild.append(subtitle);
    }
    return (option.value + " " + (name || "")).toLowerCase();
  });
  let search;
  if (sel.dataset.search) {
    search = document.createElement("input");
    search.type = "search";
    search.className = "input sel-search";
    search.placeholder = sel.dataset.search;
    search.setAttribute("aria-label", search.placeholder);
    search.autocomplete = "off";
    const count = document.createElement("div");
    count.className = "sel-count small muted";
    count.setAttribute("role", "status");
    menu.prepend(search, count);
    const list = document.createElement("div");
    list.setAttribute("role", "listbox");
    list.id = btn.id + "-options";
    menu.removeAttribute("role");
    list.append(...items);
    menu.append(list);
    search.setAttribute("role", "combobox");
    search.setAttribute("aria-expanded", "true");
    search.setAttribute("aria-controls", list.id);
    count.textContent = `共 ${items.length} 個模型`;
    search.oninput = () => {
      const words = search.value.trim().toLowerCase().split(/\s+/);
      items.forEach((el, i) => { el.hidden = sel.options[i].hidden || !words.every(w => labels[i].includes(w)); });
      const matches = enabledIndexes(sel);
      count.textContent = matches.length ? `符合 ${matches.length} 個模型` : "找不到符合的模型，請換個關鍵字或手動輸入 ID";
      openMenu.active = -1;
      search.removeAttribute("aria-activedescendant");
      menu.scrollTop = 0;
      setActive(matches[0]);
    };
  }
  (btn.closest("dialog[open]") || document.body).append(menu);
  if (menu.showPopover) { menu.popover = "manual"; menu.showPopover(); }
  btn.setAttribute("aria-expanded", "true");
  btn.setAttribute("aria-controls", menu.id = `${btn.id}-menu`);
  openMenu = { sel, btn, menu, items, search, active: current };
  place();
  setActive(current >= 0 ? current : enabledIndexes(sel)[0], true);
  (search || menu).focus({ preventScroll: true });

  let typed = "", typedAt = 0;
  menu.addEventListener("keydown", (e) => {
    if (e.isComposing || (search && !["ArrowDown", "ArrowUp", "Enter", "Escape", "Tab", "PageDown", "PageUp"].includes(e.key))) return;
    const list = enabledIndexes(sel);
    const pos = list.indexOf(openMenu.active);
    if (e.key === "ArrowDown") { e.preventDefault(); setActive(list[Math.min(list.length - 1, pos + 1)]); }
    else if (e.key === "ArrowUp") { e.preventDefault(); setActive(list[Math.max(0, pos - 1)]); }
    else if (e.key === "Home") { e.preventDefault(); setActive(list[0]); }
    else if (e.key === "End") { e.preventDefault(); setActive(list[list.length - 1]); }
    else if (e.key === "PageDown") { e.preventDefault(); setActive(list[Math.min(list.length - 1, pos + 8)]); }
    else if (e.key === "PageUp") { e.preventDefault(); setActive(list[Math.max(0, pos - 8)]); }
    else if (e.key === "Enter" || e.key === " ") { e.preventDefault(); if (list.length) choose(openMenu.active); }
    else if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); close(); }
    else if (e.key === "Tab") { close(false); }
    else if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) {
      const now = Date.now();
      typed = now - typedAt > 700 ? e.key.toLowerCase() : typed + e.key.toLowerCase();
      typedAt = now;
      const hit = list.find((i) => sel.options[i].textContent.trim().toLowerCase().startsWith(typed));
      if (hit !== undefined) setActive(hit);
    }
  });
  menu.addEventListener("pointermove", (e) => {
    const o = e.target.closest(".sel-opt");
    if (o && o.getAttribute("aria-disabled") !== "true") setActive(Number(o.dataset.i), false);
  });
  menu.addEventListener("click", (e) => {
    const o = e.target.closest(".sel-opt");
    if (o && o.getAttribute("aria-disabled") !== "true") choose(Number(o.dataset.i));
  });

  const outside = (e) => { if (!menu.contains(e.target) && !btn.contains(e.target)) close(false); };
  const onScroll = (e) => { if (!menu.contains(e.target)) close(false); };
  const onResize = () => search ? place() : close(false);
  document.addEventListener("pointerdown", outside, true);
  window.addEventListener("scroll", onScroll, true);
  window.addEventListener("resize", onResize);
  openMenu.cleanup = () => {
    document.removeEventListener("pointerdown", outside, true);
    window.removeEventListener("scroll", onScroll, true);
    window.removeEventListener("resize", onResize);
  };
}

function place() {
  const { btn, menu } = openMenu;
  const r = btn.getBoundingClientRect();
  const vw = document.documentElement.clientWidth, vh = window.innerHeight;
  menu.style.minWidth = `${Math.min(vw - 16, Math.max(openMenu.search ? 340 : 160, r.width))}px`;
  const below = vh - r.bottom - 12, above = r.top - 12;
  const want = Math.min(320, menu.scrollHeight);
  const up = below < want && above > below;
  menu.style.maxHeight = `${Math.max(120, Math.min(320, up ? above : below))}px`;
  menu.classList.toggle("up", up);
  const w = menu.offsetWidth;
  menu.style.left = `${Math.max(8, Math.min(r.left, vw - w - 8))}px`;
  if (up) { menu.style.top = "auto"; menu.style.bottom = `${vh - r.top + 6}px`; }
  else { menu.style.bottom = "auto"; menu.style.top = `${r.bottom + 6}px`; }
}

function setActive(i, center = false) {
  if (!openMenu || i === undefined || i < 0) return;
  const { menu, btn } = openMenu;
  menu.querySelector(".sel-opt.active")?.classList.remove("active");
  const el = openMenu.items[i];
  if (!el) return;
  el.classList.add("active");
  openMenu.active = i;
  (openMenu.search || menu).setAttribute("aria-activedescendant", el.id);
  if (center) menu.scrollTop = el.offsetTop - menu.clientHeight / 2 + el.offsetHeight / 2;
  else el.scrollIntoView({ block: "nearest" });
  btn.setAttribute("aria-activedescendant", el.id);
}

function choose(i) {
  if (!openMenu) return;
  const { sel } = openMenu;
  close();
  if (i === undefined || i < 0 || (INDEX.get.call(sel) === i && !sel.dataset.search)) return;
  INDEX.set.call(sel, i);
  sync(sel);
  sel.dispatchEvent(new Event("input", { bubbles: true }));
  sel.dispatchEvent(new Event("change", { bubbles: true }));
}

function close(focus = true) {
  if (!openMenu) return;
  const { btn, menu, cleanup } = openMenu;
  openMenu = null;
  cleanup?.();
  btn.setAttribute("aria-expanded", "false");
  btn.removeAttribute("aria-activedescendant");
  menu.remove();
  if (focus && btn.isConnected) btn.focus({ preventScroll: true });
}

/** Enhance every select.select now and whenever new ones are inserted. */
export function autoEnhance(root = document.body) {
  root.querySelectorAll("select.select").forEach(enhanceSelect);
  new MutationObserver((muts) => {
    for (const m of muts) {
      for (const n of m.addedNodes) {
        if (n.nodeType !== 1) continue;
        if (n.matches("select.select")) enhanceSelect(n);
        else n.querySelectorAll?.("select.select").forEach(enhanceSelect);
      }
    }
  }).observe(root, { childList: true, subtree: true });
}
