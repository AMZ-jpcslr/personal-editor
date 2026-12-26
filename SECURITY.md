# セキュリティ方針

## 対象のバージョン

最新のバージョンだけを修正の対象とします。

## 脆弱性の報告

公開の Issue には書かず、[非公開の報告フォーム](https://github.com/AMZ-jpcslr/personal-editor/security/advisories/new)から知らせてください。次の内容があると助かります。

- 影響と、再現の手順
- 使った OS、Python、personal-editor のバージョン
- 問題を起こす最小のファイル（実在の文書や個人情報を含まないもの）

Please report vulnerabilities privately through the form above, not in a public issue.

## 特に知らせてほしい問題

- 登録していないフォルダのファイルが読み取られる
- `confidential` の文書が、記事の検索結果に出る
- 細工されたファイルによって、意図しないファイルの読み取りや書き込みが起きる
- スクリプトがネットワーク通信をする
