import asyncio
import os

import pytest

from teramac.ttl import Interpreter, MacroError, MacroHost, compile_program, parse_connect_spec


class FakeHost(MacroHost):
    def __init__(self, replies=None):
        self.sent = b""
        self.shown = ""
        self.dialogs = []
        self.replies = list(replies or [])
        self.connected = False
        self.logs = []

    async def connect(self, spec):
        self.spec = spec
        self.connected = True

    async def disconnect(self):
        self.connected = False

    def is_connected(self):
        return self.connected

    async def send_bytes(self, data):
        self.sent += data

    def display(self, text):
        self.shown += text

    async def dialog(self, kind, title, text, default=""):
        self.dialogs.append((kind, title, text))
        return self.replies.pop(0) if self.replies else None

    def log_open(self, *a):
        self.logs.append(("open",) + a)
        return True

    def log_close(self):
        self.logs.append(("close",))


def run(src, host=None, feed=None, params=None):
    host = host or FakeHost()
    m = Interpreter(host, src, "<test>", params=params)

    async def go():
        t = asyncio.create_task(m.run())
        if feed:
            for delay, text in feed:
                await asyncio.sleep(delay)
                m.feed(text)
        await asyncio.wait_for(t, 5)

    asyncio.run(go())
    return m, host


def test_vars_and_expressions():
    m, _ = run("""
a = 3
b = a * 4 + 2 ; comment
c = (a + 1) * 2
d = 17 % 5
e = -7 / 2
f = a > 2 && b = 14
g = $ff and 15
s = 'ab'#65'c'#13#10
""")
    v = m.vars
    assert (v["a"], v["b"], v["c"], v["d"], v["e"], v["f"], v["g"]) == (3, 14, 8, 2, -3, 1, 15)
    assert v["s"] == "abAc\r\n"


def test_if_blocks_and_one_line_if():
    m, _ = run("""
x = 5
if x < 3 then
  r = 'small'
elseif x < 10 then
  r = 'medium'
else
  r = 'large'
endif
if x = 5 y = 1
if x <> 5 y = 2
""")
    assert m.vars["r"] == "medium" and m.vars["y"] == 1


def test_loops():
    m, _ = run("""
total = 0
for i 1 10
  total = total + i
next
down = ''
for i 3 1
  int2str s i
  strconcat down s
next
n = 0
while n < 5
  n = n + 1
  if n = 2 continue
  if n = 4 break
endwhile
k = 0
do
  k = k + 1
loop while k < 3
u = 0
until u >= 4
  u = u + 2
enduntil
""")
    assert m.vars["total"] == 55
    assert m.vars["down"] == "321"
    assert m.vars["n"] == 4
    assert m.vars["k"] == 3
    assert m.vars["u"] == 4


def test_goto_call_return():
    m, _ = run("""
count = 0
:again
count = count + 1
if count < 3 goto again
call sub
end
:sub
done = 1
return
""")
    assert m.vars["count"] == 3 and m.vars["done"] == 1


def test_send_wait_and_result():
    src = """
timeout = 2
sendln 'hello'
wait 'login:' 'Password:'
r1 = result
waitln 'ready'
line = inputstr
waitregex 'ver ([0-9]+)\\.([0-9]+)'
major = groupmatchstr1
timeout = 0
mtimeout = 200
wait 'never'
r2 = result
"""
    m, h = run(src, feed=[(0.05, "junk\r\nPassword: "), (0.05, "x\r\nsys ready now\r\n"),
                          (0.05, "fw ver 12.7 ok\r\n")])
    assert h.sent == b"hello\r"
    assert m.vars["r1"] == 2
    assert m.vars["line"] == "sys ready now"
    assert m.vars["major"] == "12"
    assert m.vars["r2"] == 0


def test_string_commands():
    m, _ = run("""
s = 'Hello World'
strlen s
n = result
strscan s 'World'
p = result
strcopy s 1 5 head
toupper up s
strreplace s 1 'World' 'Mac'
str2int v '42'
sprintf2 out '%05d-%s-%x' 42 'ab' 255
sprintf 'n=%d' 7
fmt = inputstr
strsplit 'a,b,c' ','
second = groupmatchstr2
strtrim t
""".replace("strtrim t", "t = '  pad  '\nstrtrim t ' '"))
    v = m.vars
    assert v["n"] == 11 and v["p"] == 7 and v["head"] == "Hello"
    assert v["up"] == "HELLO WORLD" and v["s"] == "Hello Mac" and v["v"] == 42
    assert v["out"] == "00042-ab-ff" and v["fmt"] == "n=7"
    assert v["second"] == "b" and v["t"] == "pad"


def test_arrays_and_files(tmp_path):
    f = tmp_path / "out.txt"
    m, _ = run(f"""
intdim nums 3
nums[0] = 10
nums[2] = nums[0] + 5
strdim names 2
names[1] = 'bob'
fileopen fh '{f}' 0
filewriteln fh 'line one'
filewriteln fh names[1]
fileclose fh
fileopen fh '{f}' 0 1
filereadln fh a
filereadln fh b
filereadln fh c
eof = result
fileclose fh
""")
    assert m.arrays["nums"] == [10, 0, 15]
    assert (m.vars["a"], m.vars["b"], m.vars["eof"]) == ("line one", "bob", 1)


def test_dialogs_and_connect():
    h = FakeHost(replies=["typed", True])
    m, h = run("""
inputbox 'Your name?' 'Q'
name = inputstr
yesnobox 'Sure?' 'Q'
ok = result
connect 'myhost:22 /ssh /user=me'
c = result
testlink
t = result
""", host=h)
    assert m.vars["name"] == "typed" and m.vars["ok"] == 1
    assert h.spec.startswith("myhost") and m.vars["c"] == 2 and m.vars["t"] == 2


def test_params():
    m, _ = run("p = param2\nn = paramcnt", params=["first", "second"])
    assert m.vars["p"] == "first" and m.vars["n"] == 3


def test_block_comment_and_errors():
    m, _ = run("a = 1\n/* x = 2\n y = 3 */\nb = 2")
    assert "x" not in m.vars and m.vars["b"] == 2
    with pytest.raises(MacroError) as e:
        compile_program("if 1 then\nx=1\n")
    assert "not closed" in str(e.value)
    with pytest.raises(MacroError) as e:
        run("x = y + 1")
    assert "line 1" in str(e.value)
    with pytest.raises(MacroError):
        run("bogus 1 2")


def test_include(tmp_path):
    inc = tmp_path / "inc.ttl"
    inc.write_text("fromInc = 7\nexit\nnever = 1\n")
    m, _ = run(f"include '{inc}'\nafter = fromInc + 1")
    assert m.vars["after"] == 8 and "never" not in m.vars


def test_connect_spec():
    assert parse_connect_spec("10.0.0.1:22 /ssh /auth=password /user=bob /passwd=x") == {
        "kind": "ssh", "host": "10.0.0.1", "port": 22, "user": "bob", "password": "x",
        "keyfile": "", "auth": "password"}
    assert parse_connect_spec("router /telnet")["port"] == 23
    assert parse_connect_spec("router:23")["kind"] == "telnet"
    assert parse_connect_spec("box:2323 /nossh")["kind"] == "telnet"
    s = parse_connect_spec("/C=2 /BAUD=115200", ["/dev/cu.a", "/dev/cu.b"])
    assert s["port"] == "/dev/cu.b" and s["baud"] == 115200
    assert parse_connect_spec("/DEV=/dev/cu.usbserial /BAUD=9600")["port"] == "/dev/cu.usbserial"
