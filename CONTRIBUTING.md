# 貢献ガイド

不具合の報告、改善の提案、プルリクエストを歓迎します。日本語でも英語でも構いません。

Issues and pull requests are welcome in Japanese or English.

## 報告や提案をするとき

- 先に[既存の Issue](https://github.com/AMZ-jpcslr/personal-editor/issues) を確認してください。
- **自分や他者の文書、個人情報、未公開の資料を貼らないでください。** 問題を再現できる短い架空の文章に置き換えてください。`linter.py` や `retriever.py` の出力には、ファイルのパスや文書の抜粋が含まれます。
- 脆弱性は公開の Issue に書かず、[セキュリティ方針](SECURITY.md)に従って報告してください。

## 変更するとき

守っている前提は次のとおりです。

- Python 3.10 以上の標準ライブラリだけで動くこと。`pypdf` は任意のままにします。
- スクリプトがネットワーク通信をしないこと。
- 利用者が示していないフォルダを登録しないこと。頼まれていない上書きをしないこと。
- 判定が決定論的であること。同じ入力には同じ結果を返します。

スキル本体は `skills/personal-editor/` にあります。動作を変えたら、それを確かめるテストも加えてください。

```bash
python -B skills/personal-editor/tests/test_personal_editor.py -v
```

プルリクエストでは、Ubuntu と Windows、Python 3.10 と 3.12 の組み合わせで同じテストが動きます。
