# 本番のデータベース権限

家庭ごとにひとつの家庭IDを割り当てます。PostgreSQLはWebリクエストのトランザクション内で家庭IDを照合します。家庭の一覧・会員・招待・お手伝い・報告・承認・精算が対象です。セッションには個別のセッションキーによるポリシーを適用します。SQLiteはローカルの画面レビュー専用です。

## 配置

1. DB所有者の接続設定でバックアップを取り、Webの書き込みを止めてから所有者として `python manage.py migrate` を実行します。既存の家族と履歴はコード `home` に引き継がれます。
2. PostgreSQL管理者がWeb専用のロールを作ります。例は `CREATE ROLE sakuline_web LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS;` です。このロールには他のロールを付与しません。
3. 対象DBで所有者が `psql -v web_role=sakuline_web -f deploy/postgres-web-grants.sql` を実行します。Webロールからスキーマやテーブルの作成・所有権の取得ができないよう、publicスキーマのCREATE権限をPUBLICへ付与しない構成にします。
4. Webサービスを専用OSユーザーで起動します。自宅VMでは専用ユーザーと同じ名前のDBロールをローカルソケットのpeer認証で使用します。Webサービスの環境ファイルにDB所有者のパスワードは含めません。コマンド例は `PGHOST=/var/run/postgresql PGUSER=sakuline_web PGDATABASE=sakuline gunicorn config.wsgi:application` です。Django秘密鍵と許可ホスト等はWebサービスに設定します。
5. 新しいWebプロセスでログイン画面を確認します。Web起動時にDB権限と各テーブルのポリシーを検査します。マイグレーション、家庭の初期招待、全家庭の月締め、バックアップはWebから独立した運用者用の権限で実行します。バックアップは全家庭を含むため、閲覧できるのは管理者に限ります。

## 分離の検証

PostgreSQLのテストは `python manage.py test` で実行します。テスト専用DBと一時ロールを作れる検証用のユーザーが必要です。テストはWebの権限に切り替えて、家庭条件を省いた検索・更新、新規登録、子どもの報告、親の承認、支払いを確認します。

家庭IDはサーバーが署名を確認したセッションや招待から設定します。ログインの照合時は入力メールに対応する家庭をトランザクション内で解決し、失敗時はその変更を取り消します。Webサーバーのコード、DB管理者、バックアップ管理者は信頼境界の内側です。
