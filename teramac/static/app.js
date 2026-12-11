/* TeraMac front end: xterm.js terminal + Tera Term style menus and dialogs. */
(() => {
"use strict";

const IS_MAC = /Mac/.test(navigator.platform) || /Mac OS X/.test(navigator.userAgent);
const $ = (s, el = document) => el.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const THEMES = {
  dark:      { background: "#1e1e1e", foreground: "#d4d4d4", cursor: "#d4d4d4", selectionBackground: "#264f78" },
  light:     { background: "#ffffff", foreground: "#1d1d1f", cursor: "#1d1d1f", selectionBackground: "#b4d5fe",
               black: "#000000", red: "#c91b00", green: "#00a600", yellow: "#a68b00", blue: "#0225c7", magenta: "#c930c7", cyan: "#00a6b2", white: "#bfbfbf",
               brightBlack: "#686868", brightRed: "#ff6e67", brightGreen: "#3cb043", brightYellow: "#c7a200", brightBlue: "#6871ff", brightMagenta: "#ff77ff", brightCyan: "#2fb5c4", brightWhite: "#999999" },
  classic:   { background: "#ffffff", foreground: "#000000", cursor: "#000000", selectionBackground: "#000080", selectionForeground: "#ffffff",
               black: "#000000", red: "#ff0000", green: "#008000", yellow: "#808000", blue: "#0000ff", magenta: "#ff00ff", cyan: "#008080", white: "#c0c0c0",
               brightBlack: "#808080", brightRed: "#ff0000", brightGreen: "#00ff00", brightYellow: "#c0c000", brightBlue: "#0000ff", brightMagenta: "#ff00ff", brightCyan: "#00c0c0", brightWhite: "#808080" },
  solarized: { background: "#002b36", foreground: "#93a1a1", cursor: "#93a1a1", selectionBackground: "#073642",
               black: "#073642", red: "#dc322f", green: "#859900", yellow: "#b58900", blue: "#268bd2", magenta: "#d33682", cyan: "#2aa198", white: "#eee8d5",
               brightBlack: "#586e75", brightRed: "#cb4b16", brightGreen: "#93a1a1", brightYellow: "#657b83", brightBlue: "#839496", brightMagenta: "#6c71c4", brightCyan: "#93a1a1", brightWhite: "#fdf6e3" },
  green:     { background: "#0a0f0a", foreground: "#33ff66", cursor: "#33ff66", selectionBackground: "#1f5f2f" },
};
const THEME_NAMES = { dark: "Dark", light: "Light", classic: "Tera Term classic (white)", solarized: "Solarized dark", green: "Green phosphor" };
const DEFAULT_FONT_SIZE = 14;

let settings = null;
let native = false;
let status = { connected: false };
let remoteTitle = "";

// ---------------------------------------------------------------- terminal
const term = new Terminal({
  fontFamily: "Menlo, Monaco, monospace", fontSize: DEFAULT_FONT_SIZE, scrollback: 10000,
  cursorBlink: true, allowProposedApi: true, macOptionIsMeta: true, macOptionClickForcesSelection: true,
  theme: THEMES.dark, rightClickSelectsWord: false, drawBoldTextInBrightColors: true,
});
const fit = new FitAddon.FitAddon();
const search = new SearchAddon.SearchAddon();
term.loadAddon(fit);
term.loadAddon(search);
term.loadAddon(new WebLinksAddon.WebLinksAddon((ev, uri) => {
  if (ev.metaKey || ev.ctrlKey) send({ t: "open_url", url: uri });
}));
term.open($("#terminal"));
safeFit();

function safeFit() { try { fit.fit(); } catch (e) { /* not visible yet */ } updateSize(); }
function updateSize() { $("#st-size").textContent = `${term.cols}×${term.rows}`; }

// ---------------------------------------------------------------- socket
let ws = null;
let queue = [];
function send(obj) {
  if (ws && ws.readyState === 1) ws.send(JSON.stringify(obj)); else queue.push(obj);
}
function connectSocket() {
  ws = new WebSocket(`ws://${location.host}/ws?token=${encodeURIComponent(window.TERAMAC_TOKEN)}`);
  ws.onopen = () => {
    send({ t: "hello", cols: term.cols, rows: term.rows });
    const q = queue; queue = []; q.forEach(send);
  };
  ws.onmessage = (ev) => onMessage(JSON.parse(ev.data));
  ws.onclose = () => {
    term.write("\r\n\x1b[31m[TeraMac lost contact with its engine. Close this window and open TeraMac again.]\x1b[0m\r\n");
    setConnStatus({ connected: false, desc: "" });
  };
}

function onMessage(m) {
  switch (m.t) {
    case "data": term.write(m.d); break;
    case "hello":
      native = !!m.native;
      applySettings(m.settings);
      break;
    case "settings": applySettings(m.settings); break;
    case "status": setConnStatus(m); break;
    case "show_connect": connectDialog(); break;
    case "dialog": serverDialog(m); break;
    case "ports": portsWaiters.splice(0).forEach(fn => fn(m.ports)); break;
    case "clipboard": if (m.purpose === "paste") doPaste(m.text); break;
    case "log_default_path": logPathWaiters.splice(0).forEach(fn => fn(m.path)); break;
    case "statusbox": showStatusBox(m.title, m.text); break;
    case "beep": bell(); break;
    case "connect_failed": break;
  }
}

// ---------------------------------------------------------------- settings
function applySettings(s) {
  settings = s;
  const t = s.terminal;
  const theme = THEMES[s.theme] ? s.theme : "dark";
  document.body.className = `theme-${theme}`;
  term.options.theme = THEMES[theme];
  term.options.fontFamily = s.font.family || "Menlo, monospace";
  term.options.fontSize = s.font.size || DEFAULT_FONT_SIZE;
  term.options.scrollback = t.scrollback || 10000;
  term.options.macOptionIsMeta = !!t.option_is_meta;
  term.options.cursorStyle = s.font.cursor || "block";
  term.options.cursorBlink = s.font.blink !== false;
  const enc = { "utf-8": "UTF-8", "shift_jis": "Shift_JIS", "euc-jp": "EUC-JP" }[t.encoding] || t.encoding.toUpperCase();
  $("#st-enc").textContent = `${enc} · TX ${t.tx_newline} · RX ${t.rx_newline}${t.local_echo ? " · echo" : ""}`;
  buildRecentMacros();
  requestAnimationFrame(safeFit);
}
function saveSettings(patch, extra = {}) { send({ t: "save_settings", settings: patch, ...extra }); }

// ---------------------------------------------------------------- status / title
function setConnStatus(m) {
  status = m;
  const el = $("#st-conn");
  el.classList.toggle("on", !!m.connected);
  el.classList.toggle("busy", !!m.connecting);
  $("span", el).textContent = m.connecting ? "Connecting…" : (m.connected ? m.desc : "Not connected");
  const lg = $("#st-log");
  lg.hidden = !m.log;
  lg.classList.toggle("paused", !!m.log_paused);
  lg.textContent = m.log ? `${m.log_paused ? "❚❚ Log paused" : "● Logging"}: ${m.log.split("/").pop()}` : "";
  const mc = $("#st-macro");
  mc.hidden = !m.macro;
  mc.textContent = m.macro ? `▶ Macro: ${m.macro}` : "";
  updateTitle();
  updateMenuState();
}
function updateTitle() {
  const base = status.connected ? (status.title || status.desc) : "TeraMac";
  const title = remoteTitle && status.connected ? `${remoteTitle} — ${base}` : (status.connected ? `${base} — TeraMac` : "TeraMac");
  document.title = title;
  if (window.pywebview && window.pywebview.api && window.pywebview.api.set_title) window.pywebview.api.set_title(title);
}
term.onTitleChange(t => { remoteTitle = t; updateTitle(); });

function updateMenuState() {
  document.querySelectorAll("[data-needs]").forEach(b => {
    const need = b.dataset.needs;
    b.disabled = (need === "conn" && !status.connected) || (need === "log" && !status.log) || (need === "macro" && !status.macro);
  });
}

$("#st-log").onclick = () => send({ t: "log_stop" });
$("#st-macro").onclick = () => send({ t: "macro_stop" });

// ---------------------------------------------------------------- input wiring
term.onData(d => send({ t: "data", d }));
term.onBinary(d => send({ t: "data", d }));
let resizeTimer = null;
term.onResize(({ cols, rows }) => {
  updateSize();
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => send({ t: "resize", cols, rows }), 80);
});
new ResizeObserver(() => safeFit()).observe($("#term-wrap"));
term.onBell(() => bell());
term.onSelectionChange(() => {
  if (settings && settings.terminal.copy_on_select && term.hasSelection()) {
    const sel = term.getSelection();
    if (sel) copyText(sel);
  }
});

function bell() {
  const mode = settings ? settings.terminal.bell : "visual";
  if (mode === "none") return;
  if (mode === "sound") { try { const a = new AudioContext(); const o = a.createOscillator(); o.frequency.value = 880; o.connect(a.destination); o.start(); o.stop(a.currentTime + 0.08); } catch (e) {} return; }
  const w = $("#term-wrap"); w.classList.add("flash"); setTimeout(() => w.classList.remove("flash"), 90);
}

function copyText(text) {
  send({ t: "clipboard_set", text });
  if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(text).catch(() => {});
}
function requestPaste() { send({ t: "clipboard_get", purpose: "paste" }); }

async function doPaste(text) {
  if (!text) return;
  if (settings && settings.terminal.paste_confirm && /[\r\n]/.test(text.replace(/[\r\n]+$/, ""))) {
    const lines = text.split(/\r\n|\r|\n/).length;
    const ok = await dialog({
      title: "Paste confirmation",
      html: `<p class="msg">The clipboard has ${lines} lines. Send them all to the host?</p><pre class="msg">${esc(text.slice(0, 2000))}${text.length > 2000 ? "\n…" : ""}</pre>`,
      buttons: [{ label: "Cancel", value: false }, { label: "Paste", value: true, primary: true }],
    });
    if (!ok) { term.focus(); return; }
  }
  term.paste(text);
  term.focus();
}

// Paste through the system paste event (Edit menu) goes through the same confirmation.
$("#terminal").addEventListener("paste", (e) => {
  e.preventDefault(); e.stopPropagation();
  doPaste(e.clipboardData ? e.clipboardData.getData("text/plain") : "");
}, true);

$("#terminal").addEventListener("contextmenu", (e) => {
  if (settings && settings.terminal.right_click_paste) { e.preventDefault(); requestPaste(); }
});
$("#terminal").addEventListener("auxclick", (e) => { if (e.button === 1) { e.preventDefault(); requestPaste(); } });

// Keep ⌘-shortcuts away from the terminal (Ctrl+⇧ on other systems).
term.attachCustomKeyEventHandler(e => {
  if (e.type !== "keydown") return true;
  if (IS_MAC ? e.metaKey : (e.ctrlKey && e.shiftKey)) return false;
  return true;
});

const SHORTCUTS = {
  "o": "connect", "n": "new_window", "shift+d": "duplicate", "l": "log", "r": "reconnect",
  "shift+w": "disconnect", "w": "close_window", "c": "copy", "v": "paste", "a": "select_all",
  "f": "find", "k": "clear_buffer", ",": "setup_terminal", "=": "font_bigger", "+": "font_bigger",
  "shift+=": "font_bigger", "-": "font_smaller", "0": "font_reset", "b": "break", "shift+m": "macro",
  ".": "macro_stop",
};
document.addEventListener("keydown", (e) => {
  const mod = IS_MAC ? e.metaKey : (e.ctrlKey && e.shiftKey);
  if (!mod) { if (e.key === "Escape") closeMenus(); return; }
  if (document.querySelector(".modal-back") && !["c", "v", "a", "x", "z"].includes(e.key.toLowerCase())) { e.preventDefault(); return; }
  if (document.querySelector(".modal-back")) return; // normal editing in dialog fields
  if (document.activeElement && document.activeElement.id === "find-input" && ["c", "v", "a", "x"].includes(e.key.toLowerCase())) return;
  let key = e.key.toLowerCase();
  if (IS_MAC && e.shiftKey && key !== "+") key = "shift+" + (key === "_" ? "-" : key);
  if (!IS_MAC) key = key.replace(/^shift\+/, "");
  const cmd = SHORTCUTS[key];
  if (cmd) { e.preventDefault(); e.stopPropagation(); run(cmd); }
}, true);

// ---------------------------------------------------------------- menus
document.querySelectorAll(".menu-title").forEach(btn => {
  btn.addEventListener("mousedown", (e) => {
    e.preventDefault();
    const menu = btn.parentElement;
    const open = menu.classList.contains("open");
    closeMenus();
    if (!open) { updateMenuState(); menu.classList.add("open"); }
  });
  btn.addEventListener("mouseenter", () => {
    if (document.querySelector(".menu.open") && !btn.parentElement.classList.contains("open")) {
      closeMenus(); updateMenuState(); btn.parentElement.classList.add("open");
    }
  });
});
document.addEventListener("mousedown", (e) => { if (!e.target.closest(".menu")) closeMenus(); });
$("#menubar").addEventListener("click", (e) => {
  const b = e.target.closest("[data-cmd]");
  if (!b || b.disabled) return;
  closeMenus();
  run(b.dataset.cmd, b.dataset.arg);
});
function closeMenus() { document.querySelectorAll(".menu.open").forEach(m => m.classList.remove("open")); }

function buildRecentMacros() {
  const box = $("#recent-macros");
  const list = (settings && settings.recent_macros) || [];
  box.innerHTML = list.length ? `<hr><div class="sub-label">Recent macros</div>` +
    list.map(p => `<button data-cmd="macro_recent" data-arg="${esc(p)}" title="${esc(p)}">${esc(p.split("/").pop())}</button>`).join("") : "";
}

// ---------------------------------------------------------------- commands
async function run(cmd, arg) {
  const api = window.pywebview && window.pywebview.api;
  switch (cmd) {
    case "connect": return connectDialog();
    case "new_window": if (api) api.new_window(); else window.open(location.href, "_blank"); return;
    case "duplicate": return duplicateSession();
    case "log": return status.log ? send({ t: "log_stop" }) : logDialog();
    case "log_pause": return send({ t: "log_pause" });
    case "log_stop": return send({ t: "log_stop" });
    case "send_file": return sendFileDialog();
    case "reconnect": return send({ t: "reconnect" });
    case "disconnect": return send({ t: "disconnect" });
    case "close_window":
      if (status.connected && !(await confirmBox("Close window", "Disconnect and close this window?"))) return;
      if (api) api.close_window(); else window.close();
      return;
    case "copy": if (term.hasSelection()) copyText(term.getSelection()); return;
    case "paste": return requestPaste();
    case "select_all": return term.selectAll();
    case "find": return openFind();
    case "clear_screen": term.write("\x1b[H\x1b[2J"); return;
    case "clear_buffer": term.clear(); return;
    case "reset": term.reset(); return;
    case "break": return send({ t: "break" });
    case "macro": return macroDialog();
    case "macro_recent": return send({ t: "macro_run", path: arg });
    case "macro_stop": return send({ t: "macro_stop" });
    case "setup_terminal": return terminalSetup();
    case "setup_window": return windowSetup();
    case "setup_serial": return serialSetup();
    case "font_bigger": return saveSettings({ font: { size: Math.min(40, (settings.font.size || 14) + 1) } });
    case "font_smaller": return saveSettings({ font: { size: Math.max(8, (settings.font.size || 14) - 1) } });
    case "font_reset": return saveSettings({ font: { size: DEFAULT_FONT_SIZE } });
    case "shortcuts": return shortcutsHelp();
    case "macro_help": return macroHelp();
    case "about": return about();
  }
}

// ---------------------------------------------------------------- find
function openFind() { const bar = $("#find-bar"); bar.hidden = false; const i = $("#find-input"); i.focus(); i.select(); }
function closeFind() { $("#find-bar").hidden = true; search.clearDecorations && search.clearDecorations(); term.clearSelection(); term.focus(); }
const findOpts = () => ({ caseSensitive: false, incremental: false });
$("#find-input").addEventListener("keydown", (e) => {
  if (e.key === "Enter") { e.preventDefault(); e.shiftKey ? search.findPrevious(e.target.value, findOpts()) : search.findNext(e.target.value, findOpts()); }
  else if (e.key === "Escape") { e.preventDefault(); closeFind(); }
});
$("#find-input").addEventListener("input", (e) => { if (e.target.value) search.findNext(e.target.value, { ...findOpts(), incremental: true }); });
$("#find-next").onclick = () => search.findNext($("#find-input").value, findOpts());
$("#find-prev").onclick = () => search.findPrevious($("#find-input").value, findOpts());
$("#find-close").onclick = closeFind;

// ---------------------------------------------------------------- generic dialog
function dialog({ title, html, buttons, wide, onOpen, collect }) {
  return new Promise((resolve) => {
    closeMenus();
    const back = document.createElement("div");
    back.className = "modal-back";
    back.innerHTML = `<div class="modal${wide ? " wide" : ""}" role="dialog" aria-modal="true">
      ${title ? `<h2>${esc(title)}</h2>` : ""}<div class="modal-body">${html || ""}</div>
      <div class="buttons">${(buttons || [{ label: "OK", value: true, primary: true }]).map((b, i) =>
        `<button class="btn${b.primary ? " primary" : ""}${b.left ? " left" : ""}" data-i="${i}">${esc(b.label)}</button>`).join("")}</div></div>`;
    $("#modal-root").appendChild(back);
    const modal = $(".modal", back);
    const btns = buttons || [{ label: "OK", value: true, primary: true }];
    let done = false;
    const finish = (b) => {
      if (done) return;
      let val = b ? b.value : null;
      if (b && b.collect !== false && collect && val !== null && val !== false && val !== undefined) {
        const r = collect(modal, val);
        if (r === undefined) return;  // validation failed: keep open
        val = r;
      }
      done = true;
      back.remove();
      resolve(val);
      if (!document.querySelector(".modal-back")) term.focus();
    };
    modal.querySelectorAll(".buttons .btn").forEach(el => el.onclick = () => {
      const b = btns[+el.dataset.i];
      if (b.action) { b.action(modal); return; }
      finish(b);
    });
    modal.addEventListener("keydown", (e) => {
      if (e.key === "Escape") { e.preventDefault(); finish(btns.find(b => b.value === null || b.value === false) || null); }
      else if (e.key === "Enter" && e.target.tagName !== "TEXTAREA" && e.target.tagName !== "BUTTON") {
        e.preventDefault(); finish(btns.find(b => b.primary) || btns[btns.length - 1]);
      }
    });
    modal._finish = finish;
    if (onOpen) onOpen(modal, finish);
    const first = modal.querySelector("[autofocus]") || modal.querySelector("input:not([type=checkbox]):not([type=radio]), select") || modal.querySelector(".btn.primary");
    setTimeout(() => first && first.focus(), 0);
  });
}
const confirmBox = (title, text) => dialog({ title, html: `<p class="msg">${esc(text)}</p>`, buttons: [{ label: "Cancel", value: false }, { label: "OK", value: true, primary: true }] });
const messageBox = (title, text) => dialog({ title, html: `<p class="msg">${esc(text)}</p>` });

// Dialogs requested by the engine (macros, SSH prompts, host keys)
async function serverDialog(m) {
  let value = null;
  if (m.kind === "message") {
    await messageBox(m.title, m.text);
    value = 1;
  } else if (m.kind === "yesno") {
    value = await dialog({ title: m.title, html: `<p class="msg">${esc(m.text)}</p>`, buttons: [{ label: "No", value: false }, { label: "Yes", value: true, primary: true }] });
  } else if (m.kind === "input" || m.kind === "password") {
    value = await dialog({
      title: m.title,
      html: `<p class="msg">${esc(m.text)}</p><input type="${m.kind === "password" ? "password" : "text"}" id="dlg-in" value="${esc(m.default || "")}" autofocus autocomplete="off" spellcheck="false">`,
      buttons: [{ label: "Cancel", value: null }, { label: "OK", value: true, primary: true }],
      collect: (md) => $("#dlg-in", md).value,
    });
  } else if (m.kind === "list") {
    const items = m.default || [];
    value = await dialog({
      title: m.title,
      html: `<p class="msg">${esc(m.text)}</p><div class="list-pick">${items.map((x, i) => `<div data-i="${i}"${i === 0 ? ' class="sel"' : ""}>${esc(x)}</div>`).join("")}</div>`,
      buttons: [{ label: "Cancel", value: null }, { label: "OK", value: true, primary: true }],
      onOpen: (md, finish) => md.querySelectorAll(".list-pick div").forEach(d => {
        d.onclick = () => { md.querySelectorAll(".list-pick div").forEach(x => x.classList.remove("sel")); d.classList.add("sel"); };
        d.ondblclick = () => finish({ value: true });
      }),
      collect: (md) => { const s = $(".list-pick .sel", md); return s ? +s.dataset.i : null; },
    });
  }
  if (m.id) send({ t: "dialog_reply", id: m.id, value });
}

let sboxTimer = null;
function showStatusBox(title, text) {
  const b = $("#statusbox");
  if (!title && !text) { b.hidden = true; return; }
  $("b", b).textContent = title; $("span", b).textContent = text; b.hidden = false;
}

// ---------------------------------------------------------------- serial ports
const portsWaiters = [];
const logPathWaiters = [];
const getPorts = () => new Promise(res => { portsWaiters.push(res); send({ t: "ports" }); });
const getLogPath = () => new Promise(res => { logPathWaiters.push(res); send({ t: "log_default_path" }); });

const BAUDS = [110, 300, 600, 1200, 2400, 4800, 9600, 14400, 19200, 38400, 57600, 115200, 230400, 460800, 921600, 1000000, 2000000];
const sel = (id, opts, cur) => `<select id="${id}">${opts.map(o => { const [v, l] = Array.isArray(o) ? o : [o, o]; return `<option value="${esc(v)}"${String(v) === String(cur) ? " selected" : ""}>${esc(l)}</option>`; }).join("")}</select>`;
function serialFields(s) {
  const bauds = BAUDS.includes(+s.baud) ? BAUDS : [...BAUDS, +s.baud].sort((a, b) => a - b);
  return `
    <label>Speed (baud)</label><div class="row">${sel("s-baud", bauds, s.baud)}<input type="number" id="s-baud-custom" placeholder="other" min="50"></div>
    <label>Data</label>${sel("s-bits", [[8, "8 bit"], [7, "7 bit"], [6, "6 bit"], [5, "5 bit"]], s.bytesize)}
    <label>Parity</label>${sel("s-parity", [["N", "none"], ["E", "even"], ["O", "odd"], ["M", "mark"], ["S", "space"]], s.parity)}
    <label>Stop bits</label>${sel("s-stop", [[1, "1 bit"], [1.5, "1.5 bit"], [2, "2 bit"]], s.stopbits)}
    <label>Flow control</label>${sel("s-flow", [["none", "none"], ["xonxoff", "Xon/Xoff"], ["rtscts", "RTS/CTS"], ["dsrdtr", "DSR/DTR"]], s.flow)}
    <label>Transmit delay</label><div class="row"><input type="number" id="s-cdelay" min="0" value="${+s.char_delay_ms || 0}"> ms/char <input type="number" id="s-ldelay" min="0" value="${+s.line_delay_ms || 0}"> ms/line</div>`;
}
function readSerial(md) {
  const custom = +$("#s-baud-custom", md).value;
  return {
    baud: custom > 0 ? custom : +$("#s-baud", md).value, bytesize: +$("#s-bits", md).value,
    parity: $("#s-parity", md).value, stopbits: +$("#s-stop", md).value, flow: $("#s-flow", md).value,
    char_delay_ms: +$("#s-cdelay", md).value || 0, line_delay_ms: +$("#s-ldelay", md).value || 0,
  };
}
function portOptions(ports, cur) {
  if (!ports.length) return `<option value="">(no serial ports found)</option>`;
  return ports.map(p => `<option value="${esc(p.device)}"${p.device === cur ? " selected" : ""}>${esc(p.device.replace("/dev/", ""))}${p.description ? " — " + esc(p.description) : ""}</option>`).join("");
}

// ---------------------------------------------------------------- New connection
function histLabel(h) {
  if (h.kind === "serial") return `${h.port.replace("/dev/", "")} · ${h.baud} baud`;
  const svc = { ssh: "SSH", telnet: "Telnet", tcp: "TCP" }[h.kind] || h.kind;
  return `${h.kind === "ssh" && h.user ? h.user + "@" : ""}${h.host}${(h.kind === "ssh" && h.port == 22) || (h.kind === "telnet" && h.port == 23) ? "" : ":" + h.port} · ${svc}`;
}
function histKey(h) {
  if (h.kind === "serial") return `serial:${h.port}`;
  return `${h.kind}:${h.kind === "ssh" && h.user ? h.user + "@" : ""}${h.host}:${h.port}`;
}

async function connectDialog(preset) {
  if (!settings) return;
  const last = settings.last || {};
  const sshDef = settings.ssh || {};
  let mode = preset ? (preset.kind === "serial" ? "serial" : "tcp") : (last.mode || "tcp");
  const ports = await getPorts();
  const s = { ...settings.serial, ...(preset && preset.kind === "serial" ? preset : {}) };
  const tcp = preset && preset.kind !== "serial" ? preset : { kind: last.service || "ssh", host: last.host || "", port: last.port || 22, user: sshDef.user || "", auth: sshDef.auth || "auto", keyfile: sshDef.keyfile || "" };
  const hist = settings.history || [];
  const html = `
    <div class="seg" id="c-mode"><button data-m="tcp">TCP/IP</button><button data-m="serial">Serial</button></div>
    <div id="c-tcp" class="form">
      <label>Host</label><input type="text" id="c-host" value="${esc(tcp.host)}" placeholder="hostname or IP address" spellcheck="false" autocomplete="off" autocapitalize="off">
      <label>Service</label><div class="row">${sel("c-svc", [["ssh", "SSH"], ["telnet", "Telnet"], ["tcp", "Other (raw TCP)"]], tcp.kind)}<span>TCP port</span><input type="number" id="c-port" min="1" max="65535" value="${+tcp.port || 22}"></div>
      <label class="ssh-only">Username</label><input class="ssh-only" type="text" id="c-user" value="${esc(tcp.user || sshDef.user || "")}" spellcheck="false" autocomplete="off" autocapitalize="off">
      <label class="ssh-only">Authentication</label><div class="ssh-only">${sel("c-auth", [["auto", "Automatic (keys, then password)"], ["password", "Password only"], ["publickey", "Key file / agent"]], tcp.auth || "auto")}</div>
      <label class="ssh-only">Password</label><input class="ssh-only" type="password" id="c-pass" placeholder="leave empty to be asked when needed" autocomplete="off">
      <label class="ssh-only">Private key</label><div class="row ssh-only"><input type="text" id="c-key" value="${esc(tcp.keyfile || "")}" placeholder="optional, e.g. ~/.ssh/id_ed25519" spellcheck="false"><button class="btn" id="c-key-browse" type="button">Choose…</button></div>
    </div>
    <div id="c-serial" class="form">
      <label>Port</label><div class="row"><select id="c-sport">${portOptions(ports, s.port)}</select><button class="btn" id="c-refresh" type="button">Refresh</button></div>
      ${serialFields(s)}
    </div>
    <fieldset style="margin-top:14px"><legend>Recent</legend><div class="history" id="c-hist">${hist.length ? hist.map((h, i) =>
      `<div data-i="${i}" title="Double-click to connect"><span>${esc(histLabel(h))}</span><button data-del="${i}" title="Remove">✕</button></div>`).join("") : `<div class="empty">Connections you make will appear here.</div>`}</div></fieldset>`;

  const res = await dialog({
    title: "New connection", html, wide: true,
    buttons: [{ label: "Cancel", value: null }, { label: "Connect", value: "go", primary: true }],
    onOpen: (md, finish) => {
      const setMode = (m) => {
        mode = m;
        md.querySelectorAll("#c-mode button").forEach(b => b.classList.toggle("on", b.dataset.m === m));
        $("#c-tcp", md).hidden = m !== "tcp"; $("#c-tcp", md).style.display = m === "tcp" ? "" : "none";
        $("#c-serial", md).style.display = m === "serial" ? "" : "none";
        setTimeout(() => (m === "tcp" ? $("#c-host", md) : $("#c-sport", md)).focus(), 0);
      };
      const svcChange = (setPort) => {
        const svc = $("#c-svc", md).value;
        md.querySelectorAll(".ssh-only").forEach(el => el.style.display = svc === "ssh" ? "" : "none");
        if (setPort) $("#c-port", md).value = svc === "ssh" ? 22 : (svc === "telnet" ? 23 : $("#c-port", md).value);
      };
      md.querySelectorAll("#c-mode button").forEach(b => b.onclick = () => setMode(b.dataset.m));
      $("#c-svc", md).onchange = () => svcChange(true);
      $("#c-refresh", md).onclick = async () => { $("#c-sport", md).innerHTML = portOptions(await getPorts(), $("#c-sport", md).value); };
      $("#c-key-browse", md).onclick = async () => {
        const api = window.pywebview && window.pywebview.api;
        if (api) { const p = await api.pick_file("key", "~/.ssh"); if (p) $("#c-key", md).value = p; }
        else messageBox("Choose key", "Type the path of your key file, for example ~/.ssh/id_ed25519.");
      };
      $("#c-hist", md).addEventListener("click", (e) => {
        const del = e.target.closest("[data-del]");
        if (del) {
          e.stopPropagation();
          send({ t: "forget_history", label: histKey(hist[+del.dataset.del]) });
          del.parentElement.remove();
          return;
        }
        const row = e.target.closest("[data-i]");
        if (!row) return;
        const h = hist[+row.dataset.i];
        if (h.kind === "serial") {
          setMode("serial");
          if (![...$("#c-sport", md).options].some(o => o.value === h.port)) $("#c-sport", md).insertAdjacentHTML("beforeend", `<option value="${esc(h.port)}">${esc(h.port.replace("/dev/", ""))} (not present)</option>`);
          $("#c-sport", md).value = h.port; $("#s-baud", md).value = h.baud; $("#s-bits", md).value = h.bytesize;
          $("#s-parity", md).value = h.parity; $("#s-stop", md).value = h.stopbits; $("#s-flow", md).value = h.flow;
        } else {
          setMode("tcp");
          $("#c-host", md).value = h.host; $("#c-svc", md).value = h.kind; svcChange(false);
          $("#c-port", md).value = h.port; $("#c-user", md).value = h.user || ""; $("#c-auth", md).value = h.auth || "auto"; $("#c-key", md).value = h.keyfile || "";
        }
      });
      $("#c-hist", md).addEventListener("dblclick", (e) => { if (e.target.closest("[data-i]")) finish({ value: "go" }); });
      setMode(mode); svcChange(false);
    },
    collect: (md) => {
      if (mode === "serial") {
        const port = $("#c-sport", md).value;
        if (!port) { messageBox("Serial", "Choose a serial port. If yours is missing, plug it in and click Refresh."); return; }
        return { kind: "serial", port, ...readSerial(md) };
      }
      let host = $("#c-host", md).value.trim();
      if (!host) { $("#c-host", md).focus(); return; }
      const kind = $("#c-svc", md).value;
      let user = $("#c-user", md).value.trim();
      const m = host.match(/^([^@]+)@(.+)$/); if (m) { user = m[1]; host = m[2]; }
      const c = { kind, host, port: +$("#c-port", md).value || (kind === "ssh" ? 22 : 23) };
      if (kind === "ssh") Object.assign(c, { user, auth: $("#c-auth", md).value, keyfile: $("#c-key", md).value.trim(), password: $("#c-pass", md).value });
      return c;
    },
  });
  if (!res) return;
  if (res.kind === "serial") saveSettings({ serial: { ...res, kind: undefined }, last: { mode: "serial" } });
  else saveSettings({ last: { mode: "tcp", service: res.kind, host: res.host, port: res.port }, ...(res.kind === "ssh" ? { ssh: { user: res.user, auth: res.auth, keyfile: res.keyfile } } : {}) });
  send({ t: "connect", conn: res });
}

function duplicateSession() {
  const api = window.pywebview && window.pywebview.api;
  if (api) api.new_window(); else window.open(location.href, "_blank");
}

// ---------------------------------------------------------------- Log
async function logDialog() {
  const o = settings.log;
  const path = await getLogPath();
  const res = await dialog({
    title: "Log", wide: true,
    html: `<div class="form">
      <label>File</label><div class="row"><input type="text" id="l-path" value="${esc(path)}" spellcheck="false"><button class="btn" id="l-browse" type="button">Choose…</button></div>
      <label></label><div class="checks">
        <label><input type="checkbox" id="l-plain" ${o.plain ? "checked" : ""}> Plain text (remove colors and escape codes)</label>
        <label><input type="checkbox" id="l-ts" ${o.timestamp ? "checked" : ""}> Timestamp each line</label>
        <label><input type="checkbox" id="l-append" ${o.append ? "checked" : ""}> Append if the file exists</label>
        <label><input type="checkbox" id="l-bin" ${o.binary ? "checked" : ""}> Binary (raw bytes exactly as received)</label>
      </div></div>`,
    buttons: [{ label: "Cancel", value: null }, { label: "Start logging", value: true, primary: true }],
    onOpen: (md) => {
      $("#l-browse", md).onclick = async () => {
        const api = window.pywebview && window.pywebview.api;
        if (api) { const p = await api.save_file($("#l-path", md).value); if (p) $("#l-path", md).value = p; }
      };
    },
    collect: (md) => ({ path: $("#l-path", md).value.trim(), plain: $("#l-plain", md).checked, timestamp: $("#l-ts", md).checked, append: $("#l-append", md).checked, binary: $("#l-bin", md).checked }),
  });
  if (!res) return;
  const dir = res.path.includes("/") ? res.path.slice(0, res.path.lastIndexOf("/")) : o.dir;
  saveSettings({ log: { plain: res.plain, timestamp: res.timestamp, append: res.append, binary: res.binary, dir } });
  send({ t: "log_start", ...res });
}

// ---------------------------------------------------------------- Macro / send file
function pickLocalFile(accept) {
  return new Promise((resolve) => {
    const inp = $("#file-input");
    inp.accept = accept || "";
    inp.value = "";
    inp.onchange = () => {
      const f = inp.files[0];
      if (!f) return resolve(null);
      const r = new FileReader();
      r.onload = () => resolve({ name: f.name, text: r.result });
      r.readAsText(f);
    };
    inp.click();
  });
}

function rememberMacro(path) {
  const list = [path, ...((settings.recent_macros) || []).filter(p => p !== path)].slice(0, 8);
  const dir = path.slice(0, path.lastIndexOf("/")) || "~";
  saveSettings({ recent_macros: list, macro_dir: dir });
}

async function macroDialog() {
  const api = window.pywebview && window.pywebview.api;
  if (api) {
    const p = await api.pick_file("macro", settings.macro_dir || "~");
    if (!p) return;
    rememberMacro(p);
    send({ t: "macro_run", path: p });
  } else {
    const f = await pickLocalFile(".ttl,text/plain");
    if (f) send({ t: "macro_run", source: f.text, path: f.name });
  }
}

async function sendFileDialog() {
  const api = window.pywebview && window.pywebview.api;
  let path = null, text = null;
  if (api) { path = await api.pick_file("file", "~"); if (!path) return; }
  else { const f = await pickLocalFile(""); if (!f) return; text = f.text; }
  const binary = await dialog({
    title: "Send file", html: `<p class="msg">Send ${esc(path ? path.split("/").pop() : "the file")} to the host as…</p>`,
    buttons: [{ label: "Cancel", value: null }, { label: "Binary (as is)", value: "bin" }, { label: "Text", value: "text", primary: true }],
  });
  if (!binary) return;
  if (path) send({ t: "send_file", path, binary: binary === "bin" });
  else send({ t: "data", d: binary === "bin" ? text : text.replace(/\r?\n/g, "\r") });
}

// Drop a .ttl file on the window to run it; other files are offered for sending.
const wrap = $("#term-wrap");
wrap.addEventListener("dragover", (e) => { e.preventDefault(); wrap.classList.add("dragover"); });
wrap.addEventListener("dragleave", () => wrap.classList.remove("dragover"));
wrap.addEventListener("drop", (e) => {
  e.preventDefault(); wrap.classList.remove("dragover");
  const f = e.dataTransfer.files && e.dataTransfer.files[0];
  if (!f) { const t = e.dataTransfer.getData("text/plain"); if (t) doPaste(t); return; }
  const r = new FileReader();
  r.onload = async () => {
    if (/\.ttl$/i.test(f.name)) {
      if (await confirmBox("Run macro", `Run the macro ${f.name}?`)) send({ t: "macro_run", source: r.result, path: f.name });
    } else if (status.connected && await confirmBox("Send file", `Send ${f.name} to the host as text?`)) {
      send({ t: "data", d: String(r.result).replace(/\r?\n/g, "\r") });
    }
  };
  r.readAsText(f);
});

// ---------------------------------------------------------------- Setup dialogs
async function terminalSetup() {
  const t = settings.terminal;
  const res = await dialog({
    title: "Terminal setup", wide: true,
    html: `<div class="form">
      <label>Character set</label>${sel("t-enc", [["utf-8", "UTF-8"], ["shift_jis", "Japanese (Shift_JIS / CP932)"], ["euc-jp", "Japanese (EUC-JP)"], ["iso-8859-1", "Latin-1 (ISO-8859-1)"], ["cp437", "PC (CP437)"], ["gbk", "Chinese (GBK)"], ["big5", "Chinese (Big5)"], ["euc-kr", "Korean (EUC-KR)"]], t.encoding)}
      <label>New-line: receive</label>${sel("t-rx", [["AUTO", "AUTO (as received)"], ["CR", "CR (treat CR as new line)"], ["LF", "LF (treat LF as new line)"]], t.rx_newline)}
      <label>New-line: transmit</label>${sel("t-tx", [["CR", "CR"], ["CRLF", "CR+LF"], ["LF", "LF"]], t.tx_newline)}
      <label>Terminal ID</label>${sel("t-type", ["xterm-256color", "xterm", "vt100", "vt220", "linux", "ansi"], t.term_type)}
      <label>Scrollback lines</label><div class="row"><input type="number" id="t-sb" min="100" max="200000" value="${t.scrollback}"></div>
      <label>Bell</label>${sel("t-bell", [["visual", "Flash the window"], ["sound", "Beep"], ["none", "Off"]], t.bell)}
      <label></label><div class="checks">
        <label><input type="checkbox" id="t-echo" ${t.local_echo ? "checked" : ""}> Local echo</label>
        <label><input type="checkbox" id="t-cos" ${t.copy_on_select ? "checked" : ""}> Copy text when it is selected</label>
        <label><input type="checkbox" id="t-rcp" ${t.right_click_paste ? "checked" : ""}> Right-click pastes</label>
        <label><input type="checkbox" id="t-pc" ${t.paste_confirm ? "checked" : ""}> Confirm before pasting several lines</label>
        <label><input type="checkbox" id="t-meta" ${t.option_is_meta ? "checked" : ""}> Use Option as Meta key</label>
        <label><input type="checkbox" id="t-acd" ${t.auto_connect_dialog ? "checked" : ""}> Show "New connection" when a window opens</label>
      </div></div>
      <p class="hint" style="margin:12px 0 0">The terminal ID is used for new connections.</p>`,
    buttons: [{ label: "Cancel", value: null }, { label: "OK", value: true, primary: true }],
    collect: (md) => ({
      encoding: $("#t-enc", md).value, rx_newline: $("#t-rx", md).value, tx_newline: $("#t-tx", md).value,
      term_type: $("#t-type", md).value, scrollback: Math.max(100, +$("#t-sb", md).value || 10000), bell: $("#t-bell", md).value,
      local_echo: $("#t-echo", md).checked, copy_on_select: $("#t-cos", md).checked, right_click_paste: $("#t-rcp", md).checked,
      paste_confirm: $("#t-pc", md).checked, option_is_meta: $("#t-meta", md).checked, auto_connect_dialog: $("#t-acd", md).checked,
    }),
  });
  if (res) saveSettings({ terminal: res });
}

async function windowSetup() {
  const f = settings.font;
  const res = await dialog({
    title: "Window and font",
    html: `<div class="form">
      <label>Colors</label>${sel("w-theme", Object.entries(THEME_NAMES), settings.theme)}
      <label>Font</label>${sel("w-font", [["Menlo, Monaco, 'Osaka-Mono', monospace", "Menlo"], ["Monaco, monospace", "Monaco"], ["'SF Mono', Menlo, monospace", "SF Mono"], ["'Osaka-Mono', Osaka, monospace", "Osaka (Japanese)"], ["Courier, monospace", "Courier"], ["'Courier New', monospace", "Courier New"], ["'Andale Mono', monospace", "Andale Mono"]], f.family)}
      <label>Size</label><div class="row"><input type="number" id="w-size" min="8" max="40" value="${f.size}"> pt</div>
      <label>Cursor</label>${sel("w-cursor", [["block", "Block"], ["underline", "Underline"], ["bar", "Vertical bar"]], f.cursor || "block")}
      <label></label><div class="checks"><label><input type="checkbox" id="w-blink" ${f.blink !== false ? "checked" : ""}> Blinking cursor</label></div>
    </div>`,
    buttons: [{ label: "Cancel", value: null }, { label: "OK", value: true, primary: true }],
    collect: (md) => ({ theme: $("#w-theme", md).value, font: { family: $("#w-font", md).value, size: Math.min(40, Math.max(8, +$("#w-size", md).value || 14)), cursor: $("#w-cursor", md).value, blink: $("#w-blink", md).checked } }),
  });
  if (res) saveSettings(res);
}

async function serialSetup() {
  const live = status.connected && status.kind === "serial";
  const s = settings.serial;
  const res = await dialog({
    title: live ? "Serial port (applies now)" : "Serial port defaults",
    html: `<div class="form">${serialFields(s)}</div>${live ? "" : '<p class="hint" style="margin:12px 0 0">To open a port, use File › New connection › Serial.</p>'}`,
    buttons: [{ label: "Cancel", value: null }, { label: "OK", value: true, primary: true }],
    collect: (md) => readSerial(md),
  });
  if (!res) return;
  saveSettings({ serial: res }, live ? { serial_live: res } : {});
}

// ---------------------------------------------------------------- Help
function shortcutsHelp() {
  const k = IS_MAC ? "⌘" : "Ctrl+Shift+";
  const rows = [["O", "New connection"], ["N", "New window"], ["⇧D", "Duplicate session"], ["R", "Reconnect"], ["⇧W", "Disconnect"], ["W", "Close window"],
    ["L", "Start / stop log"], ["C / V", "Copy / paste"], ["F", "Find"], ["K", "Clear screen and scrollback"], [",", "Terminal setup"],
    ["+ / − / 0", "Text size"], ["B", "Send break"], ["⇧M", "Run macro"], [".", "Stop macro"]];
  dialog({ title: "Keyboard shortcuts", wide: true, html: `<table class="keys">${rows.map(([a, b]) => `<tr><td>${k}${a}</td><td>${b}</td></tr>`).join("")}
    <tr><td>Select</td><td>Copies automatically (can be turned off in Setup › Terminal)</td></tr>
    <tr><td>Right-click</td><td>Pastes, like Tera Term</td></tr>
    <tr><td>${k}click link</td><td>Opens the link in your browser</td></tr>
    <tr><td>Drop a .ttl file</td><td>Runs the macro</td></tr></table>` });
}

function macroHelp() {
  const cmds = ["connect", "disconnect", "closett", "testlink", "send", "sendln", "sendbreak", "sendfile", "sendbinary", "wait", "waitln", "waitregex", "waitrecv", "waitn", "recvln", "flushrecv",
    "pause", "mpause", "timeout / mtimeout", "if … then / elseif / else / endif", "while / endwhile", "until / enduntil", "do / loop", "for / next", "break / continue", "goto / call / return", "include / exit / end",
    "messagebox", "inputbox", "passwordbox", "yesnobox", "listbox", "statusbox", "dispstr", "settitle", "setecho", "beep",
    "logopen", "logclose", "logpause", "logstart", "logwrite", "intdim / strdim", "ifdefined",
    "strconcat", "strcompare", "strlen", "strscan", "strcopy", "strinsert", "strremove", "strreplace", "strmatch", "strtrim", "strsplit", "strjoin", "tolower", "toupper", "str2int", "int2str", "sprintf / sprintf2", "code2str", "str2code", "crc32",
    "fileopen", "filecreate", "filereadln", "fileread", "filewrite", "filewriteln", "fileclose", "fileseek", "filesearch", "filedelete", "filerename", "filecopy", "filestat", "foldersearch", "foldercreate", "makepath", "basename", "dirname",
    "getdate", "gettime", "gettickcount", "random", "getenv", "setenv", "getdir", "setdir", "exec", "clipb2var", "var2clipb", "setbaud", "setflowctrl"];
  dialog({ title: "Macro commands (TTL)", wide: true, html: `<p class="msg">TeraMac runs Tera Term macros (.ttl). Supported commands:</p><div class="cmdlist">${cmds.map(esc).join("<br>")}</div>
    <p class="hint" style="margin-top:12px">Serial ports in <b>connect</b>: use <code>'/C=1 /BAUD=115200'</code> (first port in the list) or <code>'/DEV=/dev/cu.usbserial-1410 /BAUD=9600'</code>. SSH: <code>'host:22 /ssh /auth=password /user=me /passwd=secret'</code>.</p>` });
}

function about() {
  dialog({ title: "About TeraMac", html: `<p class="msg"><b>TeraMac</b> — a Tera Term style terminal for macOS.
Serial, SSH, Telnet and TTL macros.

Terminal emulation by xterm.js (MIT license). Not affiliated with the Tera Term Project.</p>` });
}

window.teramacRun = (cmd, arg) => run(cmd, arg);

// ---------------------------------------------------------------- start
updateMenuState();
connectSocket();
term.focus();
window.addEventListener("focus", () => { if (!document.querySelector(".modal-back") && $("#find-bar").hidden) term.focus(); });
})();
