"""A Tera Term Language (TTL) macro interpreter.

Supports the parts of TTL that real-world macros use: variables and arrays,
expressions, if/elseif/else/endif (block and one-line), while, until, do/loop,
for/next, break/continue, goto, call/return, include, connect/disconnect,
send/sendln/wait/waitln/waitregex/recvln, logging, dialogs, string, file,
date/time and environment commands.

The interpreter talks to the terminal through a *host* object (see
``MacroHost`` below for the methods it needs).
"""
from __future__ import annotations

import asyncio
import datetime as _dt
import os
import random as _random
import re
import shlex
import subprocess
import time
import zlib
from dataclasses import dataclass, field
from typing import Any, Optional


class MacroError(Exception):
    def __init__(self, msg, line=None, file=None):
        super().__init__(msg)
        self.msg = msg
        self.line = line
        self.file = file

    def __str__(self):
        where = ""
        if self.file:
            where += os.path.basename(self.file)
        if self.line:
            where += f" line {self.line}"
        return f"{where}: {self.msg}" if where else self.msg


class MacroStop(Exception):
    pass


class MacroHost:
    """Interface the terminal provides. Every method may be overridden."""

    async def connect(self, spec: str) -> None: ...
    async def disconnect(self) -> None: ...
    def is_connected(self) -> bool: return False
    async def send_bytes(self, data: bytes) -> None: ...
    def encode(self, text: str) -> bytes: return text.encode("utf-8", "replace")
    def newline(self) -> str: return "\r"
    async def send_break(self) -> None: ...
    def display(self, text: str) -> None: ...
    async def dialog(self, kind: str, title: str, text: str, default: str = "") -> Any: ...
    def status(self, title: str, text: str) -> None: ...
    def log_open(self, path, binary, append, plain, timestamp) -> bool: return False
    def log_close(self) -> None: ...
    def log_pause(self, paused: bool) -> None: ...
    def log_write(self, text: str) -> None: ...
    def set_title(self, title: str) -> None: ...
    def get_title(self) -> str: return ""
    def set_echo(self, on: bool) -> None: ...
    def clipboard_get(self) -> str: return ""
    def clipboard_set(self, text: str) -> None: ...
    def beep(self) -> None: ...


# ---------------------------------------------------------------------------
# Lexer
# ---------------------------------------------------------------------------

@dataclass
class Tok:
    kind: str   # num, str, id, op, label
    value: Any
    col: int = 0


_OPS = ["<<<", ">>>", "<<", ">>", "<=", ">=", "<>", "!=", "==", "&&", "||",
        "+", "-", "*", "/", "%", "=", "<", ">", "(", ")", "[", "]", ",", "!", "~",
        "&", "|", "^"]
_WORD_OPS = {"and", "or", "xor", "not"}


def _strip_block_comments(src: str) -> str:
    """Remove /* ... */ comments (outside string literals), keeping line breaks."""
    out = []
    i, n = 0, len(src)
    quote = None
    in_line_comment = False
    while i < n:
        c = src[i]
        if in_line_comment:
            out.append(c)
            if c == "\n":
                in_line_comment = False
            i += 1
        elif quote:
            out.append(c)
            if c == quote or c == "\n":
                quote = None
            i += 1
        elif c in "'\"":
            quote = c
            out.append(c)
            i += 1
        elif c == ";":
            in_line_comment = True
            out.append(c)
            i += 1
        elif src.startswith("/*", i):
            j = src.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append("\n" * src.count("\n", i, j))
            i = j
        else:
            out.append(c)
            i += 1
    return "".join(out)


def tokenize(line: str, lineno: int = 0) -> list[Tok]:
    toks: list[Tok] = []
    i, n = 0, len(line)
    while i < n:
        c = line[i]
        if c in " \t\r":
            i += 1
            continue
        if c == ";":
            break
        if c in "'\"#":
            start = i
            buf = []
            any_part = False
            while i < n and line[i] in "'\"#":
                if line[i] in "'\"":
                    q = line[i]
                    j = line.find(q, i + 1)
                    if j < 0:
                        raise MacroError("Unterminated string", lineno)
                    buf.append(line[i + 1:j])
                    i = j + 1
                    any_part = True
                else:  # #nn  #$hh
                    m = re.match(r"#(\$[0-9A-Fa-f]+|\d+)", line[i:])
                    if not m:
                        break
                    v = m.group(1)
                    code = int(v[1:], 16) if v.startswith("$") else int(v)
                    buf.append(chr(code))
                    i += m.end()
                    any_part = True
            if not any_part:
                raise MacroError(f"Syntax error near '{line[i:i+10]}'", lineno)
            toks.append(Tok("str", "".join(buf), start))
            continue
        if c == ":" and not toks:
            m = re.match(r":([A-Za-z_][\w]*)", line[i:])
            if m:
                toks.append(Tok("label", m.group(1).lower(), i))
                i += m.end()
                continue
        if c == "$" and i + 1 < n and re.match(r"[0-9A-Fa-f]", line[i + 1]):
            m = re.match(r"\$([0-9A-Fa-f]+)", line[i:])
            toks.append(Tok("num", int(m.group(1), 16), i))
            i += m.end()
            continue
        if c.isdigit():
            m = re.match(r"\d+", line[i:])
            toks.append(Tok("num", int(m.group(0)), i))
            i += m.end()
            continue
        if c.isalpha() or c == "_":
            m = re.match(r"[A-Za-z_]\w*", line[i:])
            w = m.group(0)
            lw = w.lower()
            if lw in _WORD_OPS:
                toks.append(Tok("op", lw, i))
            else:
                toks.append(Tok("id", lw, i))
            i += m.end()
            continue
        for op in _OPS:
            if line.startswith(op, i):
                toks.append(Tok("op", op, i))
                i += len(op)
                break
        else:
            raise MacroError(f"Invalid character '{c}'", lineno)
    return toks


# ---------------------------------------------------------------------------
# Expression parser (precedence climbing)
# ---------------------------------------------------------------------------

# lower number = binds weaker
_BINARY = {
    "||": 1, "&&": 2,
    "=": 3, "==": 3, "<>": 3, "!=": 3,
    "<": 4, ">": 4, "<=": 4, ">=": 4,
    "or": 5, "|": 5,
    "xor": 6, "^": 6,
    "and": 7, "&": 7,
    "<<": 8, ">>": 8, ">>>": 8, "<<<": 8,
    "+": 9, "-": 9,
    "*": 10, "/": 10, "%": 10,
}


@dataclass
class Num:
    v: int


@dataclass
class Str:
    v: str


@dataclass
class Var:
    name: str


@dataclass
class Index:
    name: str
    idx: Any


@dataclass
class Unary:
    op: str
    a: Any


@dataclass
class Bin:
    op: str
    a: Any
    b: Any


class Parser:
    def __init__(self, toks: list[Tok], lineno: int):
        self.t = toks
        self.i = 0
        self.lineno = lineno

    def peek(self, k=0) -> Optional[Tok]:
        j = self.i + k
        return self.t[j] if j < len(self.t) else None

    def next(self) -> Tok:
        tok = self.peek()
        if tok is None:
            raise MacroError("Unexpected end of line", self.lineno)
        self.i += 1
        return tok

    def at_end(self):
        return self.i >= len(self.t)

    def expect_op(self, op):
        tok = self.next()
        if tok.kind != "op" or tok.value != op:
            raise MacroError(f"Expected '{op}'", self.lineno)

    def expr(self, minprec=1):
        left = self.unary()
        while True:
            tok = self.peek()
            if tok is None or tok.kind != "op" or tok.value not in _BINARY:
                return left
            prec = _BINARY[tok.value]
            if prec < minprec:
                return left
            self.i += 1
            right = self.expr(prec + 1)
            left = Bin(tok.value, left, right)

    def unary(self):
        tok = self.next()
        if tok.kind == "op" and tok.value in ("-", "+", "!", "~", "not"):
            return Unary(tok.value, self.unary())
        if tok.kind == "op" and tok.value == "(":
            e = self.expr()
            self.expect_op(")")
            return e
        if tok.kind == "num":
            return Num(tok.value)
        if tok.kind == "str":
            return Str(tok.value)
        if tok.kind == "id":
            nxt = self.peek()
            if nxt and nxt.kind == "op" and nxt.value == "[":
                self.i += 1
                idx = self.expr()
                self.expect_op("]")
                return Index(tok.value, idx)
            return Var(tok.value)
        raise MacroError(f"Syntax error near '{tok.value}'", self.lineno)

    def args(self):
        out = []
        while not self.at_end():
            tok = self.peek()
            if tok.kind == "op" and tok.value == ",":
                self.i += 1
                continue
            out.append(self.expr())
        return out


# ---------------------------------------------------------------------------
# Program structure
# ---------------------------------------------------------------------------

@dataclass
class Stmt:
    line: int
    kind: str               # cmd, assign, label, if1, if, elseif, else, endif, ...
    name: str = ""
    args: list = field(default_factory=list)
    target: Any = None      # assign target, or nested Stmt for if1
    cond: Any = None
    # links filled in by the block matcher
    nxt: int = -1           # next branch (if/elseif/else) or matching end
    end: int = -1           # endif / endwhile / next / loop index
    start: int = -1         # loop head index (for end statements and break/continue)
    loop_kind: str = ""


@dataclass
class Program:
    path: str
    stmts: list
    labels: dict


_LOOP_OPEN = {"while": "endwhile", "until": "enduntil", "do": "loop", "for": "next"}
_LOOP_CLOSE = {v: k for k, v in _LOOP_OPEN.items()}


def _parse_line(line: str, lineno: int) -> Optional[Stmt]:
    toks = tokenize(line, lineno)
    if not toks:
        return None
    first = toks[0]
    if first.kind == "label":
        return Stmt(lineno, "label", first.value)
    if first.kind != "id":
        raise MacroError(f"Syntax error near '{first.value}'", lineno)
    word = first.value
    p = Parser(toks, lineno)

    # assignment:  name = expr   or   name[expr] = expr
    if len(toks) > 1 and toks[1].kind == "op" and toks[1].value in ("=", "["):
        if toks[1].value == "=" or _is_index_assign(toks):
            target = p.unary()  # Var or Index
            p.expect_op("=")
            value = p.expr()
            if not p.at_end():
                raise MacroError("Extra text after expression", lineno)
            return Stmt(lineno, "assign", target=target, args=[value])

    p.next()
    if word in ("if", "elseif"):
        cond = p.expr()
        tail = p.t[p.i:]
        if tail and tail[-1].kind == "id" and tail[-1].value == "then" and len(tail) == 1:
            return Stmt(lineno, word, cond=cond)
        if word == "elseif":
            if not tail:
                raise MacroError("'then' expected", lineno)
            raise MacroError("'then' expected", lineno)
        if not tail:
            raise MacroError("Command expected after 'if' condition", lineno)
        # one-line if: the rest of the line is a command
        rest = line[tail[0].col:]
        inner = _parse_line(rest, lineno)
        return Stmt(lineno, "if1", cond=cond, target=inner)
    if word in ("else", "endif", "endwhile", "enduntil", "break", "continue", "return", "end", "exit"):
        if not p.at_end():
            raise MacroError(f"Extra text after '{word}'", lineno)
        return Stmt(lineno, word)
    if word in ("while", "until"):
        return Stmt(lineno, word, cond=p.expr())
    if word in ("do", "loop"):
        st = Stmt(lineno, word)
        if not p.at_end():
            mode = p.next()
            if mode.kind != "id" or mode.value not in ("while", "until"):
                raise MacroError(f"'while' or 'until' expected after '{word}'", lineno)
            st.loop_kind = mode.value
            st.cond = p.expr()
        return st
    if word == "for":
        args = p.args()
        if len(args) != 3 or not isinstance(args[0], Var):
            raise MacroError("Usage: for <var> <start> <end>", lineno)
        return Stmt(lineno, "for", args=args)
    if word == "next":
        return Stmt(lineno, "next")
    if word in ("goto", "call"):
        tok = p.next()
        if tok.kind != "id":
            raise MacroError(f"Label expected after '{word}'", lineno)
        return Stmt(lineno, word, name=tok.value)
    return Stmt(lineno, "cmd", word, p.args())


def _is_index_assign(toks):
    depth = 0
    for k in range(1, len(toks)):
        t = toks[k]
        if t.kind == "op" and t.value == "[":
            depth += 1
        elif t.kind == "op" and t.value == "]":
            depth -= 1
            if depth == 0:
                nxt = toks[k + 1] if k + 1 < len(toks) else None
                return bool(nxt and nxt.kind == "op" and nxt.value == "=")
    return False


def compile_program(src: str, path: str = "<macro>") -> Program:
    src = _strip_block_comments(src.replace("\r\n", "\n").replace("\r", "\n"))
    stmts: list[Stmt] = []
    for lineno, line in enumerate(src.split("\n"), 1):
        try:
            st = _parse_line(line, lineno)
        except MacroError as e:
            e.file = path
            raise
        if st:
            stmts.append(st)
    labels = {}
    for i, st in enumerate(stmts):
        if st.kind == "label":
            labels[st.name] = i
    _match_blocks(stmts, path)
    return Program(path, stmts, labels)


def _match_blocks(stmts, path):
    stack: list[tuple[str, int]] = []      # (kind, index)
    if_branches: dict[int, list[int]] = {}

    def err(msg, st):
        raise MacroError(msg, st.line, path)

    for i, st in enumerate(stmts):
        k = st.kind
        if k == "if":
            stack.append(("if", i))
            if_branches[i] = [i]
        elif k in ("elseif", "else"):
            if not stack or stack[-1][0] != "if":
                err(f"'{k}' without 'if'", st)
            head = stack[-1][1]
            if stmts[if_branches[head][-1]].kind == "else":
                err(f"'{k}' after 'else'", st)
            if_branches[head].append(i)
        elif k == "endif":
            if not stack or stack[-1][0] != "if":
                err("'endif' without 'if'", st)
            head = stack.pop()[1]
            br = if_branches[head] + [i]
            for a, b in zip(br, br[1:]):
                stmts[a].nxt = b
            for a in br:
                stmts[a].end = i
        elif k in _LOOP_OPEN:
            stack.append((k, i))
        elif k in _LOOP_CLOSE:
            opener = _LOOP_CLOSE[k]
            if not stack or stack[-1][0] != opener:
                err(f"'{k}' without '{opener}'", st)
            head = stack.pop()[1]
            stmts[head].end = i
            st.start = head
        elif k == "if1" and st.target.kind not in ("cmd", "assign", "goto", "call", "return",
                                                    "end", "exit", "break", "continue"):
            err(f"'{st.target.kind}' cannot follow a one-line 'if'", st)
        if k in ("break", "continue") or (k == "if1" and st.target.kind in ("break", "continue")):
            tgt = st if k in ("break", "continue") else st.target
            loops = [x for x in stack if x[0] in _LOOP_OPEN]
            if not loops:
                err(f"'{tgt.kind}' outside a loop", st)
            tgt.start = loops[-1][1]  # resolved to end after matching
    if stack:
        kind, idx = stack[-1]
        err(f"'{kind}' is not closed", stmts[idx])
    for st in stmts:
        tgt = st.target if st.kind == "if1" else st
        if tgt.kind in ("break", "continue"):
            tgt.end = stmts[tgt.start].end


# ---------------------------------------------------------------------------
# Interpreter
# ---------------------------------------------------------------------------

@dataclass
class Frame:
    prog: Program
    pc: int = 0
    kind: str = "main"   # main | include | call


def _c_format(fmt: str, args: list) -> str:
    """printf-style formatting the way TTL's sprintf does it."""
    out = []
    ai = 0
    for m in re.finditer(r"%%|%([-+ 0#]*)(\d+|\*)?(?:\.(\d+))?([diouxXcsbeEfgG])|[^%]+|%", fmt):
        s = m.group(0)
        if s == "%%":
            out.append("%")
            continue
        if not m.group(4):
            out.append(s)
            continue
        flags, width, prec, conv = m.group(1), m.group(2), m.group(3), m.group(4)
        if width == "*":
            width = str(args[ai]) if ai < len(args) else ""
            ai += 1
        a = args[ai] if ai < len(args) else (0 if conv not in "s" else "")
        ai += 1
        if conv == "b":
            body = format(int(a) & 0xFFFFFFFF, "b")
            spec = "%" + flags + (width or "") + "s"
            out.append(spec % body)
            continue
        if conv in "diouxXc":
            try:
                a = int(a) if not isinstance(a, str) or conv != "c" else a
            except ValueError:
                a = 0
            if conv in "uxXo" and isinstance(a, int) and a < 0:
                a &= 0xFFFFFFFF
            conv2 = "d" if conv in "iu" else conv
        else:
            conv2 = conv
            if conv in "eEfgG":
                try:
                    a = float(a)
                except ValueError:
                    a = 0.0
            elif conv == "s":
                a = str(a)
        spec = "%" + flags + (width or "") + (("." + prec) if prec is not None else "") + conv2
        try:
            out.append(spec % a)
        except (TypeError, ValueError):
            out.append(str(a))
    return "".join(out)


def _strftime_ttl(fmt: str, when: _dt.datetime) -> str:
    return when.strftime(fmt)


class Interpreter:
    """Runs one macro. Create, then ``await run()``; call ``stop()`` to abort."""

    MAX_BUF = 1 << 20

    def __init__(self, host: MacroHost, source: str, path: str = "<macro>",
                 params: Optional[list[str]] = None, cwd: Optional[str] = None):
        self.host = host
        self.path = path
        self.cwd = cwd or (os.path.dirname(path) if path and os.path.isabs(path) else os.path.expanduser("~"))
        self.main = compile_program(source, path)
        self.vars: dict[str, Any] = {}
        self.arrays: dict[str, list] = {}
        self.stack: list[Frame] = []
        self.for_state: dict[tuple, tuple] = {}
        self.buf = ""
        self._buf_event = asyncio.Event()
        self._stopped = False
        self.files: dict[int, Any] = {}
        self._next_handle = 1
        self.running = False
        self.current_line = 0
        params = [path] + list(params or [])
        self.vars.update({
            "result": 0, "inputstr": "", "matchstr": "", "timeout": 0, "mtimeout": 0,
            "paramcnt": len(params),
        })
        for k in range(1, 10):
            self.vars[f"groupmatchstr{k}"] = ""
            self.vars[f"param{k}"] = params[k - 1] if k - 1 < len(params) else ""
        self.arrays["params"] = list(params) + [""] * 10

    # -- receive side ------------------------------------------------------
    def feed(self, text: str):
        if not text:
            return
        self.buf += text
        if len(self.buf) > self.MAX_BUF:
            self.buf = self.buf[-self.MAX_BUF // 2:]
        self._buf_event.set()

    def flush(self):
        self.buf = ""

    def stop(self):
        self._stopped = True
        self._buf_event.set()

    # -- value helpers -----------------------------------------------------
    def err(self, msg):
        raise MacroError(msg)

    def get_var(self, name):
        if name in self.vars:
            return self.vars[name]
        if name in self.arrays:
            self.err(f"'{name}' is an array; use {name}[index]")
        self.err(f"Variable '{name}' is not defined")

    def eval(self, node):
        if isinstance(node, Num):
            return node.v
        if isinstance(node, Str):
            return node.v
        if isinstance(node, Var):
            return self.get_var(node.name)
        if isinstance(node, Index):
            arr = self.arrays.get(node.name)
            if arr is None:
                self.err(f"Array '{node.name}' is not defined")
            i = self.ival(node.idx)
            if not 0 <= i < len(arr):
                self.err(f"Index {i} out of range for '{node.name}'")
            return arr[i]
        if isinstance(node, Unary):
            v = self.eval(node.a)
            if node.op == "-":
                return -self._int(v)
            if node.op == "+":
                return self._int(v)
            if node.op == "!":
                return 0 if self._truth(v) else 1
            return ~self._int(v)  # ~ and not
        if isinstance(node, Bin):
            op = node.op
            if op == "&&":
                return 1 if self._truth(self.eval(node.a)) and self._truth(self.eval(node.b)) else 0
            if op == "||":
                return 1 if self._truth(self.eval(node.a)) or self._truth(self.eval(node.b)) else 0
            a, b = self.eval(node.a), self.eval(node.b)
            if op in ("=", "==", "<>", "!=", "<", ">", "<=", ">="):
                if isinstance(a, str) != isinstance(b, str):
                    self.err("Cannot compare a string with a number")
                r = {"=": a == b, "==": a == b, "<>": a != b, "!=": a != b,
                     "<": a < b, ">": a > b, "<=": a <= b, ">=": a >= b}[op]
                return 1 if r else 0
            if op == "+" and isinstance(a, str) and isinstance(b, str):
                return a + b
            a, b = self._int(a), self._int(b)
            if op == "+": return a + b
            if op == "-": return a - b
            if op == "*": return a * b
            if op in ("/", "%"):
                if b == 0:
                    self.err("Division by zero")
                q = abs(a) // abs(b) * (1 if (a >= 0) == (b >= 0) else -1)
                return q if op == "/" else a - q * b
            if op in ("and", "&"): return a & b
            if op in ("or", "|"): return a | b
            if op in ("xor", "^"): return a ^ b
            if op in ("<<", "<<<"): return (a << b) & 0xFFFFFFFF if b < 64 else 0
            if op == ">>": return a >> b
            if op == ">>>": return (a & 0xFFFFFFFF) >> b
        self.err("Invalid expression")

    def _int(self, v):
        if isinstance(v, str):
            self.err(f"Number expected, got string '{v[:20]}'")
        return v

    def _truth(self, v):
        return bool(v) if not isinstance(v, str) else v != ""

    def ival(self, node):
        return self._int(self.eval(node))

    def sval(self, node):
        v = self.eval(node)
        if not isinstance(v, str):
            self.err("String expected")
        return v

    def text(self, node):
        """Value as text (send/dispstr accept numbers as character codes)."""
        v = self.eval(node)
        return chr(v & 0x10FFFF) if isinstance(v, int) else v

    def set(self, target, value):
        if isinstance(target, Var):
            self.vars[target.name] = value
        elif isinstance(target, Index):
            arr = self.arrays.get(target.name)
            if arr is None:
                self.err(f"Array '{target.name}' is not defined")
            i = self.ival(target.idx)
            if not 0 <= i < len(arr):
                self.err(f"Index {i} out of range for '{target.name}'")
            arr[i] = value
        else:
            self.err("Variable expected")

    def setv(self, name, value):
        self.vars[name] = value

    def path_arg(self, p: str) -> str:
        p = os.path.expanduser(p)
        return p if os.path.isabs(p) else os.path.join(self.cwd, p)

    # -- execution ---------------------------------------------------------
    async def run(self):
        self.running = True
        self.stack = [Frame(self.main)]
        steps = 0
        try:
            while self.stack and not self._stopped:
                fr = self.stack[-1]
                if fr.pc >= len(fr.prog.stmts):
                    self.stack.pop()
                    continue
                st = fr.prog.stmts[fr.pc]
                fr.pc += 1
                self.current_line = st.line
                try:
                    await self.exec(st, fr)
                except MacroError as e:
                    if e.line is None:
                        e.line = st.line
                    if e.file is None:
                        e.file = fr.prog.path
                    raise
                except MacroStop:
                    raise
                except (OSError, ValueError, TypeError, IndexError, KeyError, re.error) as e:
                    raise MacroError(str(e), st.line, fr.prog.path)
                steps += 1
                if steps % 200 == 0:
                    await asyncio.sleep(0)
        except MacroStop:
            pass
        finally:
            self.running = False
            for f in self.files.values():
                try:
                    f.close()
                except Exception:
                    pass
            self.files.clear()

    async def exec(self, st: Stmt, fr: Frame):
        k = st.kind
        if k == "cmd":
            fn = COMMANDS.get(st.name)
            if fn is None:
                self.err(f"Unknown command '{st.name}'")
            await fn(self, st.args)
        elif k == "assign":
            self.set(st.target, self.eval(st.args[0]))
        elif k == "label":
            pass
        elif k == "if1":
            if self._truth(self.eval(st.cond)):
                await self.exec(st.target, fr)
        elif k == "if":
            if not self._truth(self.eval(st.cond)):
                self._branch(fr, st.nxt)
        elif k in ("elseif", "else"):
            fr.pc = st.end + 1   # previous branch ran: skip to after endif
        elif k == "endif":
            pass
        elif k in ("while", "until"):
            truth = self._truth(self.eval(st.cond))
            if (k == "while" and not truth) or (k == "until" and truth):
                fr.pc = st.end + 1
        elif k in ("endwhile", "enduntil"):
            fr.pc = st.start
        elif k == "do":
            if st.cond is not None:
                truth = self._truth(self.eval(st.cond))
                if (st.loop_kind == "while" and not truth) or (st.loop_kind == "until" and truth):
                    fr.pc = st.end + 1
        elif k == "loop":
            if st.cond is not None:
                truth = self._truth(self.eval(st.cond))
                if (st.loop_kind == "while" and not truth) or (st.loop_kind == "until" and truth):
                    return
            fr.pc = st.start
        elif k == "for":
            var, a, b = st.args
            start, end = self.ival(a), self.ival(b)
            self.set(var, start)
            self.for_state[(id(fr.prog), fr.pc - 1)] = (end, 1 if end >= start else -1)
        elif k == "next":
            head = fr.prog.stmts[st.start]
            end, step = self.for_state.get((id(fr.prog), st.start), (0, 1))
            var = head.args[0]
            v = self.ival(var)
            if v == end:
                return
            self.set(var, v + step)
            fr.pc = st.start + 1
        elif k == "break":
            fr.pc = st.end + 1
        elif k == "continue":
            fr.pc = st.end
        elif k == "goto":
            fr.pc = self._label(fr, st.name)
        elif k == "call":
            target = self._label(fr, st.name)
            self.stack.append(Frame(fr.prog, target, "call"))
        elif k == "return":
            if fr.kind == "call":
                self.stack.pop()
            else:
                self.err("'return' without 'call'")
        elif k == "exit":
            # leave the current include file (or the macro, at top level)
            while self.stack and self.stack[-1].kind == "call":
                self.stack.pop()
            if self.stack:
                self.stack.pop()
        elif k == "end":
            raise MacroStop()
        else:
            self.err(f"Unexpected '{k}'")

    def _branch(self, fr, idx):
        stmts = fr.prog.stmts
        while True:
            st = stmts[idx]
            if st.kind == "elseif":
                if self._truth(self.eval(st.cond)):
                    fr.pc = idx + 1
                    return
                idx = st.nxt
            else:  # else / endif
                fr.pc = idx + 1
                return

    def _label(self, fr, name):
        if name not in fr.prog.labels:
            self.err(f"Label ':{name}' not found")
        return fr.prog.labels[name] + 1

    # -- waiting -----------------------------------------------------------
    def _timeout_s(self):
        t = self.vars.get("timeout", 0)
        mt = self.vars.get("mtimeout", 0)
        t = t if isinstance(t, int) else 0
        mt = mt if isinstance(mt, int) else 0
        total = t + mt / 1000
        return total if total > 0 else None

    async def wait_for(self, check):
        """Repeatedly call check() on new data until it returns non-None or timeout."""
        timeout = self._timeout_s()
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            if self._stopped:
                raise MacroStop()
            r = check()
            if r is not None:
                return r
            self._buf_event.clear()
            remaining = None if deadline is None else deadline - time.monotonic()
            if remaining is not None and remaining <= 0:
                return None
            try:
                await asyncio.wait_for(self._buf_event.wait(), remaining)
            except asyncio.TimeoutError:
                if self._stopped:
                    raise MacroStop()
                r = check()
                return r


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

COMMANDS: dict = {}


def cmd(*names):
    def deco(fn):
        for n in names:
            COMMANDS[n] = fn
        return fn
    return deco


def need(args, n, usage):
    if len(args) < n:
        raise MacroError(f"Usage: {usage}")


# ---- communication --------------------------------------------------------

@cmd("connect")
async def c_connect(m: Interpreter, a):
    need(a, 1, "connect '<host or options>'")
    if m.host.is_connected():
        m.setv("result", 0)
        m.host.display("\r\n[Already connected]\r\n")
        return
    try:
        await m.host.connect(m.sval(a[0]))
        m.setv("result", 2)
    except MacroStop:
        raise
    except Exception as e:
        m.setv("result", 0)
        m.host.display(f"\r\n[Connect failed: {e}]\r\n")


@cmd("cygconnect")
async def c_cygconnect(m, a):
    m.err("cygconnect is not available on macOS")


@cmd("disconnect")
async def c_disconnect(m, a):
    await m.host.disconnect()


@cmd("closett")
async def c_closett(m, a):
    await m.host.disconnect()


@cmd("testlink")
async def c_testlink(m, a):
    m.setv("result", 2 if m.host.is_connected() else 1)


@cmd("send")
async def c_send(m, a):
    text = "".join(m.text(x) for x in a)
    await m.host.send_bytes(m.host.encode(text))


@cmd("sendln")
async def c_sendln(m, a):
    text = "".join(m.text(x) for x in a) + m.host.newline()
    await m.host.send_bytes(m.host.encode(text))


@cmd("sendbinary")
async def c_sendbinary(m, a):
    data = bytearray()
    for x in a:
        v = m.eval(x)
        if isinstance(v, int):
            data.append(v & 255)
        else:
            data.extend(v.encode("latin-1", "replace"))
    await m.host.send_bytes(bytes(data))


@cmd("sendtext")
async def c_sendtext(m, a):
    await c_send(m, a)


@cmd("sendkcode")
async def c_sendkcode(m, a):
    pass  # key codes are Windows specific


@cmd("sendbreak")
async def c_sendbreak(m, a):
    await m.host.send_break()


@cmd("sendfile")
async def c_sendfile(m, a):
    need(a, 1, "sendfile <filename> [<binary flag>]")
    path = m.path_arg(m.sval(a[0]))
    with open(path, "rb") as f:
        data = f.read()
    binary = m.ival(a[1]) if len(a) > 1 else 0
    if not binary:
        data = m.host.encode(data.decode("utf-8", "replace").replace("\r\n", "\r").replace("\n", "\r"))
    await m.host.send_bytes(data)
    m.setv("result", 1)


@cmd("flushrecv")
async def c_flushrecv(m, a):
    m.flush()


@cmd("wait", "waitevent")
async def c_wait(m, a):
    need(a, 1, "wait <string1> [<string2> ...]")
    targets = [m.sval(x) for x in a]

    def check():
        best = None
        for idx, s in enumerate(targets, 1):
            if not s:
                continue
            p = m.buf.find(s)
            if p >= 0 and (best is None or p < best[0]):
                best = (p, idx, s)
        if best:
            m.buf = m.buf[best[0] + len(best[2]):]
            return best[1]
        return None

    r = await m.wait_for(check)
    m.setv("result", r or 0)


def _line_bounds(buf, start, end):
    ls = max(buf.rfind("\n", 0, start), buf.rfind("\r", 0, start)) + 1
    m = re.compile(r"[\r\n]").search(buf, end)
    return ls, (m.start() if m else -1)


@cmd("waitln")
async def c_waitln(m, a):
    need(a, 1, "waitln <string1> [<string2> ...]")
    targets = [m.sval(x) for x in a]

    def check():
        best = None
        for idx, s in enumerate(targets, 1):
            p = m.buf.find(s)
            if p >= 0 and (best is None or p < best[0]):
                best = (p, idx, s)
        if not best:
            return None
        ls, le = _line_bounds(m.buf, best[0], best[0] + len(best[2]))
        if le < 0:
            return None
        line = m.buf[ls:le]
        rest = m.buf[le:]
        rest = rest[2:] if rest.startswith("\r\n") else rest[1:]
        m.buf = rest
        m.setv("inputstr", line)
        return best[1]

    r = await m.wait_for(check)
    m.setv("result", r or 0)


@cmd("recvln")
async def c_recvln(m, a):
    def check():
        mm = re.search(r"\r\n|\r|\n", m.buf)
        if not mm:
            return None
        m.setv("inputstr", m.buf[:mm.start()])
        m.buf = m.buf[mm.end():]
        return 1
    r = await m.wait_for(check)
    m.setv("result", r or 0)


def _set_groups(m, mo):
    for k in range(1, 10):
        g = mo.group(k) if mo and k <= (mo.re.groups or 0) else None
        m.setv(f"groupmatchstr{k}", g or "")


@cmd("waitregex")
async def c_waitregex(m, a):
    need(a, 1, "waitregex <regex1> [<regex2> ...]")
    pats = [re.compile(m.sval(x)) for x in a]

    def check():
        best = None
        for idx, rx in enumerate(pats, 1):
            mo = rx.search(m.buf)
            if mo and (best is None or mo.start() < best[0].start()):
                best = (mo, idx)
        if not best:
            return None
        mo, idx = best
        ls, le = _line_bounds(m.buf, mo.start(), mo.end())
        m.setv("inputstr", m.buf[ls:le] if le >= 0 else m.buf[ls:])
        m.setv("matchstr", mo.group(0))
        _set_groups(m, mo)
        m.buf = m.buf[mo.end():]
        return idx

    r = await m.wait_for(check)
    m.setv("result", r or 0)


@cmd("waitrecv")
async def c_waitrecv(m, a):
    need(a, 3, "waitrecv <substring> <len> <pos>")
    sub, ln, pos = m.sval(a[0]), m.ival(a[1]), m.ival(a[2])

    def check():
        p = m.buf.find(sub)
        if p < 0:
            return None
        start = p - (pos - 1)
        if start < 0 or start + ln > len(m.buf):
            return None if start + ln > len(m.buf) else 0
        m.setv("inputstr", m.buf[start:start + ln])
        m.buf = m.buf[start + ln:]
        return 1
    r = await m.wait_for(check)
    m.setv("result", r or 0)


@cmd("waitn")
async def c_waitn(m, a):
    need(a, 1, "waitn <length>")
    n = m.ival(a[0])

    def check():
        if len(m.buf) < n:
            return None
        m.setv("inputstr", m.buf[:n])
        m.buf = m.buf[n:]
        return 1
    r = await m.wait_for(check)
    m.setv("result", r or 0)


@cmd("setecho")
async def c_setecho(m, a):
    m.host.set_echo(bool(m.ival(a[0])) if a else True)


@cmd("settitle")
async def c_settitle(m, a):
    m.host.set_title(m.sval(a[0]) if a else "")


@cmd("gettitle")
async def c_gettitle(m, a):
    need(a, 1, "gettitle <strvar>")
    m.set(a[0], m.host.get_title())


@cmd("dispstr")
async def c_dispstr(m, a):
    m.host.display("".join(m.text(x) for x in a))


@cmd("beep")
async def c_beep(m, a):
    m.host.beep()


# Commands that only make sense on Windows/Tera Term's GUI: accepted, ignored.
for _n in ("setsync", "setdebug", "showtt", "enablekeyb", "bringupbox", "setdlgpos",
           "restoresetup", "savesetup", "loadkeymap", "callmenu", "scprecv", "scpsend",
           "kmtrecv", "kmtsend", "xmodemrecv", "xmodemsend", "zmodemrecv", "zmodemsend",
           "setspeed", "setrts", "setdtr", "show", "clearscreen", "setbaud", "setflowctrl",
           "setmulticastname", "setfileattr", "sendkcode", "sendmulticast", "setwait"):
    COMMANDS.setdefault(_n, None)


async def _ignored(m, a):
    pass


for _n, _v in list(COMMANDS.items()):
    if _v is None:
        COMMANDS[_n] = _ignored


@cmd("clearscreen")
async def c_clearscreen(m, a):
    m.host.display("\x1b[2J\x1b[H")


@cmd("setbaud", "setspeed")
async def c_setbaud(m, a):
    need(a, 1, "setbaud <rate>")
    fn = getattr(m.host, "set_serial", None)
    if fn:
        fn(baud=m.ival(a[0]))


@cmd("setflowctrl")
async def c_setflowctrl(m, a):
    need(a, 1, "setflowctrl <1=xon/xoff 2=rts/cts 3=none>")
    fn = getattr(m.host, "set_serial", None)
    if fn:
        fn(flow={1: "xonxoff", 2: "rtscts", 3: "none", 4: "dsrdtr"}.get(m.ival(a[0]), "none"))


# ---- pauses ---------------------------------------------------------------

async def _sleep(m, seconds):
    end = time.monotonic() + seconds
    while True:
        if m._stopped:
            raise MacroStop()
        left = end - time.monotonic()
        if left <= 0:
            return
        await asyncio.sleep(min(left, 0.1))


@cmd("pause")
async def c_pause(m, a):
    await _sleep(m, m.ival(a[0]) if a else 1)


@cmd("mpause")
async def c_mpause(m, a):
    await _sleep(m, (m.ival(a[0]) if a else 0) / 1000)


# ---- dialogs --------------------------------------------------------------

@cmd("messagebox")
async def c_messagebox(m, a):
    need(a, 1, "messagebox <message> <title>")
    await m.host.dialog("message", m.sval(a[1]) if len(a) > 1 else "MACRO", m.text(a[0]))


@cmd("inputbox", "passwordbox")
async def c_inputbox(m, a, _kind="input"):
    need(a, 2, "inputbox <message> <title> [<default>]")
    v = await m.host.dialog(_kind, m.sval(a[1]), m.sval(a[0]),
                            m.sval(a[2]) if len(a) > 2 and _kind == "input" else "")
    m.setv("inputstr", v or "")
    m.setv("result", 0 if v is None else 1)


async def c_passwordbox(m, a):
    await c_inputbox(m, a, "password")
COMMANDS["passwordbox"] = c_passwordbox


@cmd("yesnobox")
async def c_yesnobox(m, a):
    need(a, 2, "yesnobox <message> <title>")
    v = await m.host.dialog("yesno", m.sval(a[1]), m.sval(a[0]))
    m.setv("result", 1 if v else 0)


@cmd("statusbox")
async def c_statusbox(m, a):
    need(a, 2, "statusbox <message> <title>")
    m.host.status(m.sval(a[1]), m.sval(a[0]))


@cmd("closesbox")
async def c_closesbox(m, a):
    m.host.status("", "")


@cmd("listbox")
async def c_listbox(m, a):
    need(a, 3, "listbox <message> <title> <string array>")
    arr_node = a[2]
    if not isinstance(arr_node, Var) or arr_node.name not in m.arrays:
        m.err("listbox needs a string array")
    items = [x for x in m.arrays[arr_node.name] if isinstance(x, str)]
    v = await m.host.dialog("list", m.sval(a[1]), m.sval(a[0]), items)
    m.setv("result", -1 if v is None else int(v))


# ---- logging --------------------------------------------------------------

@cmd("logopen")
async def c_logopen(m, a):
    need(a, 1, "logopen <filename> <binary flag> <append flag> [<plain text flag> [<timestamp flag>]]")
    f = lambda i: m.ival(a[i]) if len(a) > i else 0
    ok = m.host.log_open(m.path_arg(m.sval(a[0])), bool(f(1)), bool(f(2)),
                         bool(f(3)), bool(f(4)))
    m.setv("result", 0 if ok else 1)


@cmd("logclose")
async def c_logclose(m, a):
    m.host.log_close()


@cmd("logpause")
async def c_logpause(m, a):
    m.host.log_pause(True)


@cmd("logstart")
async def c_logstart(m, a):
    m.host.log_pause(False)


@cmd("logwrite")
async def c_logwrite(m, a):
    m.host.log_write("".join(m.text(x) for x in a))


# ---- variables / arrays ---------------------------------------------------

@cmd("intvar")
async def c_intvar(m, a):
    pass


@cmd("ifdefined")
async def c_ifdefined(m, a):
    need(a, 1, "ifdefined <name>")
    node = a[0]
    name = node.name if isinstance(node, (Var, Index)) else ""
    if name in m.arrays:
        m.setv("result", 5 if isinstance(m.arrays[name][0], str) else 4)
    elif name in m.vars:
        m.setv("result", 3 if isinstance(m.vars[name], str) else 1)
    elif name and name.lower() in COMMANDS:
        m.setv("result", 2)
    else:
        m.setv("result", 0)


# ---- strings --------------------------------------------------------------

def _target_str(m, node):
    v = m.eval(node) if not (isinstance(node, Var) and node.name not in m.vars) else ""
    if not isinstance(v, str):
        m.err("String variable expected")
    return v


@cmd("strconcat")
async def c_strconcat(m, a):
    need(a, 2, "strconcat <strvar> <string>")
    m.set(a[0], _target_str(m, a[0]) + m.text(a[1]))


@cmd("strcompare")
async def c_strcompare(m, a):
    need(a, 2, "strcompare <string1> <string2>")
    x, y = m.sval(a[0]), m.sval(a[1])
    m.setv("result", 0 if x == y else (-1 if x < y else 1))


@cmd("strlen")
async def c_strlen(m, a):
    need(a, 1, "strlen <string>")
    m.setv("result", len(m.sval(a[0])))


@cmd("strscan")
async def c_strscan(m, a):
    need(a, 2, "strscan <string> <substring>")
    m.setv("result", m.sval(a[0]).find(m.sval(a[1])) + 1)


@cmd("strcopy")
async def c_strcopy(m, a):
    need(a, 4, "strcopy <string> <pos> <len> <strvar>")
    s, pos, ln = m.sval(a[0]), m.ival(a[1]), m.ival(a[2])
    m.set(a[3], s[max(pos - 1, 0):max(pos - 1, 0) + max(ln, 0)])


@cmd("strinsert")
async def c_strinsert(m, a):
    need(a, 3, "strinsert <strvar> <index> <string>")
    s, i = _target_str(m, a[0]), m.ival(a[1])
    if not 1 <= i <= len(s) + 1:
        m.err("Index out of range")
    m.set(a[0], s[:i - 1] + m.sval(a[2]) + s[i - 1:])


@cmd("strremove")
async def c_strremove(m, a):
    need(a, 3, "strremove <strvar> <index> <len>")
    s, i, ln = _target_str(m, a[0]), m.ival(a[1]), m.ival(a[2])
    if not 1 <= i <= len(s):
        m.err("Index out of range")
    m.set(a[0], s[:i - 1] + s[i - 1 + ln:])


@cmd("strreplace")
async def c_strreplace(m, a):
    need(a, 4, "strreplace <strvar> <index> <regex> <newstr>")
    s, i = _target_str(m, a[0]), m.ival(a[1])
    rx, new = m.sval(a[2]), m.sval(a[3])
    new = re.sub(r"\$(\d)", r"\\\1", new)
    head, tail = s[:max(i - 1, 0)], s[max(i - 1, 0):]
    out, n = re.subn(rx, new, tail, count=1)
    m.set(a[0], head + out)
    m.setv("result", 1 if n else 0)


@cmd("strmatch")
async def c_strmatch(m, a):
    need(a, 2, "strmatch <string> <regex>")
    mo = re.search(m.sval(a[1]), m.sval(a[0]))
    m.setv("result", mo.start() + 1 if mo else 0)
    m.setv("matchstr", mo.group(0) if mo else "")
    _set_groups(m, mo)


@cmd("strtrim")
async def c_strtrim(m, a):
    need(a, 2, "strtrim <strvar> <chars>")
    m.set(a[0], _target_str(m, a[0]).strip(m.sval(a[1])))


@cmd("strsplit")
async def c_strsplit(m, a):
    need(a, 2, "strsplit <string> <separator> [<count>]")
    s, sep = m.sval(a[0]), m.sval(a[1])
    cnt = m.ival(a[2]) if len(a) > 2 else 9
    parts = s.split(sep, cnt - 1) if sep else [s]
    for k in range(1, 10):
        m.setv(f"groupmatchstr{k}", parts[k - 1] if k - 1 < len(parts) else "")
    m.setv("result", len(parts))


@cmd("strjoin")
async def c_strjoin(m, a):
    need(a, 2, "strjoin <strvar> <separator> [<count>]")
    cnt = m.ival(a[2]) if len(a) > 2 else 9
    m.set(a[0], m.sval(a[1]).join(m.vars[f"groupmatchstr{k}"] for k in range(1, cnt + 1)))


@cmd("strspecial")
async def c_strspecial(m, a):
    need(a, 1, "strspecial <strvar> [<string>]")
    s = m.sval(a[1]) if len(a) > 1 else _target_str(m, a[0])
    s = s.encode("latin-1", "backslashreplace").decode("unicode_escape")
    m.set(a[0], s)


@cmd("tolower")
async def c_tolower(m, a):
    need(a, 2, "tolower <strvar> <string>")
    m.set(a[0], m.sval(a[1]).lower())


@cmd("toupper")
async def c_toupper(m, a):
    need(a, 2, "toupper <strvar> <string>")
    m.set(a[0], m.sval(a[1]).upper())


@cmd("str2int")
async def c_str2int(m, a):
    need(a, 2, "str2int <intvar> <string>")
    s = m.sval(a[1]).strip()
    try:
        v = int(s[1:], 16) if s.startswith("$") else int(s, 0) if s.lower().startswith("0x") else int(s)
        m.set(a[0], v)
        m.setv("result", 1)
    except ValueError:
        m.setv("result", 0)


@cmd("int2str")
async def c_int2str(m, a):
    need(a, 2, "int2str <strvar> <integer>")
    m.set(a[0], str(m.ival(a[1])))


@cmd("code2str")
async def c_code2str(m, a):
    need(a, 2, "code2str <strvar> <code>")
    m.set(a[0], chr(m.ival(a[1]) & 0x10FFFF))


@cmd("str2code")
async def c_str2code(m, a):
    need(a, 2, "str2code <intvar> <string>")
    s = m.sval(a[1]).encode("latin-1", "replace")[-4:]
    m.set(a[0], int.from_bytes(s, "big") if s else 0)


@cmd("sprintf")
async def c_sprintf(m, a):
    need(a, 1, "sprintf <format> [<value> ...]")
    m.setv("inputstr", _c_format(m.sval(a[0]), [m.eval(x) for x in a[1:]]))
    m.setv("result", 0)


@cmd("sprintf2")
async def c_sprintf2(m, a):
    need(a, 2, "sprintf2 <strvar> <format> [<value> ...]")
    m.set(a[0], _c_format(m.sval(a[1]), [m.eval(x) for x in a[2:]]))
    m.setv("result", 0)


@cmd("crc32")
async def c_crc32(m, a):
    need(a, 2, "crc32 <intvar> <string>")
    m.set(a[0], zlib.crc32(m.sval(a[1]).encode("utf-8")))


@cmd("crc32file")
async def c_crc32file(m, a):
    need(a, 2, "crc32file <intvar> <filename>")
    with open(m.path_arg(m.sval(a[1])), "rb") as f:
        m.set(a[0], zlib.crc32(f.read()))
    m.setv("result", 0)


# ---- date / time / system -------------------------------------------------

@cmd("getdate")
async def c_getdate(m, a):
    need(a, 1, "getdate <strvar> [<format>]")
    fmt = m.sval(a[1]) if len(a) > 1 else "%Y-%m-%d"
    m.set(a[0], _strftime_ttl(fmt, _dt.datetime.now()))


@cmd("gettime")
async def c_gettime(m, a):
    need(a, 1, "gettime <strvar> [<format>]")
    fmt = m.sval(a[1]) if len(a) > 1 else "%H:%M:%S"
    m.set(a[0], _strftime_ttl(fmt, _dt.datetime.now()))


@cmd("gettickcount")
async def c_gettickcount(m, a):
    need(a, 1, "gettickcount <intvar>")
    m.set(a[0], int(time.monotonic() * 1000) & 0xFFFFFFFF)


@cmd("random")
async def c_random(m, a):
    need(a, 2, "random <intvar> <max>")
    m.set(a[0], _random.randint(0, max(0, m.ival(a[1]))))


@cmd("getenv")
async def c_getenv(m, a):
    need(a, 2, "getenv <name> <strvar>")
    m.set(a[1], os.environ.get(m.sval(a[0]), ""))


@cmd("setenv")
async def c_setenv(m, a):
    need(a, 2, "setenv <name> <value>")
    os.environ[m.sval(a[0])] = m.sval(a[1])


@cmd("expandenv")
async def c_expandenv(m, a):
    need(a, 1, "expandenv <strvar> [<string>]")
    s = m.sval(a[1]) if len(a) > 1 else _target_str(m, a[0])
    m.set(a[0], os.path.expandvars(re.sub(r"%(\w+)%", r"${\1}", s)))


@cmd("getdir")
async def c_getdir(m, a):
    need(a, 1, "getdir <strvar>")
    m.set(a[0], m.cwd)


@cmd("setdir", "changedir")
async def c_setdir(m, a):
    need(a, 1, "setdir <dir>")
    d = m.path_arg(m.sval(a[0]))
    if not os.path.isdir(d):
        m.err(f"Folder not found: {d}")
    m.cwd = d


@cmd("getver")
async def c_getver(m, a):
    need(a, 1, "getver <strvar>")
    from . import __version__
    m.set(a[0], __version__)
    m.setv("result", 0)


@cmd("getspecialfolder")
async def c_getspecialfolder(m, a):
    need(a, 2, "getspecialfolder <strvar> <name>")
    name = m.sval(a[1]).lower()
    home = os.path.expanduser("~")
    mp = {"desktop": "Desktop", "mydocuments": "Documents", "personal": "Documents",
          "appdata": "Library/Application Support", "localappdata": "Library/Application Support"}
    m.set(a[0], os.path.join(home, mp.get(name, "")) if name in mp else home)
    m.setv("result", 1)


@cmd("clipb2var")
async def c_clipb2var(m, a):
    need(a, 1, "clipb2var <strvar>")
    m.set(a[0], m.host.clipboard_get())
    m.setv("result", 1)


@cmd("var2clipb")
async def c_var2clipb(m, a):
    need(a, 1, "var2clipb <string>")
    m.host.clipboard_set(m.text(a[0]))
    m.setv("result", 1)


@cmd("exec")
async def c_exec(m, a):
    need(a, 1, "exec <command line> [<show> [<wait> [<dir>]]]")
    cmdline = m.sval(a[0])
    wait = m.ival(a[2]) if len(a) > 2 else 0
    cwd = m.path_arg(m.sval(a[3])) if len(a) > 3 else m.cwd
    proc = await asyncio.create_subprocess_shell(cmdline, cwd=cwd)
    if wait:
        m.setv("result", await proc.wait())
    else:
        m.setv("result", 0)


@cmd("execcmnd")
async def c_execcmnd(m, a):
    need(a, 1, "execcmnd <ttl statement>")
    prog = compile_program(m.sval(a[0]), "<execcmnd>")
    for st in prog.stmts:
        await m.exec(st, Frame(prog))
    m.setv("result", 0)


@cmd("include")
async def c_include(m, a):
    need(a, 1, "include <filename>")
    path = m.path_arg(m.sval(a[0]))
    with open(path, encoding="utf-8", errors="replace") as f:
        prog = compile_program(f.read(), path)
    if len(m.stack) > 64:
        m.err("Too many nested includes")
    m.stack.append(Frame(prog, 0, "include"))


# ---- files ----------------------------------------------------------------

def _fh(m, node):
    h = m.ival(node)
    f = m.files.get(h)
    if f is None:
        m.err(f"Invalid file handle {h}")
    return f


@cmd("fileopen")
async def c_fileopen(m, a):
    need(a, 3, "fileopen <handle> <filename> <append flag> [<readonly flag>]")
    path = m.path_arg(m.sval(a[1]))
    append = m.ival(a[2])
    readonly = m.ival(a[3]) if len(a) > 3 else 0
    try:
        if readonly:
            f = open(path, "rb")
        elif append:
            f = open(path, "a+b")
        else:
            f = open(path, "r+b") if os.path.exists(path) else open(path, "w+b")
        f.seek(0)
    except OSError:
        m.set(a[0], -1)
        m.setv("result", -1)
        return
    h = m._next_handle
    m._next_handle += 1
    m.files[h] = f
    m.set(a[0], h)
    m.setv("result", 0)


@cmd("filecreate")
async def c_filecreate(m, a):
    need(a, 2, "filecreate <handle> <filename>")
    try:
        f = open(m.path_arg(m.sval(a[1])), "w+b")
    except OSError:
        m.set(a[0], -1)
        m.setv("result", -1)
        return
    h = m._next_handle
    m._next_handle += 1
    m.files[h] = f
    m.set(a[0], h)
    m.setv("result", 0)


@cmd("fileclose")
async def c_fileclose(m, a):
    need(a, 1, "fileclose <handle>")
    h = m.ival(a[0])
    f = m.files.pop(h, None)
    if f:
        f.close()


@cmd("filereadln")
async def c_filereadln(m, a):
    need(a, 2, "filereadln <handle> <strvar>")
    f = _fh(m, a[0])
    line = f.readline()
    if not line:
        m.set(a[1], "")
        m.setv("result", 1)
        return
    m.set(a[1], line.rstrip(b"\r\n").decode("utf-8", "replace"))
    m.setv("result", 0)


@cmd("fileread")
async def c_fileread(m, a):
    need(a, 3, "fileread <handle> <size> <strvar>")
    f = _fh(m, a[0])
    data = f.read(m.ival(a[1]))
    m.set(a[2], data.decode("utf-8", "replace"))
    m.setv("result", 0 if data else 1)


@cmd("filewrite")
async def c_filewrite(m, a):
    need(a, 2, "filewrite <handle> <string>")
    f = _fh(m, a[0])
    v = m.eval(a[1])
    f.write(bytes([v & 255]) if isinstance(v, int) else v.encode("utf-8"))
    f.flush()


@cmd("filewriteln")
async def c_filewriteln(m, a):
    need(a, 2, "filewriteln <handle> <string>")
    f = _fh(m, a[0])
    f.write((m.text(a[1]) + "\n").encode("utf-8"))
    f.flush()


@cmd("fileseek")
async def c_fileseek(m, a):
    need(a, 3, "fileseek <handle> <offset> <origin>")
    _fh(m, a[0]).seek(m.ival(a[1]), m.ival(a[2]))


@cmd("filesearch")
async def c_filesearch(m, a):
    need(a, 1, "filesearch <filename>")
    m.setv("result", 1 if os.path.exists(m.path_arg(m.sval(a[0]))) else 0)


@cmd("filedelete")
async def c_filedelete(m, a):
    need(a, 1, "filedelete <filename>")
    try:
        os.remove(m.path_arg(m.sval(a[0])))
        m.setv("result", 0)
    except OSError:
        m.setv("result", -1)


@cmd("filerename")
async def c_filerename(m, a):
    need(a, 2, "filerename <old> <new>")
    try:
        os.rename(m.path_arg(m.sval(a[0])), m.path_arg(m.sval(a[1])))
        m.setv("result", 0)
    except OSError:
        m.setv("result", -1)


@cmd("filecopy")
async def c_filecopy(m, a):
    need(a, 2, "filecopy <src> <dest>")
    import shutil
    try:
        shutil.copyfile(m.path_arg(m.sval(a[0])), m.path_arg(m.sval(a[1])))
        m.setv("result", 0)
    except OSError:
        m.setv("result", -1)


@cmd("filestat")
async def c_filestat(m, a):
    need(a, 2, "filestat <filename> <size var> [<mtime var>]")
    try:
        st = os.stat(m.path_arg(m.sval(a[0])))
    except OSError:
        m.setv("result", -1)
        return
    m.set(a[1], st.st_size)
    if len(a) > 2:
        m.set(a[2], _dt.datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"))
    m.setv("result", 0)


@cmd("foldersearch")
async def c_foldersearch(m, a):
    need(a, 1, "foldersearch <folder>")
    m.setv("result", 1 if os.path.isdir(m.path_arg(m.sval(a[0]))) else 0)


@cmd("foldercreate")
async def c_foldercreate(m, a):
    need(a, 1, "foldercreate <folder>")
    try:
        os.makedirs(m.path_arg(m.sval(a[0])), exist_ok=True)
        m.setv("result", 0)
    except OSError:
        m.setv("result", 1)


@cmd("folderdelete")
async def c_folderdelete(m, a):
    need(a, 1, "folderdelete <folder>")
    try:
        os.rmdir(m.path_arg(m.sval(a[0])))
        m.setv("result", 0)
    except OSError:
        m.setv("result", 1)


@cmd("makepath")
async def c_makepath(m, a):
    need(a, 3, "makepath <strvar> <dir> <name>")
    m.set(a[0], os.path.join(m.sval(a[1]), m.sval(a[2])))


@cmd("basename")
async def c_basename(m, a):
    need(a, 2, "basename <strvar> <path>")
    m.set(a[0], os.path.basename(m.sval(a[1]).rstrip("/")))


@cmd("dirname")
async def c_dirname(m, a):
    need(a, 2, "dirname <strvar> <path>")
    m.set(a[0], os.path.dirname(m.sval(a[1]).rstrip("/")))


@cmd("filenamebox")
async def c_filenamebox(m, a):
    need(a, 1, "filenamebox <title> [<save flag>]")
    v = await m.host.dialog("input", m.sval(a[0]), "File path:", "")
    m.setv("inputstr", os.path.expanduser(v) if v else "")
    m.setv("result", 1 if v else 0)


# fix intdim/strdim: decide array type from the command name actually used
async def c_intdim(m, a):
    need(a, 2, "intdim <name> <size>")
    _dim(m, a, 0)


async def c_strdim(m, a):
    need(a, 2, "strdim <name> <size>")
    _dim(m, a, "")


def _dim(m, a, init):
    if not isinstance(a[0], Var):
        m.err("Array name expected")
    size = m.ival(a[1])
    if not 1 <= size <= 65536:
        m.err("Array size must be 1..65536")
    m.arrays[a[0].name] = [init] * size


COMMANDS["intdim"] = c_intdim
COMMANDS["strdim"] = c_strdim


async def c_unlink(m, a):
    pass  # detaches the macro from the window; nothing to do here


COMMANDS["unlink"] = c_unlink


# ---------------------------------------------------------------------------
# connect '<command line>' parsing (shared with the GUI's command line)
# ---------------------------------------------------------------------------

def parse_connect_spec(spec: str, serial_ports: Optional[list[str]] = None) -> dict:
    """Turn a Tera Term command line such as
        'host:22 /ssh /auth=password /user=me /passwd=pw'
        '/C=1 /BAUD=115200'   or   '/DEV=/dev/cu.usbserial-1 /BAUD=9600'
    into a connection dictionary."""
    try:
        parts = shlex.split(spec, posix=True)
    except ValueError:
        parts = spec.split()
    opts: dict[str, str] = {}
    host = ""
    flags = set()
    for p in parts:
        if p.startswith("/") and not p.startswith("/dev/"):
            body = p[1:]
            if "=" in body:
                k, v = body.split("=", 1)
                opts[k.lower()] = v
            else:
                flags.add(body.lower())
        elif not host:
            host = p
    if "c" in opts or "dev" in opts or (host.startswith("/dev/")):
        dev = opts.get("dev") or (host if host.startswith("/dev/") else "")
        if not dev:
            n = int(opts["c"])
            ports = serial_ports or []
            if not 1 <= n <= len(ports):
                raise ValueError(f"Serial port /C={n} not found (found {len(ports)} port(s))")
            dev = ports[n - 1]
        return {
            "kind": "serial", "port": dev,
            "baud": int(opts.get("baud", opts.get("speed", 9600))),
            "bytesize": int(opts.get("databits", 8)),
            "parity": opts.get("parity", "N")[:1].upper(),
            "stopbits": float(opts.get("stopbits", 1)),
            "flow": opts.get("flow", "none").lower(),
        }
    if not host:
        raise ValueError("No host given")
    port = None
    m = re.match(r"^\[(.+)\]:(\d+)$", host) or re.match(r"^([^:]+):(\d+)$", host)
    if m:
        host, port = m.group(1), int(m.group(2))
    if "p" in opts:
        port = int(opts["p"])
    user = opts.get("user", "")
    if "@" in host:
        user, host = host.rsplit("@", 1)
    if "ssh" in flags or "ssh2" in flags or "ssh1" in flags:
        kind = "ssh"
    elif "telnet" in flags or "t" in flags:
        kind = "telnet"
    elif "nossh" in flags or "notelnet" in flags:
        kind = "tcp" if "notelnet" in flags else "telnet"
    else:
        kind = "telnet" if port == 23 else ("ssh" if port in (None, 22) else "telnet")
    if port is None:
        port = 22 if kind == "ssh" else 23
    d = {"kind": kind, "host": host, "port": port}
    if kind == "ssh":
        auth = opts.get("auth", "auto").lower()
        d.update({
            "user": user,
            "password": "" if "ask4passwd" in flags else opts.get("passwd", ""),
            "keyfile": opts.get("keyfile", ""),
            "auth": {"challenge": "auto", "keyboard-interactive": "auto"}.get(auth, auth),
        })
    return d
