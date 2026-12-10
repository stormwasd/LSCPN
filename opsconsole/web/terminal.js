import { Terminal } from "./vendor/xterm.mjs";
import { FitAddon } from "./vendor/addon-fit.mjs";
import { mountAssistant } from "./terminal-assistant.js";

const INPUT_CHUNK = 16384;
const MAX_PENDING_INPUT = 262144;

export function mountTerminal(dialog, assetId) {
  const surface = dialog.querySelector(".terminal-surface");
  const status = dialog.querySelector(".terminal-state");
  const terminal = new Terminal({
    cursorBlink: true,
    cursorStyle: "block",
    fontFamily: '"IBM Plex Mono", Consolas, monospace',
    fontSize: 14,
    lineHeight: 1.2,
    scrollback: 1500,
    screenReaderMode: true,
    overviewRuler: {width: 10},
    theme: {
      background: "#0e111a", foreground: "#dce3f2", cursor: "#c5b4ff",
      selectionBackground: "#563a80",
      scrollbarSliderBackground: "#77839c55",
      scrollbarSliderHoverBackground: "#77839c88",
      scrollbarSliderActiveBackground: "#77839caa",
    },
    linkHandler: { activate() {} },
  });
  const fit = new FitAddon();
  const encoder = new TextEncoder();
  terminal.loadAddon(fit);
  terminal.open(surface);
  fit.fit();

  const url = new URL("/api/servers/" + encodeURIComponent(assetId) + "/terminal", location.href);
  url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
  const socket = new WebSocket(url);
  socket.binaryType = "arraybuffer";
  let ready = false;
  let finalMessage = false;
  let sentSize;
  mountAssistant(dialog, assetId, terminal, () => ready && socket.readyState === WebSocket.OPEN);

  function showState(message, kind) {
    status.textContent = message;
    status.dataset.kind = kind;
  }

  function resize() {
    fit.fit();
    if (ready && socket.readyState === WebSocket.OPEN) {
      const cols = Math.min(500, Math.max(2, terminal.cols));
      const rows = Math.min(250, Math.max(2, terminal.rows));
      const size = `${cols}x${rows}`;
      if (size === sentSize) return;
      socket.send(JSON.stringify({type:"resize",cols,rows}));
      sentSize = size;
    }
  }

  socket.onmessage = event => {
    if (typeof event.data !== "string") {
      terminal.write(new Uint8Array(event.data));
      return;
    }
    const message = JSON.parse(event.data);
    ready = message.type === "ready";
    if (ready) {
      showState(message.message, "ready");
      resize();
      terminal.focus();
    } else {
      finalMessage = true;
      showState(message.message, message.type === "error" ? "error" : "closed");
    }
  };
  socket.onclose = () => {
    if (!finalMessage) showState(ready ? "SSH 已断开" : "连接未建立，请检查登录状态", ready ? "closed" : "error");
    ready = false;
  };
  terminal.onData(text => {
    if (!ready || socket.readyState !== WebSocket.OPEN) return;
    const bytes = encoder.encode(text);
    if (socket.bufferedAmount + bytes.length > MAX_PENDING_INPUT) {
      showState("输入过长或连接繁忙，本次输入已忽略", "error");
      return;
    }
    for (let index=0; index<bytes.length; index+=INPUT_CHUNK) {
      socket.send(bytes.subarray(index,index+INPUT_CHUNK));
    }
    showState("SSH 已连接", "ready");
  });

  const observer = new ResizeObserver(resize);
  observer.observe(surface);
  function keepOpen(event) {
    if (ready) event.preventDefault();
  }
  dialog.addEventListener("cancel",keepOpen);
  dialog.addEventListener("close",()=>{
    dialog.removeEventListener("cancel",keepOpen);
    observer.disconnect();
    socket.onmessage=socket.onclose=null;
    socket.close();
    terminal.dispose();
  },{once:true});
}
