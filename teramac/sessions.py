"""Connection back-ends: serial port, SSH, Telnet and raw TCP.

Every session exposes the same small interface so the terminal controller
and the macro engine never need to know which kind of link is in use:

    await s.open(cols, rows)
    await s.write(bytes)
    s.resize(cols, rows)
    await s.send_break()
    await s.close()

Received bytes are delivered through the ``on_data`` callback and the end of
the link through ``on_close(reason)``.  Both are called on the asyncio loop.
"""
from __future__ import annotations

import asyncio
import os
import threading
from typing import Awaitable, Callable, Optional

DataCB = Callable[[bytes], None]
CloseCB = Callable[[str], None]
# confirm(title, text) -> bool ; prompt(title, text, secret) -> str | None
ConfirmCB = Callable[[str, str], Awaitable[bool]]
PromptCB = Callable[[str, str, bool], Awaitable[Optional[str]]]


class SessionError(Exception):
    pass


class Session:
    kind = "base"

    def __init__(self, on_data: DataCB, on_close: CloseCB):
        self.on_data = on_data
        self.on_close = on_close
        self.closed = False
        self.loop: Optional[asyncio.AbstractEventLoop] = None

    @property
    def description(self) -> str:  # shown in the title bar
        return self.kind

    async def open(self, cols: int, rows: int) -> None:
        raise NotImplementedError

    async def write(self, data: bytes) -> None:
        raise NotImplementedError

    def resize(self, cols: int, rows: int) -> None:
        pass

    async def send_break(self) -> None:
        pass

    async def close(self) -> None:
        pass

    def _finish(self, reason: str) -> None:
        if not self.closed:
            self.closed = True
            self.on_close(reason)


# --------------------------------------------------------------------------
# Serial
# --------------------------------------------------------------------------

def list_serial_ports() -> list[dict]:
    """Return serial ports, preferring macOS call-out (cu.*) devices."""
    try:
        from serial.tools import list_ports
    except ImportError:
        return []
    ports = []
    for p in list_ports.comports():
        dev = p.device
        # On macOS every port shows up twice (tty.* and cu.*). cu.* is the one
        # a terminal program should open: it does not wait for carrier detect.
        if dev.startswith("/dev/tty.") and os.path.exists(dev.replace("/dev/tty.", "/dev/cu.", 1)):
            continue
        ports.append({
            "device": dev,
            "description": p.description if p.description and p.description != "n/a" else "",
            "hwid": p.hwid if p.hwid and p.hwid != "n/a" else "",
        })
    ports.sort(key=lambda d: d["device"])
    return ports


class SerialSession(Session):
    kind = "serial"

    def __init__(self, on_data, on_close, port: str, baud: int = 9600, bytesize: int = 8,
                 parity: str = "N", stopbits: float = 1, flow: str = "none",
                 char_delay_ms: int = 0, line_delay_ms: int = 0, **_):
        super().__init__(on_data, on_close)
        self.port = port
        self.baud = int(baud)
        self.bytesize = int(bytesize)
        self.parity = (parity or "N")[0].upper()
        self.stopbits = float(stopbits)
        self.flow = flow
        self.char_delay = max(0, int(char_delay_ms or 0)) / 1000
        self.line_delay = max(0, int(line_delay_ms or 0)) / 1000
        self.ser = None
        self._stop = threading.Event()
        self._wlock = asyncio.Lock()

    @property
    def description(self):
        sb = int(self.stopbits) if self.stopbits == int(self.stopbits) else self.stopbits
        return f"{os.path.basename(self.port)} {self.baud} {self.bytesize}{self.parity}{sb}"

    async def open(self, cols, rows):
        import serial
        self.loop = asyncio.get_running_loop()
        stop = {1: serial.STOPBITS_ONE, 1.5: serial.STOPBITS_ONE_POINT_FIVE,
                2: serial.STOPBITS_TWO}.get(self.stopbits, serial.STOPBITS_ONE)

        def _open():
            kw = dict(port=self.port, baudrate=self.baud, bytesize=self.bytesize,
                      parity=self.parity, stopbits=stop, timeout=0.05,
                      xonxoff=self.flow == "xonxoff", rtscts=self.flow == "rtscts",
                      dsrdtr=self.flow == "dsrdtr")
            if os.name == "posix":
                kw["exclusive"] = True
            return serial.Serial(**kw)

        try:
            self.ser = await self.loop.run_in_executor(None, _open)
        except Exception as e:  # serial.SerialException, OSError, ValueError
            raise SessionError(f"Cannot open {self.port}: {e}") from e
        threading.Thread(target=self._reader, name="serial-reader", daemon=True).start()

    def _reader(self):
        ser = self.ser
        while not self._stop.is_set():
            try:
                n = ser.in_waiting
                data = ser.read(n or 1)
            except Exception as e:
                if not self._stop.is_set():
                    self.loop.call_soon_threadsafe(self._finish, f"Serial port error: {e}")
                return
            if data:
                self.loop.call_soon_threadsafe(self._deliver, data)

    def _deliver(self, data):
        if not self.closed:
            self.on_data(data)

    async def write(self, data: bytes):
        if not self.ser or self.closed:
            return
        async with self._wlock:
            if not self.char_delay and not self.line_delay:
                await self.loop.run_in_executor(None, self.ser.write, data)
                return
            for b in data:
                await self.loop.run_in_executor(None, self.ser.write, bytes([b]))
                if b in (0x0D, 0x0A) and self.line_delay:
                    await asyncio.sleep(self.line_delay)
                elif self.char_delay:
                    await asyncio.sleep(self.char_delay)

    async def send_break(self):
        if self.ser:
            await self.loop.run_in_executor(None, self.ser.send_break, 0.3)

    def apply(self, baud=None, bytesize=None, parity=None, stopbits=None, flow=None,
              char_delay_ms=None, line_delay_ms=None, **_):
        """Change line settings on an open port (Setup > Serial port while connected)."""
        import serial
        if baud is not None:
            self.baud = int(baud)
        if bytesize is not None:
            self.bytesize = int(bytesize)
        if parity is not None:
            self.parity = parity[0].upper()
        if stopbits is not None:
            self.stopbits = float(stopbits)
        if flow is not None:
            self.flow = flow
        if char_delay_ms is not None:
            self.char_delay = max(0, int(char_delay_ms)) / 1000
        if line_delay_ms is not None:
            self.line_delay = max(0, int(line_delay_ms)) / 1000
        if self.ser:
            self.ser.apply_settings({
                "baudrate": self.baud, "bytesize": self.bytesize, "parity": self.parity,
                "stopbits": {1: serial.STOPBITS_ONE, 1.5: serial.STOPBITS_ONE_POINT_FIVE,
                             2: serial.STOPBITS_TWO}.get(self.stopbits, serial.STOPBITS_ONE),
                "xonxoff": self.flow == "xonxoff", "rtscts": self.flow == "rtscts",
                "dsrdtr": self.flow == "dsrdtr",
            })

    async def close(self):
        self._stop.set()
        if self.ser:
            ser, self.ser = self.ser, None
            try:
                await asyncio.get_running_loop().run_in_executor(None, ser.close)
            except Exception:
                pass
        self._finish("Disconnected")


# --------------------------------------------------------------------------
# Telnet / raw TCP
# --------------------------------------------------------------------------

IAC, DONT, DO, WONT, WILL, SB, SE = 255, 254, 253, 252, 251, 250, 240
NOP, GA, BRK = 241, 249, 243
OPT_BINARY, OPT_ECHO, OPT_SGA, OPT_TTYPE, OPT_NAWS = 0, 1, 3, 24, 31


class TelnetSession(Session):
    kind = "telnet"

    def __init__(self, on_data, on_close, host: str, port: int = 23, raw: bool = False,
                 term_type: str = "XTERM", **_):
        super().__init__(on_data, on_close)
        self.host = host
        self.port = int(port)
        self.raw = raw
        self.term_type = term_type
        if raw:
            self.kind = "tcp"
        self.reader = self.writer = None
        self.cols, self.rows = 80, 24
        self._state = 0  # parser state
        self._cmd = 0
        self._sb = bytearray()
        self._naws = False
        self._remote_binary = False
        self.remote_echo = False
        self._task = None

    @property
    def description(self):
        return f"{self.host}:{self.port} ({'TCP' if self.raw else 'Telnet'})"

    async def open(self, cols, rows):
        self.cols, self.rows = cols, rows
        self.loop = asyncio.get_running_loop()
        try:
            self.reader, self.writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port), timeout=15)
        except asyncio.TimeoutError:
            raise SessionError(f"Connection to {self.host}:{self.port} timed out")
        except OSError as e:
            raise SessionError(f"Cannot connect to {self.host}:{self.port}: {e.strerror or e}")
        self._task = asyncio.create_task(self._read_loop())

    async def _read_loop(self):
        reason = "Connection closed by remote host"
        try:
            while True:
                chunk = await self.reader.read(65536)
                if not chunk:
                    break
                data = chunk if self.raw else self._parse(chunk)
                if data and not self.closed:
                    self.on_data(data)
        except (ConnectionError, OSError) as e:
            reason = f"Connection lost: {e}"
        except asyncio.CancelledError:
            return
        self._finish(reason)

    # -- telnet protocol ------------------------------------------------------
    def _send_raw(self, b: bytes):
        if self.writer and not self.writer.is_closing():
            self.writer.write(b)

    def _naws_bytes(self):
        payload = bytes([(self.cols >> 8) & 255, self.cols & 255, (self.rows >> 8) & 255, self.rows & 255])
        payload = payload.replace(b"\xff", b"\xff\xff")
        return bytes([IAC, SB, OPT_NAWS]) + payload + bytes([IAC, SE])

    def _negotiate(self, cmd, opt):
        if cmd == DO:
            if opt in (OPT_TTYPE, OPT_SGA, OPT_BINARY):
                self._send_raw(bytes([IAC, WILL, opt]))
            elif opt == OPT_NAWS:
                self._naws = True
                self._send_raw(bytes([IAC, WILL, opt]) + self._naws_bytes())
            else:
                self._send_raw(bytes([IAC, WONT, opt]))
        elif cmd == DONT:
            if opt == OPT_NAWS:
                self._naws = False
            self._send_raw(bytes([IAC, WONT, opt]))
        elif cmd == WILL:
            if opt in (OPT_ECHO, OPT_SGA, OPT_BINARY):
                if opt == OPT_ECHO:
                    self.remote_echo = True
                if opt == OPT_BINARY:
                    self._remote_binary = True
                self._send_raw(bytes([IAC, DO, opt]))
            else:
                self._send_raw(bytes([IAC, DONT, opt]))
        elif cmd == WONT:
            if opt == OPT_ECHO:
                self.remote_echo = False
            self._send_raw(bytes([IAC, DONT, opt]))

    def _subneg(self, sb: bytes):
        if len(sb) >= 2 and sb[0] == OPT_TTYPE and sb[1] == 1:  # SEND
            self._send_raw(bytes([IAC, SB, OPT_TTYPE, 0]) + self.term_type.encode() + bytes([IAC, SE]))

    def _parse(self, chunk: bytes) -> bytes:
        out = bytearray()
        for b in chunk:
            st = self._state
            if st == 0:
                if b == IAC:
                    self._state = 1
                elif b == 0 and out[-1:] == b"\r":
                    pass  # CR NUL -> CR
                else:
                    out.append(b)
            elif st == 1:  # after IAC
                if b == IAC:
                    out.append(255)
                    self._state = 0
                elif b in (DO, DONT, WILL, WONT):
                    self._cmd = b
                    self._state = 2
                elif b == SB:
                    self._sb.clear()
                    self._state = 3
                else:
                    self._state = 0  # NOP, GA, etc.
            elif st == 2:
                self._negotiate(self._cmd, b)
                self._state = 0
            elif st == 3:  # inside SB
                if b == IAC:
                    self._state = 4
                else:
                    self._sb.append(b)
            elif st == 4:
                if b == SE:
                    self._subneg(bytes(self._sb))
                    self._state = 0
                else:
                    self._sb.append(b)
                    self._state = 3
        return bytes(out)

    async def write(self, data: bytes):
        if not self.writer or self.closed:
            return
        if not self.raw:
            data = data.replace(b"\xff", b"\xff\xff")
            if not self._remote_binary:
                # NVT: a bare CR must be sent as CR NUL
                out = bytearray()
                n = len(data)
                for i, b in enumerate(data):
                    out.append(b)
                    if b == 0x0D and (i + 1 >= n or data[i + 1] != 0x0A):
                        out.append(0)
                data = bytes(out)
        self.writer.write(data)
        try:
            await self.writer.drain()
        except (ConnectionError, OSError):
            pass

    def resize(self, cols, rows):
        self.cols, self.rows = cols, rows
        if not self.raw and self._naws:
            self._send_raw(self._naws_bytes())

    async def send_break(self):
        if not self.raw:
            self._send_raw(bytes([IAC, BRK]))

    async def close(self):
        if self._task:
            self._task.cancel()
        if self.writer:
            try:
                self.writer.close()
            except Exception:
                pass
        self._finish("Disconnected")


# --------------------------------------------------------------------------
# SSH
# --------------------------------------------------------------------------

def _known_hosts_path() -> str:
    return os.path.expanduser("~/.ssh/known_hosts")


class SSHSession(Session):
    kind = "ssh"

    def __init__(self, on_data, on_close, host: str, port: int = 22, user: str = "",
                 password: str = "", keyfile: str = "", passphrase: str = "",
                 auth: str = "auto", keepalive: int = 30,
                 confirm: Optional[ConfirmCB] = None, prompt: Optional[PromptCB] = None,
                 term_type: str = "xterm-256color", **_):
        super().__init__(on_data, on_close)
        self.host = host
        self.port = int(port or 22)
        self.user = user or os.environ.get("USER", "")
        self.password = password or ""
        self.keyfile = os.path.expanduser(keyfile) if keyfile else ""
        self.passphrase = passphrase or None
        self.auth = auth
        self.keepalive = int(keepalive or 0)
        self.confirm = confirm
        self.prompt = prompt
        self.term_type = term_type
        self.conn = None
        self.proc = None
        self._task = None

    @property
    def description(self):
        port = "" if self.port == 22 else f":{self.port}"
        return f"{self.user}@{self.host}{port} (SSH)"

    async def _check_host_key(self):
        """Tera Term-style host key check: ask the first time, refuse on a change."""
        import asyncssh
        path = _known_hosts_path()
        pattern = self.host if self.port == 22 else f"[{self.host}]:{self.port}"
        try:
            key = await asyncio.wait_for(asyncssh.get_server_host_key(self.host, self.port), 15)
        except asyncio.TimeoutError:
            raise SessionError(f"Connection to {self.host}:{self.port} timed out")
        except (OSError, asyncssh.Error) as e:
            raise SessionError(f"Cannot connect to {self.host}:{self.port}: {e}")
        if key is None:
            raise SessionError("The server did not present a host key")
        fp = key.get_fingerprint("sha256")
        known = []
        if os.path.exists(path):
            try:
                kh = asyncssh.read_known_hosts(path)
                known = kh.match(self.host, "", self.port)[0]
            except Exception:
                known = []
        if known:
            if any(k.public_data == key.public_data for k in known):
                return
            raise SessionError(
                "WARNING: the host key for this server has CHANGED.\r\n"
                "This could mean someone is intercepting the connection.\r\n"
                f"New fingerprint: {fp}\r\n"
                f"If the change is expected, remove the old entry for {pattern} from {path} and connect again.")
        text = (f"The server {self.host} (port {self.port}) is not in your known hosts list.\n\n"
                f"Key type: {key.get_algorithm()}\nFingerprint: {fp}\n\n"
                "Continue connecting and add this key to ~/.ssh/known_hosts?")
        ok = await self.confirm("Security warning", text) if self.confirm else False
        if not ok:
            raise SessionError("Host key not accepted. Connection cancelled.")
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        with open(path, "a") as f:
            f.write(f"{pattern} {key.export_public_key('openssh').decode().strip()}\n")

    async def open(self, cols, rows):
        import asyncssh
        self.loop = asyncio.get_running_loop()
        await self._check_host_key()

        session = self

        class Client(asyncssh.SSHClient):
            pw_tries = 0

            def password_auth_requested(self):
                return session._ask_password(self)

            def kbdint_auth_requested(self):
                return ""

            def kbdint_challenge_received(self, name, instructions, lang, prompts):
                return session._kbdint(self, name, instructions, prompts)

        opts = dict(username=self.user, port=self.port, known_hosts=_known_hosts_path(),
                    client_factory=Client, keepalive_interval=self.keepalive or 0,
                    password=None)
        if self.keyfile:
            try:
                opts["client_keys"] = [asyncssh.read_private_key(self.keyfile, self.passphrase)]
            except Exception as e:
                raise SessionError(f"Cannot load key file {self.keyfile}: {e}")
        if self.auth == "password":
            opts["client_keys"] = []
            opts["agent_path"] = None
        elif self.auth == "publickey":
            opts["preferred_auth"] = "publickey"
        try:
            self.conn = await asyncio.wait_for(asyncssh.connect(self.host, **opts), 60)
        except asyncio.TimeoutError:
            raise SessionError("SSH connection timed out")
        except asyncssh.PermissionDenied:
            raise SessionError("Authentication failed")
        except (OSError, asyncssh.Error) as e:
            raise SessionError(f"SSH error: {e}")
        try:
            self.proc = await self.conn.create_process(
                term_type=self.term_type, term_size=(cols, rows), encoding=None,
                stderr=asyncssh.STDOUT)
        except (OSError, asyncssh.Error) as e:
            self.conn.close()
            raise SessionError(f"Could not open a shell: {e}")
        self._task = asyncio.create_task(self._read_loop())

    async def _ask_password(self, client):
        client.pw_tries += 1
        if client.pw_tries == 1 and self.password:
            return self.password
        if client.pw_tries > 3 or not self.prompt:
            return None
        title = "SSH Authentication"
        msg = f"Password for {self.user}@{self.host}:"
        if client.pw_tries > 1 or self.password:
            msg = "Authentication failed. Try again.\n" + msg
        pw = await self.prompt(title, msg, True)
        return pw  # None aborts password auth

    async def _kbdint(self, client, name, instructions, prompts):
        answers = []
        for text, echo in prompts:
            if not echo and self.password and "password" in text.lower() and not getattr(client, "_kb_used", False):
                client._kb_used = True
                answers.append(self.password)
                continue
            if not self.prompt:
                return None
            msg = "\n".join(x for x in (instructions, text) if x)
            if not echo and getattr(client, "_kb_used", False):
                msg = "Authentication failed. Try again.\n" + msg
            ans = await self.prompt(name or "SSH Authentication", msg, not echo)
            if ans is None:
                return None
            answers.append(ans)
        return answers

    async def _read_loop(self):
        reason = "Connection closed"
        try:
            while True:
                data = await self.proc.stdout.read(65536)
                if not data:
                    break
                if not self.closed:
                    self.on_data(data)
        except asyncio.CancelledError:
            return
        except Exception as e:
            reason = f"Connection lost: {e}"
        if self.conn:
            self.conn.close()
        self._finish(reason)

    async def write(self, data: bytes):
        if self.proc and not self.closed:
            try:
                self.proc.stdin.write(data)
            except Exception:
                pass

    def resize(self, cols, rows):
        if self.proc and not self.closed:
            try:
                self.proc.change_terminal_size(cols, rows)
            except Exception:
                pass

    async def send_break(self):
        if self.proc:
            try:
                self.proc.channel.send_break(300)
            except Exception:
                pass

    async def close(self):
        if self._task:
            self._task.cancel()
        if self.conn:
            self.conn.close()
        self._finish("Disconnected")
