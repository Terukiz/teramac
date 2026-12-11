import asyncio
import os
import tty

import asyncssh
import pytest

from teramac.sessions import SerialSession, SSHSession, SessionError, TelnetSession


# ---------------------------------------------------------------- helpers
class Collector:
    def __init__(self):
        self.data = b""
        self.closed = None
        self.ev = asyncio.Event()

    def on_data(self, d):
        self.data += d
        self.ev.set()

    def on_close(self, r):
        self.closed = r
        self.ev.set()

    async def until(self, needle: bytes, t=5):
        end = asyncio.get_running_loop().time() + t
        while needle not in self.data:
            self.ev.clear()
            left = end - asyncio.get_running_loop().time()
            if left <= 0:
                raise AssertionError(f"timeout waiting for {needle!r}; got {self.data!r}")
            try:
                await asyncio.wait_for(self.ev.wait(), left)
            except asyncio.TimeoutError:
                pass


# ---------------------------------------------------------------- telnet
async def telnet_server(received: list):
    async def handle(reader, writer):
        # IAC DO NAWS, IAC DO TTYPE, IAC WILL ECHO, IAC WILL SGA
        writer.write(bytes([255, 253, 31, 255, 253, 24, 255, 251, 1, 255, 251, 3]))
        writer.write(bytes([255, 250, 24, 1, 255, 240]))  # TTYPE SEND
        writer.write(b"Welcome\r\nlogin: ")
        await writer.drain()
        while True:
            d = await reader.read(1024)
            if not d:
                break
            received.append(d)
            if b"bob" in d:
                writer.write(b"bob\r\nHello bob, data \xff\xff ok\r\n$ ")
                await writer.drain()
        writer.close()
    return await asyncio.start_server(handle, "127.0.0.1", 0)


def test_telnet_negotiation_and_data():
    async def go():
        rec = []
        srv = await telnet_server(rec)
        port = srv.sockets[0].getsockname()[1]
        c = Collector()
        s = TelnetSession(c.on_data, c.on_close, "127.0.0.1", port)
        await s.open(100, 30)
        await c.until(b"login: ")
        assert b"\xff" not in c.data.split(b"login")[0]  # negotiation stripped
        await s.write(b"bob\r")
        await c.until(b"$ ")
        assert b"data \xff ok" in c.data  # escaped IAC IAC -> one 0xff
        allrx = b"".join(rec)
        assert bytes([255, 251, 31, 255, 250, 31, 0, 100, 0, 30, 255, 240]) in allrx  # WILL NAWS + size
        assert b"XTERM" in allrx  # terminal type answered
        assert b"bob\r\x00" in allrx  # bare CR sent as CR NUL
        assert s.remote_echo
        s.resize(120, 40)
        await asyncio.sleep(0.1)
        assert bytes([255, 250, 31, 0, 120, 0, 40, 255, 240]) in b"".join(rec)
        await s.close()
        srv.close()
    asyncio.run(go())


def test_telnet_refused():
    async def go():
        c = Collector()
        s = TelnetSession(c.on_data, c.on_close, "127.0.0.1", 1)
        with pytest.raises(SessionError):
            await s.open(80, 24)
    asyncio.run(go())


# ---------------------------------------------------------------- ssh
class PwServer(asyncssh.SSHServer):
    def begin_auth(self, username):
        return True

    def password_auth_supported(self):
        return True

    def validate_password(self, username, password):
        return username == "tester" and password == "s3cret"


async def shell(process):
    w, h, *_ = process.term_size
    process.stdout.write(f"term={process.term_type} size={w}x{h}\r\n$ ")
    try:
        async for line in process.stdin:
            line = line.rstrip("\r\n")
            if line == "exit":
                break
            process.stdout.write(f"you said {line}\r\n$ ")
    except asyncssh.BreakReceived:
        pass
    process.exit(0)


async def ssh_server():
    key = asyncssh.generate_private_key("ssh-ed25519")
    srv = await asyncssh.create_server(PwServer, "127.0.0.1", 0, server_host_keys=[key],
                                       process_factory=shell, line_editor=True)
    return srv, srv.sockets[0].getsockname()[1], key


def test_ssh_hostkey_password_prompt_and_shell(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))

    async def go():
        srv, port, key = await ssh_server()
        confirms, prompts = [], []

        async def confirm(title, text):
            confirms.append(text)
            return True

        async def prompt(title, text, secret):
            prompts.append(text)
            return "s3cret"

        c = Collector()
        s = SSHSession(c.on_data, c.on_close, "127.0.0.1", port, user="tester", password="wrong",
                       confirm=confirm, prompt=prompt, auth="password")
        await s.open(90, 33)
        assert len(confirms) == 1 and "SHA256:" in confirms[0]
        assert prompts and "failed" in prompts[0]  # wrong password -> asked again
        await c.until(b"size=90x33")
        await s.write(b"hello\r")
        await c.until(b"you said hello")
        await s.close()

        # second time: key is known, no confirmation
        confirms.clear()
        c2 = Collector()
        s2 = SSHSession(c2.on_data, c2.on_close, "127.0.0.1", port, user="tester", password="s3cret",
                        confirm=confirm, prompt=prompt, auth="password")
        await s2.open(80, 24)
        assert confirms == []
        await s2.write(b"exit\r")
        await asyncio.sleep(0.5)
        assert c2.closed
        srv.close()

        # changed host key -> refused
        srv2 = await asyncssh.create_server(PwServer, "127.0.0.1", port,
                                            server_host_keys=[asyncssh.generate_private_key("ssh-ed25519")],
                                            process_factory=shell)
        s3 = SSHSession(Collector().on_data, lambda r: None, "127.0.0.1", port, user="tester",
                        password="s3cret", confirm=confirm, prompt=prompt)
        with pytest.raises(SessionError) as e:
            await s3.open(80, 24)
        assert "CHANGED" in str(e.value)
        srv2.close()
    asyncio.run(go())


def test_ssh_rejected_hostkey(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))

    async def go():
        srv, port, _ = await ssh_server()

        async def no(title, text):
            return False
        s = SSHSession(lambda d: None, lambda r: None, "127.0.0.1", port, user="tester",
                       password="s3cret", confirm=no)
        with pytest.raises(SessionError) as e:
            await s.open(80, 24)
        assert "not accepted" in str(e.value)
        srv.close()
    asyncio.run(go())


# ---------------------------------------------------------------- serial (pseudo terminal)
def test_serial_via_pty():
    async def go():
        master, slave = os.openpty()
        tty.setraw(master)
        tty.setraw(slave)
        name = os.ttyname(slave)
        c = Collector()
        s = SerialSession(c.on_data, c.on_close, port=name, baud=115200, bytesize=8, parity="N",
                          stopbits=1, flow="none", line_delay_ms=5)
        await s.open(80, 24)
        assert "115200 8N1" in s.description
        os.write(master, b"U-Boot 2024.01\r\n=> ")
        await c.until(b"=> ")
        await s.write(b"printenv\r")
        await asyncio.sleep(0.2)
        got = os.read(master, 100)
        assert got == b"printenv\r"
        s.apply(baud=9600)
        assert s.ser.baudrate == 9600
        await s.close()
        os.close(master)
        os.close(slave)
    asyncio.run(go())
