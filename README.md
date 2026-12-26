# personal-editor

[![version](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fraw.githubusercontent.com%2FAMZ-jpcslr%2Fpersonal-editor%2Fmain%2F.claude-plugin%2Fplugin.json&query=%24.version&prefix=v&label=version&color=3F7F5B)](CHANGELOG.md)
[![test](https://github.com/AMZ-jpcslr/personal-editor/actions/workflows/test.yml/badge.svg?branch=main)](https://github.com/AMZ-jpcslr/personal-editor/actions/workflows/test.yml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3F7F5B)](#インストール)
[![License: MIT](https://img.shields.io/badge/license-MIT-3F7F5B)](LICENSE)

> [!NOTE]
> **開発は終了しました（2026年12月）。** v1.0.1 は実験の記録として残します。今後の機能追加の予定はありません。
> 比べて試したところ、AI に資料のフォルダを渡すだけの場合に対して、このスキルを入れる利点をほとんど確かめられませんでした。

## 比較で分かったこと

架空の資料を使い、「フォルダを渡すだけ」と「このスキルを使う」を比べました。

| 試したこと | フォルダだけ | v1.0.1 |
|---|---|---|
| 615 件の文書から 12 件の実績を探す（平均） | 11.0 件 | 9.5 件 |
| 同じ 615 件での時間（平均） | 約 90 秒 | 約 60 秒 |
| 書いた文章が手本の文体に近いと選ばれた | 24 回中 21 回 | 24 回中 3 回 |
| 原稿の 8 件の誤りを直す（6 回ずつ） | 6 回とも全部直した | 6 回とも全部直した |
| 推敲のとき、元の原稿を残した | 6 回中 0 回 | 6 回中 6 回 |
| 短い資料での推敲と執筆の時間 | 約 25〜28 秒 | 約 36〜40 秒 |

- 上限の 92〜100% に収める 5 問の執筆は、Claude Opus がスキルなしで 10 回中 10 回成功しました。スキルありでは試していません。
- 元の原稿を残す効果は確認できましたが、手順の 1 行によるもので、「別名で保存して」と頼めば足りる可能性があります（未検証）。

試したのは Claude だけで、資料は架空、回数も少数です。Word や Excel が多い資料、実際の大量の文書での数値の転記は試していません。

---

![原稿用紙に書かれた申請書の下書き。根拠資料と違う 0.9% に赤で丸が付き、60 字の上限を超えた 14 字が赤字になっている](docs/images/hero.png)

> An Agent Skill that writes and edits Japanese articles, papers, and grant applications based on your own past documents.
> It searches your files with a local index and verifies length, notation, style, and numbers with deterministic Python scripts.
> The scripts run fully offline and need only Python 3.10+ (standard library).

自分の過去の文章を根拠と手本にして、記事・論文・申請書を執筆・推敲する Agent Skill です。Claude Code など、`SKILL.md` 形式のスキルに対応した AI エージェントで動きます。

## 開発時のねらい

「モデルが賢くなっても、次の 3 つは残る」と考えて作りました。上の比較では、この考えをほとんど裏付けられませんでした。以下は、スキルに入っている仕組みの説明です。

1. **自分の文書を、トークンを使わずに探す**: 過去の実績や言い回しはモデルの知識にありません。手元の SQLite 索引で検索し、必要な抜粋だけをエージェントに渡します。検索処理そのものにトークンはかかりません。比較では、小さいモデル（Claude Haiku）が、後で訂正された値を見落とすことがありました。
2. **3 つのモードと機密の隔離**: 記事（`article`）、論文（`paper`）、申請書（`application`）で書き方を切り替えます。`confidential` で登録した文書は、記事を書くときの検索から自動で外れます。
3. **数えれば分かることはプログラムで確かめる**: 文字数、表記ゆれ、文体の混在、数値の転記ミスを、毎回同じ結果を返す Python スクリプトで検証します。比較で使った題材では、スキルなしの Claude も、数値の誤りを直し、字数を上限内に収めました。

![作業の流れ。Python スクリプトが過去の文書を探し、AI エージェントが原稿を書き、Python スクリプトが検証する。誤りがあれば直して再検証する](docs/images/how-it-works.png)

## 機能

### 過去文書の検索

- 対応形式: `.md` `.txt` `.tex` `.docx` `.xlsx`（追加インストール不要）、`.pdf`（任意で `pypdf` を入れた場合）
- 事実の資料（`knowledge`）と文体の手本（`style-anchor`）を分けて扱います。事実の資料として登録したフォルダの中にある文書を手本にも登録すると、両方の役割で使われます。他者の文章は、別のフォルダに置いて手本としてだけ登録してください。
- 公開範囲は `public` / `private` / `confidential` の 3 段階です。普通の名前のフォルダに申請書や NDA などの名前のファイルが混ざっていると、索引の作成時に警告します。

### 決定論的な検証

| 対象 | 内容 |
|---|---|
| 文字数・語数 | 4 通りの数え方（空白・改行の扱い別）、`--max-words` による英文の語数制限 |
| 設問ごとの上限 | 見出しに `<!-- max-chars: 400 -->` と書くと、その節だけを数えて判定 |
| 表記と文体 | 表記ゆれ、です・ます調と だ・である調の混在 |
| AI らしい定型句 | 厳選した定型句・誇張・冗長表現を警告 |
| 数値の照合 | 根拠資料と、単位・桁・符号まで含めて照合。Excel の % 書式と日付書式にも対応 |
| 手本との比較 | 平均文長と漢字率の差を参考情報として表示 |

### 個人ルール

「今後は『ユーザー』に統一して」のように頼むと、確認のうえで保存し、次回から検証に使います。登録、一覧、削除（`add-rule` / `list-rules` / `remove-rule`）はエージェントが実行します。

## インストール

必要なのは Python 3.10 以上だけです。

### 方法 1: Agent Skills CLI

Node.js が必要です。`-g` を付けると、すべてのプロジェクトで使えます。

```bash
npx skills add AMZ-jpcslr/personal-editor -g
```

### 方法 2: 手動で配置

リポジトリをダウンロードし、`skills/personal-editor` フォルダを、使うエージェントに合わせて次のどちらかに置きます。

| エージェント | 配置先 |
|---|---|
| Claude Code | `~/.claude/skills/personal-editor` |
| Codex など `~/.agents/skills` を読むもの | `~/.agents/skills/personal-editor` |

macOS / Linux:

```bash
git clone https://github.com/AMZ-jpcslr/personal-editor.git
mkdir -p ~/.claude/skills
cp -R personal-editor/skills/personal-editor ~/.claude/skills/
```

Windows（PowerShell）:

```powershell
git clone https://github.com/AMZ-jpcslr/personal-editor.git
New-Item -ItemType Directory -Force "$HOME\.claude\skills" | Out-Null
Copy-Item -Recurse personal-editor\skills\personal-editor "$HOME\.claude\skills\"
```

### 方法 3: Claude Code プラグイン

Claude Code のセッションで次を入力します（v2.1.337 以降）。

```text
/plugin install AMZ-jpcslr/personal-editor
```

インストールせずに試す場合は、クローンしたフォルダを指定して起動します。

```bash
claude --plugin-dir ./personal-editor
```

## クイックスタート

コマンドを覚える必要はありません。書きたいものを伝えるだけです。

```text
あなた: 在庫管理を自動化した話を、ブログ記事に書いて

AI:     過去の文章が入っているフォルダやファイルはありますか？
        （なくてもこのまま執筆・検証から始められます）

あなた: Documents の blog フォルダにあるよ

AI:     （登録、索引の作成、検索、執筆、検証まで進めて、原稿を渡す）
```

初回の設定はこの 1 往復で終わります。「この文章を 300 字にして」のように、渡した文章だけで済む依頼なら、質問せずにすぐ始めます。機密らしい資料が見つかったときだけ、記事に使わないようにするかを確認します。「ない」と答えれば、登録せずに書き始めます。

依頼の例:

- **記事**: 「この作業メモを note の記事にして。いつもの文体で」
- **論文**: 「results.csv を根拠に、考察の節を推敲して。英文要旨は 200 語以内で」
- **申請書**: 「補助金の『事業の目的』を 400 字以内で書いて。実績は実績表.xlsx と照合して」

### 検証結果の例

エージェントは、原稿を渡す前に `linter.py check` を実行します。次は、60 字の上限を超え、目標値を `0.8%` から `0.9%` に写し間違えた申請書の結果です（抜粋）。

```json
{
  "status": "fail",
  "errors": [
    {
      "code": "SECTION_MAX_CHARS_EXCEEDED",
      "line": 1,
      "heading": "1. 事業の目的",
      "count": 75,
      "max_chars": 60,
      "excess": 15,
      "message": "「1. 事業の目的」は form_lf で 75 字。上限 60 字を 15 字超えています"
    }
  ],
  "warnings": [
    {
      "code": "UNVERIFIED_NUMBER",
      "line": 3,
      "found": "0.9%",
      "candidates": [
        { "text": "0.8%", "origin": "results.csv:3" },
        { "text": "3.2%", "origin": "results.csv:2" }
      ],
      "message": "「0.9%」は根拠資料に見つかりません"
    }
  ]
}
```

## 安全性とプライバシー

- **スクリプトは通信しません。** ネットワーク用のモジュールを使っていないことを、テストで静的に検査しています。
- **ただし、検索で見つかった抜粋と原稿は、使っている AI エージェントに渡ります。** その先の扱いは、エージェントの提供元の規約と設定に従います。外部のモデルに渡せない文書は登録しないでください。
- 索引と個人ルールは `~/.personal-editor/` に保存します。場所は環境変数 `PERSONAL_EDITOR_HOME` で変えられます。スキルのフォルダには書き込みません。
- 登録するのは、利用者が示したフォルダやファイルだけです。推測で登録しないよう、エージェントに指示しています。
- 元の文書は、頼まれない限り上書きせず、別名で保存するよう指示しています。
- 細工された Office ファイル（XXE）と、シンボリックリンクやジャンクションによる登録フォルダ外の読み取りを防ぎます。

## できないこと

- **意味による検索**: 語の一致で探すため、ベクトル検索（RAG）のような言い換えの吸収はしません。エージェントが 2〜3 通りの検索語を試して補います。
- **高度な文法解析**: 係り受けや助詞の誤りは調べません。必要なら textlint などを併用してください。
- **数値の意味の照合**: 同じ値が根拠資料のどこかにあるかを調べます。実績と目標の取り違えや、単位が列見出しにしかない表での単位の誤りは見逃すことがあります。「計測間隔 5 秒」のような 1 桁の数値は、照合しない場合があります。
- **計算の検算**: 数値が根拠資料にあるかは調べますが、合計や増減率の計算が正しいかは調べません。
- **機密の完全な判別**: 名前による警告は補助です。中身を読んで機密かどうかを判定するものではありません。

日本語の文体を整えるほかのスキルと組み合わせて使えます。

## テスト

```bash
python -B skills/personal-editor/tests/test_personal_editor.py -v
```

テストは一時フォルダだけを使い、`~/.personal-editor/` には触れません。

## 参加する

開発は終了したため、機能の提案には対応しません。不具合の報告は [Issue](https://github.com/AMZ-jpcslr/personal-editor/issues) で受け付けますが、修正は約束できません。変更を送る前に[貢献ガイド](CONTRIBUTING.md)と[行動規範](CODE_OF_CONDUCT.md)をご覧ください。脆弱性は[セキュリティ方針](SECURITY.md)に沿って非公開で報告してください。更新内容は[変更履歴](CHANGELOG.md)にまとめています。

## ライセンス

[MIT](LICENSE)
