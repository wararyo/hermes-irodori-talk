# Hermes Irodori Talk の通信プロトコル v2

`/ws` の WebSocket 1本で、制御はJSON（テキスト）、音声はバイナリで送る。
クライアントは先に `/api/info` を読み、`protocol: 2` ならこの方式を使う。このプロジェクトは v1 を扱わない。

音声からの Hermes への依頼は、認証済みプロファイルで `approvals.single_query_mode` が `deny` の場合だけ Gateway へ送り、それ以外は送る前に止まる。`task` や `photo` はローカルの状態を表すことがあり、Gateway への送信・受理の証拠にはならない。

## 接続

1. クライアントが10秒以内に `hello` を送る
2. サーバーが `ready` を返し、以後は双方向に送る

会話は同時に1つ。別の画面がつなぐと、先の接続には `error`（`code: "replaced"`）を送って閉じる。
切断から120秒以内に同じ `session` で `hello` を送ると、ローカルの会話を続きから再開する。

ブラウザからの接続は、`Origin` がこのサーバー自身か `allowed_origins` にあるときだけ受け付ける。
アプリ自体に認証はない。インターネットや共有 LAN に直接公開せず、端末をまたいで使う場合はアクセスを制限した HTTPS を用意する。

これまでの会話は、`ready` の `history` で届く。つなぐ前の画面は `GET /api/history`（`{"lines": [...]}`。まだ終わっていない会話の分も含む）で受け取れる。
1行は `{kind, text}` で、`kind` は `me`（相手の発話）/ `ai`（声に出した返答）/ `task`（依頼文）/ `card`（カードのMarkdown）。
写真と一緒に話した `me` の行には、`photo: true` が付く。

## 写真

`POST /api/photo` に、画像そのもの（JPEG / PNG / WebP）を本文として送る。`X-Session` ヘッダーに `ready` の `session` を入れる。
`{status: "saved", id: "..."}` は保存だけを表す。応答を確認した画面が、同じヘッダーで `PUT /api/photo/{id}` を送り、次の発話への添付を予約する。
`DELETE /api/photo/{id}` はその予約だけを取り消し、画像は保存したままにする。`GET /api/photo/{id}` は保存済みの画像を返す。
会話履歴では `kind: "photo"` の行の `photo_id` がこのIDになる。写真に対応しているかは `/api/info` の `photo` で分かる。

| 状態コード | 意味 |
|---|---|
| 200 | 保存した・添付を予約した・添付を取り消した・画像を返した |
| 403 / 404 | 別のサイトからの要求 / 委譲が無効または画像がない |
| 409 | 会話や添付状態が変わった（ローカルで添付予約を消費した後の取り消しは `sent` を返す） |
| 413 / 415 | 大きすぎる（既定は8MBまで）/ 対応していない形式 |

縮小や位置情報の削除はサーバーでは行わない。送る側で済ませること。

## 音声

| 向き | 形式 |
|---|---|
| 送る | PCM16LE・16kHz・モノラル。1280サンプル（80ms）の倍数 |
| 受け取る | 8バイトのヘッダー + PCM16LE・24kHz・モノラル（最大240ms） |

ヘッダーは little endian の `u8 種類, u8 予約, u16 予約, u32 epoch`。種類は1が返答、2が相槌。
相槌は返答の再生位置に数えない。

`epoch` は返答ごとに増える番号。クライアントは、最後に `reply` か `flush` で受け取った番号と違う返答の音声を捨てる。

## クライアント → サーバー

| type | 項目 | 意味 |
|---|---|---|
| `hello` | `protocol: 2`, `session?`, `debug?` | 開始・再開。`debug: true` で `debug.*` も受け取る |
| `position` | `epoch`, `ms` | 返答を実際に再生し終えた長さ。60ms間隔ほどで送る |
| `cancel` | `task` | ローカルで追跡している依頼の取り消しを要求する |

`position` は、割り込まれたときに「どこまで声に出したか」を会話に残すためと、話し終わりを知るために使う。

## サーバー → クライアント

| type | 項目 | 意味 |
|---|---|---|
| `ready` | `session`, `resumed`, `epoch`, `audio{in_rate,in_frame,out_rate}`, `history?` | 準備完了。続きからでないときは `history` に、終わった会話の行 `{kind, text}` が古い順に入る |
| `state` | `state` | `listening` / `hearing` / `composing` / `speaking` / `thinking` |
| `reply` | `epoch` | 新しい返答が始まる |
| `caption` | `epoch`, `text`, `start`, `dur` | 返答の一節と、その音声の位置（ms） |
| `face` | `epoch`, `start`, `face` | 返答の `start`（ms）からの表情。表情の絵があるときだけ、`caption` より遅れて届く |
| `flush` | `epoch` | 返答をやめた。溜めた音声を捨てる |
| `mode` | `mode` | `play` 通常 / `duck` 音量を下げる / `hold` 一時停止 |
| `photo` | `status`, `id` | `saved` 画像を保存した / `waiting` 添付待ち（つなぎ直したときも届く）/ `sent` この発話でローカルの添付予約を消費した / `dropped` 添付を取り消した |
| `heard` | `epoch`, `text`, `photo?` | `epoch` の返答のもとになった、相手の発話の文字起こし。写真と一緒に使われたら `photo: true` |
| `backchannel` | `text` | 相槌を打った |
| `task` | `id`, `status`, `request?`, `elapsed?` | 音声サーバー上の依頼の状態。`started` / `done` / `failed` / `cancelled`。`started` は Gateway の受理を示さない |
| `card` | `id`, `title`, `markdown` | 画面に出すカード。`id` は `task` と同じ、`title` は依頼文。声とは別に届き、声を止めても取り消さない |
| `error` | `message`, `code?` | 画面に出す知らせ |
| `debug.*` | | 判定の確率や所要時間。要求したときだけ。`state/session.jsonl` に残る記録と同じ内容 |

知らない `type` は無視すること。
