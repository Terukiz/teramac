"""TeraMac application: a local web server that drives xterm.js in a native
window (pywebview / WKWebView on macOS) and owns the connections."""
from __future__ import annotations

import argparse
import asyncio
import codecs
import copy
import datetime as _dt
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import webbrowser
from typing import Any, Optional

from aiohttp import WSMsgType, web

from . import APP_NAME, __version__
from .sessions import (SerialSession, Session, SessionError, SSHSession, TelnetSession,
                       list_serial_ports)
from .ttl import Interpreter, MacroError, MacroHost, parse_connect_spec

STATIC = os.path.join(os.path.dirname(__file__), "static")

# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

DEFAULTS: dict = {
    "terminal": {
        "encoding": "utf-8", "tx_newline": "CR", "rx_newline": "AUTO", "local_echo": False,
        "scrollback": 10000, "term_type": "xterm-256color", "bell": "visual",
        "copy_on_select": True, "right_click_paste": True, "paste_confirm": True,
        "option_is_meta": True, "auto_connect_dialog": True,
    },
    "font": {"family": "Menlo, Monaco, 'Osaka-Mono', monospace", "size": 14},
    "theme": "dark",
    "serial": {"port": "", "baud": 9600, "bytesize": 8, "parity": "N", "stopbits": 1,
               "flow": "none", "char_delay_ms": 0, "line_delay_ms": 0},
    "ssh": {"user": "", "auth": "auto", "keyfile": "", "keepalive": 30},
    "last": {"mode": "tcp", "service": "ssh", "host": "", "port": 22},
    "history": [],
    "log": {"dir": "~/Documents/TeraMac Logs", "plain": True, "timestamp": False,
            "append": False, "binary": False},
    "macro_dir": "~",
}


def settings_dir() -> str:
    if sys.platform == "darwin":
        d = os.path.expanduser(f"~/Library/Application Support/{APP_NAME}")
    else:
        d = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")), APP_NAME.lower())
    os.makedirs(d, exist_ok=True)
    return d


def _merge(base, over):
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


class Settings:
    def __init__(self):
        self.path = os.path.join(settings_dir(), "settings.json")
        self.data = copy.deepcopy(DEFAULTS)
        self._lock = threading.Lock()
        try:
            with open(self.path) as f:
                self.data = _merge(DEFAULTS, json.load(f))
        except (OSError, ValueError):
            pass

    def save(self):
        with self._lock:
            tmp = self.path + ".tmp"
            with open(tmp, "w") as f:
                json.dump(self.data, f, indent=2)
            os.replace(tmp, self.path)

    def update(self, new: dict):
        self.data = _merge(self.data, new)
        self.save()

    def remember(self, conn: dict):
        """Keep a connection history (never stores passwords)."""
        entry = {k: v for k, v in conn.items() if k not in ("password", "passphrase")}
        label = _conn_label(entry)
        hist = [h for h in self.data.get("history", []) if _conn_label(h) != label]
        hist.insert(0, entry)
        self.data["history"] = hist[:20]
        self.save()


def _conn_label(c: dict) -> str:
    if c.get("kind") == "serial":
        return f"serial:{c.get('port')}"
    user = f"{c.get('user')}@" if c.get("kind") == "ssh" and c.get("user") else ""
    return f"{c.get('kind')}:{user}{c.get('host')}:{c.get('port')}"


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[PX^_][^\x1b]*\x1b\\|\x1b[()*+][0-9A-Za-z]|\x1b[@-Z\\-_=>78]")
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class Logger:
    def __init__(self):
        self.f = None
        self.path = ""
        self.binary = False
        self.plain = True
        self.timestamp = False
        self.paused = False
        self._bol = True
        self._cr = False

    @property
    def active(self):
        return self.f is not None

    def open(self, path, binary=False, append=False, plain=True, timestamp=False):
        self.close()
        path = os.path.expanduser(path)
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.f = open(path, "ab" if append else "wb")
        self.path, self.binary, self.plain, self.timestamp = path, binary, plain, timestamp
        self.paused = False
        self._bol = True
        self._cr = False

    def close(self):
        if self.f:
            try:
                self.f.close()
            except OSError:
                pass
        self.f = None

    def write_raw(self, data: bytes):
        if self.f and self.binary and not self.paused:
            self.f.write(data)
            self.f.flush()

    def write_text(self, text: str):
        if not self.f or self.binary or self.paused:
            return
        if self.plain:
            text = _ANSI.sub("", text)
            text = _CTRL.sub(lambda m: "\t" if m.group(0) == "\t" else "", text)
            out = []
            for ch in text:
                if ch == "\r":
                    self._cr = True
                    continue
                if ch == "\n":
                    out.append("\n")
                    self._cr = False
                    continue
                if self._cr:  # bare CR: start a new line in the log
                    out.append("\n")
                    self._cr = False
                out.append(ch)
            text = "".join(out)
        if self.timestamp:
            parts = []
            for ch in text:
                if self._bol:
                    parts.append(_dt.datetime.now().strftime("[%Y-%m-%d %H:%M:%S.%f")[:-3] + "] ")
                    self._bol = False
                parts.append(ch)
                if ch == "\n":
                    self._bol = True
            text = "".join(parts)
        self.f.write(text.encode("utf-8"))
        self.f.flush()


# ---------------------------------------------------------------------------
# Clipboard / helpers (macOS first, Linux fallbacks for testing)
# ---------------------------------------------------------------------------

def clipboard_get() -> str:
    for cmd in (["pbpaste"], ["xclip", "-selection", "clipboard", "-o"], ["wl-paste", "-n"]):
        if shutil.which(cmd[0]):
            try:
                return subprocess.run(cmd, capture_output=True, timeout=3,
                                      env={**os.environ, "LANG": "en_US.UTF-8"}).stdout.decode("utf-8", "replace")
            except (OSError, subprocess.SubprocessError):
                pass
    return ""


def clipboard_set(text: str):
    for cmd in (["pbcopy"], ["xclip", "-selection", "clipboard"], ["wl-copy"]):
        if shutil.which(cmd[0]):
            try:
                subprocess.run(cmd, input=text.encode("utf-8"), timeout=3,
                               env={**os.environ, "LANG": "en_US.UTF-8"})
                return
            except (OSError, subprocess.SubprocessError):
                pass


def open_external(url: str):
    if not re.match(r"^(https?|ftp|mailto):", url, re.I):
        return
    if sys.platform == "darwin":
        subprocess.Popen(["open", url])
    else:
        webbrowser.open(url)


ENCODINGS = {"utf-8": "utf-8", "shift_jis": "cp932", "euc-jp": "euc_jp", "iso-8859-1": "latin-1",
             "cp437": "cp437", "gbk": "gbk", "big5": "big5", "euc-kr": "euc_kr"}

NEWLINES = {"CR": "\r", "CRLF": "\r\n", "LF": "\n"}


# ---------------------------------------------------------------------------
# One terminal window
# ---------------------------------------------------------------------------

class TerminalController(MacroHost):
    def __init__(self, server: "Server", ws: web.WebSocketResponse):
        self.server = server
        self.settings = server.settings
        self.ws = ws
        self.session: Optional[Session] = None
        self.conn_info: dict = {}
        self.cols, self.rows = 80, 24
        self.logger = Logger()
        self.macro: Optional[Interpreter] = None
        self.macro_task: Optional[asyncio.Task] = None
        self.pending: dict[str, asyncio.Future] = {}
        self.title = APP_NAME
        self._set_decoder()
        self._rx_cr = False
        self.connecting = False

    # -- outgoing ------------------------------------------------------------
    def send(self, obj: dict):
        if not self.ws.closed:
            asyncio.ensure_future(self._send(obj))

    async def _send(self, obj):
        try:
            await self.ws.send_str(json.dumps(obj))
        except (ConnectionError, RuntimeError):
            pass

    @property
    def term(self) -> dict:
        return self.settings.data["terminal"]

    def _set_decoder(self):
        enc = ENCODINGS.get(self.settings.data["terminal"]["encoding"], "utf-8")
        self.decoder = codecs.getincrementaldecoder(enc)(errors="replace")
        self.enc = enc

    def encode(self, text: str) -> bytes:
        return text.encode(self.enc, "replace")

    def newline(self) -> str:
        return NEWLINES.get(self.term["tx_newline"], "\r")

    def _status(self):
        self.send({
            "t": "status", "connected": bool(self.session and not self.session.closed),
            "connecting": self.connecting,
            "desc": self.session.description if self.session and not self.session.closed else "",
            "kind": self.session.kind if self.session else "",
            "log": self.logger.path if self.logger.active else "",
            "log_paused": self.logger.paused,
            "macro": os.path.basename(self.macro.path) if self.macro and self.macro.running else "",
            "title": self.title,
        })

    # -- incoming data from the link --------------------------------------------
    def _on_data(self, data: bytes):
        self.logger.write_raw(data)
        text = self.decoder.decode(data)
        if not text:
            return
        if self.macro and self.macro.running:
            self.macro.feed(text)
        self.logger.write_text(text)
        text = self._rx_convert(text)
        self.send({"t": "data", "d": text})

    def _rx_convert(self, text: str) -> str:
        mode = self.term["rx_newline"]
        if mode == "CR":  # a received CR means a new line
            if self._rx_cr and text.startswith("\n"):
                text = text[1:]
            self._rx_cr = text.endswith("\r")
            text = re.sub(r"\r(?!\n)", "\r\n", text)
        elif mode == "LF":  # a received LF means a new line
            text = re.sub(r"(?<!\r)\n", "\r\n", text)
            if self._rx_cr and text.startswith("\r\n"):
                text = "\n" + text[2:]
            self._rx_cr = text.endswith("\r")
        return text

    def _on_close(self, reason: str):
        self.display(f"\r\n\x1b[33m[{reason}]\x1b[0m\r\n")
        self.title = APP_NAME
        self._status()

    # -- connecting ---------------------------------------------------------------
    async def connect_dict(self, c: dict, remember=True):
        if self.session and not self.session.closed:
            await self.session.close()
        kind = c.get("kind")
        self.connecting = True
        self._status()
        cb = dict(on_data=self._on_data, on_close=self._on_close)
        if kind == "serial":
            s = SerialSession(**cb, **{k: v for k, v in c.items() if k != "kind"})
        elif kind == "ssh":
            s = SSHSession(**cb, confirm=self._confirm, prompt=self._prompt,
                           term_type=self.term["term_type"],
                           keepalive=self.settings.data["ssh"].get("keepalive", 30),
                           **{k: v for k, v in c.items() if k not in ("kind",)})
        elif kind in ("telnet", "tcp"):
            s = TelnetSession(**cb, host=c["host"], port=c.get("port", 23), raw=kind == "tcp")
        else:
            self.connecting = False
            raise SessionError(f"Unknown connection type {kind!r}")
        self._set_decoder()
        self._rx_cr = False
        self.display(f"\x1b[2m[Connecting to {s.description}...]\x1b[0m\r\n")
        try:
            await s.open(self.cols, self.rows)
        except SessionError:
            self.connecting = False
            self._status()
            raise
        except Exception as e:
            self.connecting = False
            self._status()
            raise SessionError(str(e)) from e
        self.connecting = False
        self.session = s
        self.conn_info = dict(c)
        self.title = s.description
        if remember:
            self.settings.remember(c)
            self.server.broadcast_settings()
        self.display(f"\x1b[2m[Connected]\x1b[0m\r\n")
        self._status()

    async def connect(self, spec: str):  # TTL 'connect'
        ports = [p["device"] for p in list_serial_ports()]
        c = parse_connect_spec(spec, ports)
        await self.connect_dict(c)

    async def disconnect(self):
        if self.session and not self.session.closed:
            await self.session.close()
        self._status()

    def is_connected(self):
        return bool(self.session and not self.session.closed)

    async def send_bytes(self, data: bytes):
        if self.term.get("local_echo"):
            self.send({"t": "data", "d": self._rx_convert(data.decode(self.enc, "replace"))})
        if self.session and not self.session.closed:
            await self.session.write(data)

    async def send_break(self):
        if self.session:
            await self.session.send_break()

    def set_serial(self, **kw):
        if isinstance(self.session, SerialSession):
            self.session.apply(**kw)
            self.title = self.session.description
            self._status()

    # -- dialogs (shown by the page, answered over the socket) ----------------
    async def dialog(self, kind, title, text, default=""):
        did = secrets.token_hex(6)
        fut = asyncio.get_running_loop().create_future()
        self.pending[did] = fut
        self.send({"t": "dialog", "id": did, "kind": kind, "title": title, "text": text,
                   "default": default})
        try:
            return await fut
        finally:
            self.pending.pop(did, None)

    async def _confirm(self, title, text):
        return bool(await self.dialog("yesno", title, text))

    async def _prompt(self, title, text, secret):
        return await self.dialog("password" if secret else "input", title, text)

    def display(self, text):
        self.send({"t": "data", "d": text})

    def status(self, title, text):
        self.send({"t": "statusbox", "title": title, "text": text})

    def beep(self):
        self.send({"t": "beep"})

    def set_title(self, title):
        self.title = title or APP_NAME
        self._status()

    def get_title(self):
        return self.title

    def set_echo(self, on):
        self.term["local_echo"] = bool(on)
        self.send({"t": "settings", "settings": self.settings.data})

    def clipboard_get(self):
        return clipboard_get()

    def clipboard_set(self, text):
        clipboard_set(text)

    # -- logging -----------------------------------------------------------------
    def log_open(self, path, binary=False, append=False, plain=True, timestamp=False):
        try:
            self.logger.open(path, binary, append, plain, timestamp)
        except OSError as e:
            self.display(f"\r\n[Cannot open log file: {e}]\r\n")
            return False
        self._status()
        return True

    def log_close(self):
        self.logger.close()
        self._status()

    def log_pause(self, paused):
        self.logger.paused = paused
        self._status()

    def log_write(self, text):
        self.logger.write_text(text)

    def default_log_path(self):
        d = os.path.expanduser(self.settings.data["log"]["dir"])
        name = re.sub(r"[^\w.@-]+", "_", self.session.description if self.session else "session")
        return os.path.join(d, f"{_dt.datetime.now():%Y%m%d-%H%M%S}_{name}.log")

    # -- macros ------------------------------------------------------------------
    async def run_macro(self, source: Optional[str], path: str, params=None):
        if self.macro and self.macro.running:
            self.display("\r\n[A macro is already running]\r\n")
            return
        try:
            if source is None:
                with open(os.path.expanduser(path), encoding="utf-8", errors="replace") as f:
                    source = f.read()
            self.macro = Interpreter(self, source, path, params=params)
        except (OSError, MacroError) as e:
            await self.dialog("message", "MACRO: Error", str(e))
            return
        self.macro_task = asyncio.create_task(self._macro_runner(self.macro))
        self._status()

    async def _macro_runner(self, m: Interpreter):
        try:
            await m.run()
        except MacroError as e:
            self.send({"t": "dialog", "id": "", "kind": "message", "title": "MACRO: Error",
                       "text": str(e)})
        except asyncio.CancelledError:
            pass
        except Exception as e:  # pragma: no cover - unexpected
            self.send({"t": "dialog", "id": "", "kind": "message", "title": "MACRO: Error",
                       "text": f"Internal error: {e!r}"})
        finally:
            self._status()

    def stop_macro(self):
        if self.macro and self.macro.running:
            self.macro.stop()
            for fut in list(self.pending.values()):
                if not fut.done():
                    fut.set_result(None)

    # -- messages from the page -------------------------------------------------
    async def handle(self, msg: dict):
        t = msg.get("t")
        if t == "data":
            data = msg.get("d", "")
            if self.term.get("tx_newline") != "CR":
                data = data.replace("\r", self.newline())
            await self.send_bytes(self.encode(data))
        elif t == "resize":
            self.cols, self.rows = int(msg["cols"]), int(msg["rows"])
            if self.session:
                self.session.resize(self.cols, self.rows)
        elif t == "connect":
            c = msg.get("conn", {})
            try:
                await self.connect_dict(c)
            except SessionError as e:
                self.display(f"\x1b[31m[{e}]\x1b[0m\r\n")
                self.send({"t": "connect_failed", "error": str(e)})
        elif t == "connect_spec":
            try:
                await self.connect(msg.get("spec", ""))
            except (SessionError, ValueError) as e:
                self.display(f"\x1b[31m[{e}]\x1b[0m\r\n")
        elif t == "reconnect":
            if self.conn_info:
                try:
                    await self.connect_dict(self.conn_info, remember=False)
                except SessionError as e:
                    self.display(f"\x1b[31m[{e}]\x1b[0m\r\n")
        elif t == "disconnect":
            await self.disconnect()
        elif t == "break":
            await self.send_break()
            self.display("\x1b[2m[Break sent]\x1b[0m\r\n")
        elif t == "ports":
            self.send({"t": "ports", "ports": list_serial_ports()})
        elif t == "dialog_reply":
            fut = self.pending.get(msg.get("id"))
            if fut and not fut.done():
                fut.set_result(msg.get("value"))
        elif t == "save_settings":
            self.settings.update(msg.get("settings", {}))
            if self.session and self.session.kind == "serial" and "serial_live" in msg:
                self.set_serial(**msg["serial_live"])
            self._set_decoder()
            self.server.broadcast_settings()
        elif t == "forget_history":
            label = msg.get("label")
            self.settings.data["history"] = [h for h in self.settings.data["history"] if _conn_label(h) != label]
            self.settings.save()
            self.server.broadcast_settings()
        elif t == "log_start":
            path = msg.get("path") or self.default_log_path()
            o = self.settings.data["log"]
            ok = self.log_open(path, msg.get("binary", o["binary"]), msg.get("append", o["append"]),
                               msg.get("plain", o["plain"]), msg.get("timestamp", o["timestamp"]))
            if ok:
                self.display(f"\x1b[2m[Logging to {self.logger.path}]\x1b[0m\r\n")
        elif t == "log_stop":
            if self.logger.active:
                p = self.logger.path
                self.log_close()
                self.display(f"\x1b[2m[Log saved: {p}]\x1b[0m\r\n")
        elif t == "log_pause":
            self.log_pause(not self.logger.paused)
        elif t == "log_default_path":
            self.send({"t": "log_default_path", "path": self.default_log_path()})
        elif t == "macro_run":
            await self.run_macro(msg.get("source"), msg.get("path") or "<macro>", msg.get("params"))
        elif t == "macro_stop":
            self.stop_macro()
        elif t == "send_file":
            path = os.path.expanduser(msg.get("path", ""))
            try:
                with open(path, "rb") as f:
                    data = f.read()
            except OSError as e:
                self.display(f"\r\n[Cannot read {path}: {e}]\r\n")
                return
            if not msg.get("binary"):
                data = self.encode(data.decode("utf-8", "replace").replace("\r\n", "\n").replace("\n", self.newline()))
            await self.send_bytes(data)
        elif t == "clipboard_get":
            self.send({"t": "clipboard", "text": clipboard_get(), "purpose": msg.get("purpose", "paste")})
        elif t == "clipboard_set":
            clipboard_set(msg.get("text", ""))
        elif t == "open_url":
            open_external(msg.get("url", ""))
        elif t == "hello":
            self.cols, self.rows = int(msg.get("cols", 80)), int(msg.get("rows", 24))
            self.send({"t": "hello", "settings": self.settings.data, "version": __version__,
                       "native": self.server.native, "platform": sys.platform})
            self._status()
            if self.server.startup_macro:
                path, self.server.startup_macro = self.server.startup_macro, None
                await self.run_macro(None, path, self.server.startup_params)
            elif self.server.startup_spec:
                spec, self.server.startup_spec = self.server.startup_spec, None
                try:
                    await self.connect(spec)
                except (SessionError, ValueError) as e:
                    self.display(f"\x1b[31m[{e}]\x1b[0m\r\n")
            elif self.term.get("auto_connect_dialog", True):
                self.send({"t": "show_connect"})

    async def shutdown(self):
        self.stop_macro()
        if self.macro_task:
            self.macro_task.cancel()
        if self.session and not self.session.closed:
            await self.session.close()
        self.logger.close()


# ---------------------------------------------------------------------------
# Server
# ---------------------------------------------------------------------------

class Server:
    def __init__(self, native: bool):
        self.settings = Settings()
        self.token = secrets.token_urlsafe(24)
        self.controllers: set[TerminalController] = set()
        self.native = native
        self.port = 0
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.startup_macro: Optional[str] = None
        self.startup_params: list = []
        self.startup_spec: Optional[str] = None
        self.ready = threading.Event()
        self.runner = None

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}/?token={self.token}"

    def broadcast_settings(self):
        for c in list(self.controllers):
            c.send({"t": "settings", "settings": self.settings.data})

    async def index(self, request):
        if request.query.get("token") != self.token:
            return web.Response(status=403, text="Forbidden")
        with open(os.path.join(STATIC, "index.html"), encoding="utf-8") as f:
            html = f.read()
        return web.Response(text=html.replace("__TOKEN__", self.token), content_type="text/html",
                            headers={"Cache-Control": "no-store"})

    async def websocket(self, request):
        origin = request.headers.get("Origin", "")
        if request.query.get("token") != self.token or (origin and origin != f"http://127.0.0.1:{self.port}"):
            return web.Response(status=403, text="Forbidden")
        ws = web.WebSocketResponse(heartbeat=30, max_msg_size=64 * 1024 * 1024)
        await ws.prepare(request)
        ctl = TerminalController(self, ws)
        self.controllers.add(ctl)
        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    try:
                        data = json.loads(msg.data)
                    except ValueError:
                        continue
                    if data.get("t") in ("connect", "macro_run", "connect_spec", "reconnect", "send_file"):
                        asyncio.create_task(ctl.handle(data))  # long-running: don't block input
                    else:
                        await ctl.handle(data)
                elif msg.type in (WSMsgType.ERROR, WSMsgType.CLOSE):
                    break
        finally:
            self.controllers.discard(ctl)
            await ctl.shutdown()
        return ws

    async def start(self, port=0):
        app = web.Application()
        app.router.add_get("/", self.index)
        app.router.add_get("/ws", self.websocket)
        app.router.add_static("/static/", STATIC, show_index=False)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", port)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]
        self.ready.set()

    def run_in_thread(self, port=0):
        def target():
            self.loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self.loop)
            self.loop.run_until_complete(self.start(port))
            self.loop.run_forever()
        th = threading.Thread(target=target, name="teramac-server", daemon=True)
        th.start()
        self.ready.wait(15)
        return th


# ---------------------------------------------------------------------------
# Native window glue (pywebview)
# ---------------------------------------------------------------------------

class WindowApi:
    """Methods callable from the page as window.pywebview.api.*"""

    def __init__(self, app: "NativeApp"):
        self._app = app
        self._window = None

    def new_window(self):
        self._app.open_window()

    def set_title(self, title):
        if self._window:
            self._window.set_title(title)

    def close_window(self):
        if self._window:
            self._window.destroy()

    def _dialog_const(self, name):
        import webview
        fd = getattr(webview, "FileDialog", None)
        if fd is not None:
            return getattr(fd, name)
        return getattr(webview, f"{name}_DIALOG")

    def pick_file(self, purpose="macro", directory=""):
        types = {"macro": ("TTL macro (*.ttl)", "All files (*.*)"),
                 "key": ("All files (*.*)",), "file": ("All files (*.*)",)}.get(purpose, ("All files (*.*)",))
        start = os.path.expanduser(directory or ("~/.ssh" if purpose == "key" else "~"))
        res = self._window.create_file_dialog(self._dialog_const("OPEN"), directory=start,
                                              allow_multiple=False, file_types=types)
        if not res:
            return None
        return res[0] if isinstance(res, (list, tuple)) else res

    def save_file(self, default_path=""):
        default_path = os.path.expanduser(default_path)
        d, name = os.path.split(default_path)
        os.makedirs(d, exist_ok=True) if d else None
        res = self._window.create_file_dialog(self._dialog_const("SAVE"), directory=d or os.path.expanduser("~"),
                                              save_filename=name or "teramac.log")
        if not res:
            return None
        return res[0] if isinstance(res, (list, tuple)) else res


class NativeApp:
    def __init__(self, server: Server):
        self.server = server
        self.count = 0

    def open_window(self):
        import webview
        self.count += 1
        api = WindowApi(self)
        w = webview.create_window(APP_NAME, self.server.url, js_api=api, width=900, height=600,
                                  min_size=(400, 250), text_select=True, background_color="#1e1e1e")
        api._window = w
        return w


def _native_menus():
    """Menus in the macOS menu bar; each item runs the same command as the in-window menu."""
    try:
        import webview
        from webview.menu import Menu, MenuAction, MenuSeparator
    except ImportError:
        return []

    def act(cmd):
        def fn():
            w = webview.active_window()
            if w:
                w.evaluate_js(f"window.teramacRun && window.teramacRun({json.dumps(cmd)})")
        return fn

    def items(pairs):
        return [MenuSeparator() if p is None else MenuAction(p[0], act(p[1])) for p in pairs]

    return [
        Menu("Connection", items([("New connection…", "connect"), ("New window", "new_window"),
                                  None, ("Reconnect", "reconnect"), ("Disconnect", "disconnect"),
                                  None, ("Log…", "log"), ("Stop logging", "log_stop"),
                                  ("Send file…", "send_file")])),
        Menu("Setup", items([("Terminal…", "setup_terminal"), ("Window and font…", "setup_window"),
                             ("Serial port…", "setup_serial")])),
        Menu("Control", items([("Send break", "break"), ("Reset terminal", "reset"),
                               ("Clear screen and scrollback", "clear_buffer"), None,
                               ("Macro…", "macro"), ("Stop macro", "macro_stop")])),
        Menu("Help", items([("Keyboard shortcuts", "shortcuts"), ("Macro commands", "macro_help"),
                            ("About TeraMac", "about")])),
    ]


def _set_dock_icon():
    if sys.platform != "darwin":
        return
    icon = os.path.join(os.path.dirname(__file__), "static", "icon.png")
    try:
        from AppKit import NSApplication, NSImage  # type: ignore
        img = NSImage.alloc().initWithContentsOfFile_(icon)
        if img:
            NSApplication.sharedApplication().setApplicationIconImage_(img)
    except Exception:
        pass


def main(argv=None):
    ap = argparse.ArgumentParser(prog=APP_NAME.lower(), description=f"{APP_NAME} {__version__} - a Tera Term style terminal for macOS")
    ap.add_argument("target", nargs="?", help="host[:port], /dev/cu.* device, or a .ttl macro file")
    ap.add_argument("options", nargs=argparse.REMAINDER, help="Tera Term style options, e.g. /ssh /user=me /BAUD=115200")
    ap.add_argument("--browser", action="store_true", help="use the web browser instead of a native window")
    ap.add_argument("--port", type=int, default=0, help="local port for the UI server (default: random)")
    ap.add_argument("--no-open", action="store_true", help="start the server only and print the URL")
    ap.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    args = ap.parse_args(argv)

    native = not args.browser and not args.no_open
    if native:
        try:
            import webview  # noqa: F401
        except ImportError:
            print("pywebview is not installed; opening in your web browser instead.", file=sys.stderr)
            native = False

    server = Server(native)
    if args.target:
        if args.target.lower().endswith(".ttl"):
            server.startup_macro = os.path.abspath(os.path.expanduser(args.target))
            server.startup_params = args.options
        else:
            server.startup_spec = " ".join([args.target] + list(args.options or []))
    server.run_in_thread(args.port)

    if args.no_open:
        print(server.url, flush=True)
    if native:
        import webview
        if sys.platform == "darwin":
            try:  # show "TeraMac" (not "Python") in the menu bar
                from Foundation import NSBundle  # type: ignore
                info = NSBundle.mainBundle().infoDictionary()
                if info is not None:
                    info["CFBundleName"] = APP_NAME
            except Exception:
                pass
        app = NativeApp(server)
        app.open_window()
        webview.start(_set_dock_icon, private_mode=False, menu=_native_menus())
    else:
        if not args.no_open:
            webbrowser.open(server.url)
            print(f"{APP_NAME} is running at {server.url}\nPress Ctrl+C to quit.", flush=True)
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
