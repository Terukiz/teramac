# TeraMac — Tera Term for Mac

**English** | [日本語](README.ja.md)

**TeraMac is Tera Term for macOS.** It works like Tera Term on Windows: serial (COM) ports, SSH, Telnet and TTL macros, in a native Mac window.

Tera Term itself only runs on Windows, so TeraMac is a new program written for the Mac in the same style: a New connection dialog with TCP/IP and Serial, right-click to paste, copy when you select text, logging, Send break, and `.ttl` macros. It is not made by, or affiliated with, the Tera Term Project.

Created by **[Terukiz](https://github.com/Terukiz)**.

## Install

1. Unzip the download.
2. Open **Terminal** (Applications › Utilities), type `bash ` (with a space), drag **install.sh** into the window, and press Return.
   *Or* double-click **Install TeraMac.command**. If macOS says it can't check the file, right-click it and choose **Open**, or allow it under System Settings › Privacy & Security.
3. When the installer finishes, TeraMac is in the **Applications** folder inside your home folder. Open it from Finder, Launchpad or Spotlight.

You need **Python 3.9 or newer**. If you don't have it, the installer tells you how to get it (python.org, Homebrew or `xcode-select --install`). Everything else installs into TeraMac's own folder and nothing system-wide is changed.

To update, run the installer from the new version. To remove TeraMac, run `bash uninstall.sh`, or `bash uninstall.sh --all` to also delete its settings.

The first time you connect to a device on your local network, macOS may ask whether **Python** may find devices on your local network. Click **Allow**, otherwise SSH and Telnet to LAN addresses will fail.

## Using it

| Tera Term | TeraMac |
|---|---|
| File › New connection (TCP/IP or Serial) | **File › New connection…** (⌘O) — shows on start-up |
| Serial port COM3 | `/dev/cu.usbserial-…` and similar (click **Refresh** after plugging in) |
| Setup › Serial port | **Setup › Serial port…** (applies at once when connected) |
| Setup › Terminal (new-line, Kanji code, local echo) | **Setup › Terminal…** — UTF-8, Shift_JIS, EUC-JP and more |
| File › Log | **File › Log…** (⌘L): plain text, timestamps, append, binary |
| Control › Send break | **Control › Send break** (⌘B) |
| Control › Macro | **Control › Macro…** (⇧⌘M), or drop a `.ttl` file on the window |
| Duplicate session | **File › Duplicate session** / **New window** (⌘N) |

* Selecting text copies it. Right-click pastes. Pasting several lines asks first. You can change all three in Setup › Terminal.
* ⌘-click a link to open it in your browser.
* SSH uses your `~/.ssh/known_hosts`, your keys and ssh-agent. The first time you connect to a server, TeraMac shows its fingerprint and asks before adding it. If a host key **changes**, it refuses to connect.
* Passwords are never saved. Recent connections (host, port, user, serial settings) are listed in the connection dialog.
* Logs go to `~/Documents/TeraMac Logs` by default.
* Settings are kept in `~/Library/Application Support/TeraMac/settings.json`.

### Command line

```
~/Library/Application\ Support/TeraMac/teramac 192.168.1.1 /ssh /user=admin
~/Library/Application\ Support/TeraMac/teramac /DEV=/dev/cu.usbserial-1410 /BAUD=115200
~/Library/Application\ Support/TeraMac/teramac mymacro.ttl param1 param2
```

## Macros (TTL)

TeraMac runs Tera Term macro files. The examples are in `~/Library/Application Support/TeraMac/Examples`.

Supported: variables and arrays (`intdim`/`strdim`), expressions, `if/elseif/else/endif` and one-line `if`, `while`, `until`, `do/loop`, `for/next`, `break`, `continue`, `goto`, `call/return`, `include`, `end`, `exit`; `connect`, `disconnect`, `send`, `sendln`, `sendbreak`, `sendfile`, `wait`, `waitln`, `waitregex`, `waitrecv`, `waitn`, `recvln`, `flushrecv`, `timeout`/`mtimeout`; `messagebox`, `inputbox`, `passwordbox`, `yesnobox`, `listbox`, `statusbox`, `dispstr`; `logopen`/`logclose`/`logpause`/`logstart`/`logwrite`; the string commands (`strconcat`, `strcompare`, `strlen`, `strscan`, `strcopy`, `strreplace`, `strmatch`, `strsplit`, `sprintf`, `sprintf2`, `str2int`, `int2str`, …); file commands (`fileopen`, `filereadln`, `filewriteln`, `fileclose`, …); `getdate`, `gettime`, `getenv`, `exec`, `clipb2var`, `var2clipb`, `setbaud`, `setflowctrl`. Help › Macro commands lists them all.

Differences from Windows:

* Serial ports in `connect`: `/C=1` means the first port in TeraMac's list. You can also name the device: `/DEV=/dev/cu.usbserial-1410`.
* Windows-only commands (`sendkcode`, `showtt`, Kermit/XMODEM/ZMODEM transfers, `cygconnect`) are skipped or report an error.
* Regular expressions use Python syntax, which is almost the same as Tera Term's for normal use.

## Troubleshooting

* **Nothing happens when I open TeraMac**: look in `~/Library/Application Support/TeraMac/teramac.log`, or run the command-line launcher above in Terminal to see the error.
* **My USB serial adapter is missing**: some adapters (CH340, older PL2303) need a driver from the chip maker. Check that `ls /dev/cu.*` shows it.
* **"Resource busy" on a serial port**: another program (screen, Arduino IDE, another TeraMac window) has the port open.

## Development

```
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
python -m teramac            # run from the source folder
python -m pytest tests       # macro engine, SSH, Telnet and serial tests
```

`python -m teramac --browser` opens the UI in your web browser in place of a native window, which is handy on Linux.

## Licence

TeraMac is © 2026 [Terukiz](https://github.com/Terukiz), released under the [MIT licence](LICENSE). Terminal emulation is by [xterm.js](https://xtermjs.org) (MIT licence, see `teramac/static/vendor/xterm-LICENSE`). TeraMac is not affiliated with the Tera Term Project.
