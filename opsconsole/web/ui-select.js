import { icon } from "./icons.js";

const esc = value => String(value ?? "").replace(/[&<>"']/g, ch => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
}[ch]));

let activeMenu = null;

function closeActiveMenu() {
  if (!activeMenu) return;
  const { root, trigger, menu } = activeMenu;
  root.classList.remove("open");
  trigger.setAttribute("aria-expanded", "false");
  menu.hidden = true;
  activeMenu = null;
}

document.addEventListener("pointerdown", event => {
  if (!activeMenu) return;
  if (!activeMenu.root.contains(event.target) && !activeMenu.menu.contains(event.target)) {
    closeActiveMenu();
  }
});
document.addEventListener("keydown", event => {
  if (event.key === "Escape" && activeMenu) {
    event.stopPropagation();
    const t = activeMenu.trigger;
    closeActiveMenu();
    t.focus();
  }
});
window.addEventListener("resize", closeActiveMenu);
window.addEventListener("scroll", closeActiveMenu, true);

function positionMenu(trigger, menu) {
  const rect = trigger.getBoundingClientRect();
  menu.style.minWidth = `${Math.max(rect.width, 180)}px`;
  menu.style.maxWidth = `${Math.min(window.innerWidth - 20, Math.max(rect.width, 360))}px`;
  menu.hidden = false;
  const menuHeight = Math.min(280, menu.scrollHeight + 8);
  const spaceBelow = window.innerHeight - rect.bottom - 12;
  const spaceAbove = rect.top - 12;
  const openUp = spaceBelow < menuHeight && spaceAbove > spaceBelow;
  const top = openUp ? Math.max(10, rect.top - menuHeight - 6) : Math.min(window.innerHeight - menuHeight - 10, rect.bottom + 6);
  const left = Math.max(10, Math.min(rect.left, window.innerWidth - Math.max(rect.width, menu.offsetWidth) - 10));
  menu.style.top = `${top}px`;
  menu.style.left = `${left}px`;
  menu.style.maxHeight = `${Math.max(120, Math.min(280, openUp ? spaceAbove - 6 : spaceBelow - 6))}px`;
}

export function statusMeta(item) {
  if (!item || item.provider === "local" || item.id === "local") {
    return { dot: "ok", text: "始终可用 · 内置离线", short: "可用", tone: "ok" };
  }
  if (item.status === "ok") {
    const ms = item.latency_ms != null ? ` · ${item.latency_ms}ms` : "";
    return { dot: "ok", text: `可用${ms}`, short: `可用${ms}`, tone: "ok" };
  }
  if (item.status === "error") {
    const reason = item.status_error ? ` · ${item.status_error}` : "";
    return { dot: "bad", text: `不可用${reason}`, short: "不可用", tone: "bad" };
  }
  return { dot: "gray", text: "未测试连通性", short: "未测试", tone: "gray" };
}

/**
 * Rich Model Picker dropdown showing availability status, latency, and default badge.
 */
export function mountModelPicker(container, { models = [], selectedId = "local", dark = false, onChange } = {}) {
  if (!container) return;
  const list = models.length ? models : [{
    id: "local", name: "本地规则与算网决策引擎", model: "内置离线引擎", provider: "local", status: "ok",
  }];
  let current = list.find(m => m.id === selectedId) || list[0];

  const root = document.createElement("div");
  root.className = `ui-select model-select${dark ? " dark" : ""}`;

  const trigger = document.createElement("button");
  trigger.type = "button";
  trigger.className = "ui-select-trigger";
  trigger.setAttribute("aria-haspopup", "listbox");
  trigger.setAttribute("aria-expanded", "false");

  const menu = document.createElement("div");
  menu.className = `ui-select-menu model-menu${dark ? " dark" : ""}`;
  menu.setAttribute("role", "listbox");
  menu.hidden = true;

  function renderTrigger() {
    const meta = statusMeta(current);
    trigger.innerHTML = `<span class="ui-sel-main">
        <i class="status-dot ${meta.dot}"></i>
        <span class="ui-sel-label">${esc(current.name)}</span>
        <span class="ui-sel-badge ${meta.tone}">${esc(meta.short)}</span>
      </span>
      <span class="ui-sel-arrow">${icon("down", 14)}</span>`;
  }

  function renderOptions() {
    menu.innerHTML = list.map(item => {
      const meta = statusMeta(item);
      const selected = item.id === current.id;
      const sub = item.provider === "local"
        ? meta.text
        : `${item.model} · ${meta.text}`;
      return `<button type="button" class="ui-select-opt ${selected ? "selected" : ""}" role="option"
        aria-selected="${selected}" data-val="${esc(item.id)}" title="${esc(sub)}">
        <span class="opt-row">
          <i class="status-dot ${meta.dot}"></i>
          <strong class="opt-title">${esc(item.name)}</strong>
          ${item.is_default ? '<span class="opt-tag">默认</span>' : ""}
          <span class="opt-check">${selected ? icon("check", 14) : ""}</span>
        </span>
        <span class="opt-sub ${meta.tone}">${esc(sub)}</span>
      </button>`;
    }).join("");
  }

  trigger.addEventListener("click", event => {
    event.stopPropagation();
    if (activeMenu?.root === root) {
      closeActiveMenu();
      return;
    }
    closeActiveMenu();
    renderOptions();
    root.classList.add("open");
    trigger.setAttribute("aria-expanded", "true");
    positionMenu(trigger, menu);
    activeMenu = { root, trigger, menu };
  });

  menu.addEventListener("click", event => {
    const btn = event.target.closest(".ui-select-opt");
    if (!btn) return;
    const found = list.find(m => m.id === btn.dataset.val);
    if (!found) return;
    current = found;
    renderTrigger();
    closeActiveMenu();
    onChange?.(current);
  });

  renderTrigger();
  root.append(trigger, menu);
  container.replaceChildren(root);
  return {
    getValue: () => current.id,
    getModel: () => current,
  };
}

/**
 * Upgrade native <select> controls inside container into sleek custom dropdowns
 * while keeping the underlying <select> completely synced for FormData & change events.
 */
export function enhanceSelects(container, { dark = false } = {}) {
  if (!container) return;
  for (const select of container.querySelectorAll("select")) {
    if (select.dataset.enhanced === "1") continue;
    select.dataset.enhanced = "1";
    const isDark = dark || Boolean(select.closest(".terminal-dialog"));
    const root = document.createElement("div");
    root.className = `ui-select${isDark ? " dark" : ""}`;

    const trigger = document.createElement("button");
    trigger.type = "button";
    trigger.className = "ui-select-trigger";
    trigger.setAttribute("aria-haspopup", "listbox");
    trigger.setAttribute("aria-expanded", "false");
    if (select.getAttribute("aria-label")) trigger.setAttribute("aria-label", select.getAttribute("aria-label"));

    const menu = document.createElement("div");
    menu.className = `ui-select-menu${isDark ? " dark" : ""}`;
    menu.setAttribute("role", "listbox");
    menu.hidden = true;

    function syncTrigger() {
      const opt = select.selectedOptions[0] || select.options[0];
      trigger.disabled = select.disabled;
      trigger.innerHTML = `<span class="ui-sel-label">${esc(opt ? opt.textContent : "")}</span>
        <span class="ui-sel-arrow">${icon("down", 14)}</span>`;
    }

    function buildMenu() {
      menu.innerHTML = Array.from(select.options).map(opt => {
        const selected = opt.value === select.value;
        return `<button type="button" class="ui-select-opt simple ${selected ? "selected" : ""}" role="option"
          aria-selected="${selected}" data-val="${esc(opt.value)}" ${opt.disabled ? "disabled" : ""}>
          <span class="opt-title">${esc(opt.textContent)}</span>
          <span class="opt-check">${selected ? icon("check", 14) : ""}</span>
        </button>`;
      }).join("");
    }

    trigger.addEventListener("click", event => {
      event.stopPropagation();
      if (select.disabled) return;
      if (activeMenu?.root === root) {
        closeActiveMenu();
        return;
      }
      closeActiveMenu();
      buildMenu();
      root.classList.add("open");
      trigger.setAttribute("aria-expanded", "true");
      positionMenu(trigger, menu);
      activeMenu = { root, trigger, menu };
    });

    menu.addEventListener("click", event => {
      const btn = event.target.closest(".ui-select-opt");
      if (!btn || btn.disabled) return;
      if (select.value !== btn.dataset.val) {
        select.value = btn.dataset.val;
        select.dispatchEvent(new Event("change", { bubbles: true }));
      }
      syncTrigger();
      closeActiveMenu();
      trigger.focus();
    });

    select.addEventListener("change", syncTrigger);
    select.classList.add("sr-select");
    select.parentNode.insertBefore(root, select);
    root.append(select, trigger, menu);
    syncTrigger();
  }
}
