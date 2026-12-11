import { enhanceSelects, mountModelPicker, statusMeta } from "./ui-select.js";

export function mountAssistant(dialog, assetId, terminal, canPaste) {
  const pane = dialog.querySelector(".terminal-assistant");
  const toggle = dialog.querySelector("[data-assistant-toggle]");
  const analyze = dialog.querySelector("[data-assistant-selection]");
  const modelSlot = pane.querySelector("[data-assistant-model]");
  const form = pane.querySelector("form");
  const mode = form.elements.mode;
  const question = form.elements.question;
  const output = form.elements.output;
  const submit = form.querySelector('[type="submit"]');
  const status = pane.querySelector(".assistant-status");
  const disclosure = pane.querySelector(".assistant-disclosure");
  const result = pane.querySelector(".assistant-result");
  const url = "/api/servers/" + encodeURIComponent(assetId) + "/terminal-assistant";
  const lifetime = new AbortController();
  let pending;
  let selectedModelId = "local";
  let selectedModel = null;

  enhanceSelects(pane, { dark: true });

  function updateDisclosure() {
    if (!selectedModel || selectedModelId === "local") {
      disclosure.textContent = dialog.dataset.admin === "1"
        ? "当前使用本地排障建议。可在左侧「系统设置 → AI 模型设置」中添加或测试大模型。"
        : "当前使用本地排障建议（可在上方切换管理员已配置的模型）。";
      return;
    }
    const meta = statusMeta(selectedModel);
    const hint = selectedModel.status === "error"
      ? `（上次检测不可用：${selectedModel.status_error || "连接异常"}，失败时将自动降级为本地建议）`
      : `（状态：${meta.short}）`;
    disclosure.textContent = `当前模型：${selectedModel.name}${hint}。点击提交后，问题和此处显示的选中输出会发给模型。`;
  }

  function syncMode() {
    output.parentElement.hidden = mode.value !== "analysis";
    question.required = mode.value === "command";
    output.required = mode.value === "analysis";
    question.placeholder = mode.value === "command" ? "例如，哪个磁盘快满了？" : "可选，补充你想了解的问题";
    submit.textContent = mode.value === "command" ? "获取建议" : "分析输出";
  }

  function close() {
    pending?.abort();
    pane.hidden = true;
    toggle.setAttribute("aria-expanded", "false");
    terminal.focus();
  }

  async function checkMode() {
    try {
      const response = await fetch(url, { signal: lifetime.signal });
      if (!response.ok) throw Error();
      const data = await response.json();
      const models = Array.isArray(data.models) && data.models.length ? data.models : [{
        id: "local", name: "本地排障规则引擎", model: "内置离线", provider: "local", status: "ok",
      }];
      const keepExisting = models.some(m => m.id === selectedModelId);
      selectedModelId = keepExisting ? selectedModelId : (data.default_id || models[0].id);
      selectedModel = models.find(m => m.id === selectedModelId) || models[0];
      if (modelSlot) {
        mountModelPicker(modelSlot, {
          models,
          selectedId: selectedModelId,
          dark: true,
          onChange(item) {
            selectedModelId = item.id;
            selectedModel = item;
            updateDisclosure();
          },
        });
      }
      updateDisclosure();
    } catch {
      if (!lifetime.signal.aborted) {
        selectedModelId = "local";
        selectedModel = null;
        disclosure.textContent = "暂时无法读取模型列表，本次使用本地排障建议。";
      }
    }
  }

  function open(selection) {
    if (selection !== undefined) {
      pending?.abort();
      result.replaceChildren();
      mode.value = "analysis";
      mode.dispatchEvent(new Event("change"));
      output.value = selection.slice(0, output.maxLength);
      status.textContent = selection.length > output.maxLength ? "已截取选中输出的前 6000 字符。" : "";
      syncMode();
    }
    if (pane.hidden) void checkMode();
    pane.hidden = false;
    toggle.setAttribute("aria-expanded", "true");
    (selection !== undefined ? output : question).focus();
  }

  function render(data) {
    const source = document.createElement("small");
    source.textContent = data.source === "ai"
      ? `模型分析 · ${data.model || selectedModel?.name || "大模型"}`
      : "本地排障建议";
    const answer = document.createElement("p");
    answer.textContent = data.answer;
    result.replaceChildren(source, answer);
    for (const suggestion of data.suggestions) {
      const item = document.createElement("div");
      item.className = "assistant-suggestion";
      const command = document.createElement("code");
      command.textContent = suggestion.command;
      const description = document.createElement("span");
      description.textContent = suggestion.description;
      const insert = document.createElement("button");
      insert.type = "button";
      insert.textContent = "填入终端";
      insert.addEventListener("click", () => {
        if (!/^[\x20-\x7e]+$/.test(suggestion.command)) {
          status.textContent = "命令包含无法填入的字符。";
          return;
        }
        if (!canPaste()) {
          status.textContent = "SSH 已断开。";
          return;
        }
        close();
        terminal.paste(suggestion.command);
      });
      item.append(command, insert, description);
      result.append(item);
    }
    status.textContent = data.notice || "";
    result.scrollIntoView({ block: "nearest" });
  }

  toggle.addEventListener("click", () => pane.hidden ? open() : close());
  pane.querySelector("[data-assistant-close]").addEventListener("click", close);
  analyze.addEventListener("mousedown", event => event.preventDefault());
  analyze.addEventListener("click", () => {
    const selection = terminal.getSelection();
    if (selection.trim()) open(selection);
  });
  terminal.onSelectionChange(() => { analyze.disabled = !terminal.hasSelection(); });
  terminal.attachCustomKeyEventHandler(event => {
    if (event.type !== "keydown" || !event.ctrlKey || event.shiftKey || event.altKey || event.metaKey ||
        event.key.toLowerCase() !== "k") return true;
    event.preventDefault();
    const selection = terminal.getSelection();
    open(selection.trim() ? selection : undefined);
    return false;
  });
  pane.addEventListener("keydown", event => {
    if (event.key === "Escape") {
      event.preventDefault();
      close();
    }
  });
  mode.addEventListener("change", () => {
    pending?.abort();
    result.replaceChildren();
    status.textContent = "";
    syncMode();
  });
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const request = new AbortController();
    pending = request;
    result.replaceChildren();
    submit.disabled = true;
    status.textContent = selectedModelId === "local" ? "正在生成建议…" : "正在调用模型分析，请稍候…";
    try {
      const response = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Ops-Action": "1" },
        signal: AbortSignal.any([request.signal, lifetime.signal, AbortSignal.timeout(130000)]),
        body: JSON.stringify({
          mode: mode.value,
          use_model: selectedModelId !== "local",
          model_id: selectedModelId,
          question: question.value,
          output: mode.value === "analysis" ? output.value : "",
        }),
      });
      const data = await response.json();
      if (!response.ok) throw Error(typeof data.detail === "string" ? data.detail : "请检查问题和选中输出。");
      if (!request.signal.aborted && !lifetime.signal.aborted) {
        render(data);
        void checkMode();
      }
    } catch (error) {
      if (!request.signal.aborted && !lifetime.signal.aborted) status.textContent = error.message;
    } finally {
      if (pending === request) {
        pending = null;
        submit.disabled = false;
        if (request.signal.aborted && status.textContent === "正在生成建议…") status.textContent = "";
      }
    }
  });
  dialog.addEventListener("close", () => lifetime.abort(), { once: true });
  syncMode();
}
