# お手伝い帳

家族のスマホでお手伝いの報告、承認、お小遣いの精算を管理するWebアプリです。親が登録したお手伝いを子どもが報告し、親が承認すると1ポイント＝1円で加算します。

- 同じ子ども・同じお手伝いは4時間以上空け、日本時間の1日につき3回まで報告できます。
- 子どもは承認待ちの報告を取り消せます。親は理由を添えて差し戻せます。
- 前月21日から当月20日までの承認分をまとめ、21日から月末までに支払います。親は現金を渡した後、名前と金額を確認して記録します。
- きょうだいには名前と今期の合計だけを表示します。各自の履歴と精算の詳細は本人と親が確認できます。

[設計と画面の仕様](docs/design.md)

## 画面レビュー

テンプレートはDjangoがログイン情報とDBの値を埋め込んでからブラウザーに返します。見た目だけ確認する場合は[支払い確認画面の実例](docs/payment-preview.jpg)を開いてください。操作する場合は、以下の仮想環境と依存パッケージを用意し、`.venv/bin/python scripts/preview.py` を実行します。表示されたURLとログイン情報で、架空のデータを使った親・子どもの画面を試せます。終了はCtrl+Cです。

## 手元で起動

Python 3.13を想定しています。開発モードではSQLiteを使用します。

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
export DJANGO_DEV=1
python manage.py migrate
python manage.py add_member parent parent --name 親
python manage.py add_member child child1 --name そら
python manage.py add_member child child2 --name あお
python manage.py add_member child child3 --name はる
python manage.py runserver
```

各アカウントのパスワードは対話入力です。ブラウザーで http://127.0.0.1:8000/ を開き、親でログインして「お手伝い」から最初の項目を登録してください。スマホではHTTPSで開き、ブラウザーのホーム画面への追加を使えます。

## 軽量VMで動かす

家族のスマホ → 自宅VMのHTTPS → 同じVMのGunicorn／Django・WhiteNoise → 同じVMのPostgreSQL、という経路です。ログイン、セッション、ポイント履歴、画像、CSS、JavaScript、PWAのマニフェストはすべて自宅VMが提供します。GitHubはソースコードの保管先です。

独自ドメインのAレコードを自宅の固定IPv4に向け、既存のHTTPS公開経路からこのVMに接続します。PostgreSQLはループバックで待ち受けます。アプリ用DBとその所有ユーザーを用意し、.env.example を .env にコピーして認証情報とドメインを設定してください。DJANGO_SECRET_KEY には新しいランダムな値を指定します。以下はアプリのディレクトリで実行します。

```sh
chmod 600 .env
unset DJANGO_DEV
set -a
. ./.env
set +a
.venv/bin/python manage.py migrate
.venv/bin/python manage.py collectstatic --noinput
.venv/bin/gunicorn --bind 127.0.0.1:8000 config.wsgi:application
```

アカウントの作成方法は開発時と共通です。既存のHTTPSリバースプロキシからこのアドレスに接続し、元のHostを渡し、X-Forwarded-Protoをプロキシ側でhttpsに上書きします。GunicornはVMのサービスとして起動します。[同じVMに置くNginxの設定例](deploy/nginx.conf.example)では、ページと静的ファイルを同じドメインから配信します。既存のドメイン名と証明書パスに合わせてください。

## 締め処理とテスト

精算一覧を開くと終了済みの期間を自動で確定します。無人でも確定させるには、毎日1回、アプリと同じ環境変数で次のコマンドを実行します。停止期間があっても、次回の実行で追いつきます。

```sh
.venv/bin/python manage.py close_months
```

開発環境のテストは `DJANGO_DEV=1 .venv/bin/python manage.py test` で実行します。行ロックを含む全テストには、検証用PostgreSQLを使い、PGDATABASE、PGUSER、PGHOSTなどを設定してください。テスト用DBを作成できるユーザーが必要です。

## メールアドレスでの登録

最初の親用の登録リンクは、サーバーで `python manage.py invite_parent 親のメールアドレス` を実行し、表示されたパスを本番のHTTPSドメインに続けて開きます。親はホームの「子どもを招待」から各自のアドレスに招待リンクを発行できます。表示名とパスワードを設定すると、そのアドレスでログインできます。招待リンクは1回限り、有効期間は3日です。

招待リンクは親が直接本人に渡せます。SMTPからも送りたい場合は、運用環境で SMTP_HOST、SMTP_PORT、SMTP_FROM、必要に応じて SMTP_USER・SMTP_PASSWORD と SMTP_STARTTLS=1 または SMTP_SSL=1 を設定してください。
