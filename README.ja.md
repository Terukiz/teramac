# TeraMac — Mac 版 Tera Term

[English](README.md) | **日本語**

**TeraMac は Mac で使える Tera Term です。** Windows の Tera Term と同じ感覚で、シリアル（COM）ポート、SSH、Telnet、TTL マクロを Mac のウィンドウで使えます。

Tera Term 本体は Windows 専用のため、TeraMac は Mac 用に新しく作ったプログラムです。「新しい接続」ダイアログ（TCP/IP とシリアル）、右クリックで貼り付け、選択でコピー、ログ記録、ブレーク信号の送信、`.ttl` マクロなど、Tera Term と同じ操作ができます。Tera Term プロジェクトとは関係ありません。

作者：**[Terukiz](https://github.com/Terukiz)**

## インストール

1. ダウンロードした zip を展開します。
2. **ターミナル**（アプリケーション › ユーティリティ）を開き、`bash `（最後にスペース）と入力してから **install.sh** をウィンドウにドラッグし、Return キーを押します。
   または **Install TeraMac.command** をダブルクリックします。「開発元を検証できません」と表示された場合は、右クリック › **開く** を選ぶか、システム設定 › プライバシーとセキュリティ で許可してください。
3. 完了すると、ホームフォルダの **アプリケーション** フォルダに TeraMac が入ります。Finder、Launchpad、Spotlight から起動できます。

**Python 3.9 以降**が必要です。ない場合はインストーラーが入手方法（python.org、Homebrew、`xcode-select --install`）を表示します。それ以外のものはすべて TeraMac 専用のフォルダに入り、システムは変更されません。

アップデートするときは、新しいバージョンのインストーラーを実行します。削除するときは `bash uninstall.sh` を実行します。設定も消す場合は `bash uninstall.sh --all` です。

初めて LAN 内の機器に接続するとき、macOS が「**Python** がローカルネットワーク上のデバイスを検索して接続することを求めています」と表示することがあります。**許可**を選ばないと、LAN 内のアドレスへの SSH・Telnet が失敗します。

## 使い方

| Tera Term | TeraMac |
|---|---|
| ファイル › 新しい接続（TCP/IP・シリアル） | **File › New connection…**（⌘O）— 起動時に表示されます |
| シリアルポート COM3 | `/dev/cu.usbserial-…` など（USB を挿したら **Refresh** を押す） |
| 設定 › シリアルポート | **Setup › Serial port…**（接続中ならすぐ反映） |
| 設定 › 端末（改行コード、漢字コード、ローカルエコー） | **Setup › Terminal…** — UTF-8、Shift_JIS、EUC-JP など |
| ファイル › ログ | **File › Log…**（⌘L）：テキストのみ、タイムスタンプ、追記、バイナリ |
| コントロール › ブレーク送信 | **Control › Send break**（⌘B） |
| コントロール › マクロ | **Control › Macro…**（⇧⌘M）、または `.ttl` ファイルをウィンドウにドロップ |
| 接続の複製 | **File › Duplicate session** / **New window**（⌘N） |

* 文字を選択するとコピーされ、右クリックで貼り付けます。複数行を貼り付けるときは確認が出ます。3 つとも Setup › Terminal で変更できます。
* ⌘ を押しながらリンクをクリックするとブラウザで開きます。
* SSH は `~/.ssh/known_hosts`、鍵、ssh-agent をそのまま使います。初めて接続するサーバーでは、フィンガープリントを表示して確認してから登録します。ホスト鍵が**変わった**場合は接続しません。
* パスワードは保存されません。最近の接続（ホスト、ポート、ユーザー、シリアル設定）は接続ダイアログに一覧表示されます。
* ログの保存先は、標準では `~/Documents/TeraMac Logs` です。
* 設定は `~/Library/Application Support/TeraMac/settings.json` に保存されます。

### コマンドラインから起動

```
~/Library/Application\ Support/TeraMac/teramac 192.168.1.1 /ssh /user=admin
~/Library/Application\ Support/TeraMac/teramac /DEV=/dev/cu.usbserial-1410 /BAUD=115200
~/Library/Application\ Support/TeraMac/teramac mymacro.ttl param1 param2
```

## マクロ（TTL）

TeraMac は Tera Term のマクロファイルを実行できます。サンプルは `~/Library/Application Support/TeraMac/Examples` にあります。

対応している主な機能：変数と配列（`intdim`/`strdim`）、式、`if/elseif/else/endif` と 1 行の `if`、`while`、`until`、`do/loop`、`for/next`、`break`、`continue`、`goto`、`call/return`、`include`、`end`、`exit`；`connect`、`disconnect`、`send`、`sendln`、`sendbreak`、`sendfile`、`wait`、`waitln`、`waitregex`、`waitrecv`、`waitn`、`recvln`、`flushrecv`、`timeout`/`mtimeout`；`messagebox`、`inputbox`、`passwordbox`、`yesnobox`、`listbox`、`statusbox`、`dispstr`；`logopen`/`logclose`/`logpause`/`logstart`/`logwrite`；文字列コマンド（`strconcat`、`strcompare`、`strlen`、`strscan`、`strcopy`、`strreplace`、`strmatch`、`strsplit`、`sprintf`、`sprintf2`、`str2int`、`int2str` など）；ファイルコマンド（`fileopen`、`filereadln`、`filewriteln`、`fileclose` など）；`getdate`、`gettime`、`getenv`、`exec`、`clipb2var`、`var2clipb`、`setbaud`、`setflowctrl`。すべての一覧は Help › Macro commands で確認できます。

Windows 版との違い：

* `connect` のシリアルポート指定：`/C=1` は TeraMac のポート一覧の 1 番目を意味します。デバイス名で直接指定することもできます：`/DEV=/dev/cu.usbserial-1410`
* Windows 専用のコマンド（`sendkcode`、`showtt`、Kermit/XMODEM/ZMODEM 転送、`cygconnect`）は無視されるか、エラーになります。
* 正規表現は Python の書き方です。普段使う範囲では Tera Term とほぼ同じです。

## 困ったとき

* **TeraMac を開いても何も起きない**：`~/Library/Application Support/TeraMac/teramac.log` を確認するか、上のコマンドラインから起動してエラーを確認してください。
* **USB シリアル変換器が表示されない**：一部の変換器（CH340、古い PL2303 など）はメーカーのドライバーが必要です。ターミナルで `ls /dev/cu.*` を実行して表示されるか確認してください。
* **シリアルポートで「Resource busy」になる**：他のアプリ（screen、Arduino IDE、別の TeraMac ウィンドウなど）がそのポートを使っています。

## 開発者向け

```
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
python -m teramac            # ソースフォルダから起動
python -m pytest tests       # マクロエンジン、SSH、Telnet、シリアルのテスト
```

## ライセンス

TeraMac は © 2026 [Terukiz](https://github.com/Terukiz) が [MIT ライセンス](LICENSE)で公開しています。端末表示には [xterm.js](https://xtermjs.org)（MIT ライセンス、`teramac/static/vendor/xterm-LICENSE` を参照）を使っています。TeraMac は Tera Term プロジェクトとは関係ありません。
