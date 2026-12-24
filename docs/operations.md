# 配置・家族の招待・運用

## 軽量VMで動かす

家族のスマホ → 自宅VMのHTTPS → 同じVMのGunicorn／Django・WhiteNoise → 同じVMのPostgreSQL、という経路です。ログイン、セッション、ポイント履歴、画像、CSS、JavaScript、PWAのマニフェストはすべて自宅VMが提供します。GitHubはソースコードの保管先です。

独自ドメインのAレコードを自宅の固定IPv4に向け、既存のHTTPS公開経路からこのVMに接続します。Web用には行レベルセキュリティが有効な非所有者ロールを使います。[DB権限と配置手順](../deploy/postgres.md)を参照してください。PostgreSQLはローカル接続で利用します。アプリ用DBとその所有ユーザーを用意し、.env.example を .env にコピーして認証情報とドメインを設定してください。DJANGO_SECRET_KEY には新しいランダムな値を指定します。以下はアプリのディレクトリで実行します。

```sh
chmod 600 .env
unset DJANGO_DEV
set -a
. ./.env
set +a
.venv/bin/python manage.py migrate
.venv/bin/python manage.py collectstatic --noinput
# Webサービスは別の非所有者ロールで起動する（../deploy/postgres.md）。
```

アカウントの作成方法は開発時と共通です。既存のHTTPSリバースプロキシからこのアドレスに接続し、元のHostを渡し、X-Forwarded-Protoをプロキシ側でhttpsに上書きします。GunicornはVMのサービスとして起動します。[同じVMに置くNginxの設定例](../deploy/nginx.conf.example)では、ページと静的ファイルを同じドメインから配信します。既存のドメイン名と証明書パスに合わせてください。

## 締め処理とテスト

精算一覧を開くと終了済みの期間を自動で確定します。無人でも確定させるには、毎日1回、運用者用のDB権限で次のコマンドを実行します。停止期間があっても、次回の実行で追いつきます。

```sh
.venv/bin/python manage.py close_months
```

開発環境のテストは `DJANGO_DEV=1 .venv/bin/python manage.py test` で実行します。行ロックを含む全テストには、検証用PostgreSQLを使い、PGDATABASE、PGUSER、PGHOSTなどを設定してください。テスト用DBを作成できるユーザーが必要です。

## 別の家庭を招待する

運営者が保護者のメールアドレスを確認し、アプリVMで次を実行します。家庭ごとに異なる英数字のコードを指定し、出力されたパスを本番URLにつなげて、その保護者に渡します。

```sh
python manage.py invite_parent parent@example.org --household family-02
```

その家庭の最初の親は、招待先に届くメールで登録します。子どもは親のホームから招待します。家庭と権限は招待に記録され、登録時にサーバーが引き継ぎます。お手伝い、承認、精算、きょうだいのポイントは家庭ごとに分かれます。以前から利用している家庭のコードは `home` です。

## メールアドレスの本人確認

最初の親には `python manage.py invite_parent 親のメールアドレス` で登録の開始リンクを発行します。その画面で「確認メールを送る」を押し、受信箱に届いたリンクから表示名とパスワードを登録します。親はホームの「子どもを招待」から、子どものアドレスに確認メールを送れます。メール内のリンクは30分間・登録1回限りです。再送は1分後から可能で、新しいメールを送ると以前の確認リンクは無効になります。

従来の登録済みアカウントも、メールアドレスがある場合は初回の利用時に本人確認を行います。認証メールを別の端末で開いた場合は、確認後、元の端末でホームを開いてください。ログインにはメールアドレスとパスワードを使います。メールアドレスは大文字・小文字を区別せず、1アドレスにつき1アカウントです。表示名は家族内で重複できます。

送信用SMTPは `SMTP_HOST`、`SMTP_PORT`、`SMTP_FROM` で設定します。VM内のPostfixを利用する場合は接続先をループバックに限定します。外部SMTPを使う場合は必要に応じて `SMTP_USER`、`SMTP_PASSWORD` と `SMTP_STARTTLS` または `SMTP_SSL` を設定してください。既存利用者への段階導入中だけ `VERIFY_EXISTING_EMAIL=0` を使用できます。新規登録は常にメール確認が必要です。

## 親の二段階認証とスマホ検証

配備済みのDBに新しいマイグレーションと `deploy/postgres-web-grants.sql` を適用します。親に必須とする環境では `PARENT_MFA_REQUIRED=1` と環境固有の `MFA_ENCRYPTION_KEY` を設定します。暗号化鍵は `cryptography.fernet.Fernet.generate_key()` で生成し、Webプロセスと運用者が利用できる秘密設定と管理者用バックアップに保存します。

スマホ向けテストは独立したHTTPSホスト、DB、OSユーザー、秘密鍵を使います。`APP_ENVIRONMENT=staging` でテスト表記を付け、`DJANGO_DEV` は無効のまま運用します。テスト用受信箱は公開せず、初回招待から本人のメールで登録します。新規登録したブラウザーでログインし、認証アプリにQRまたは手入力キーを登録して6桁コードを確認します。

親が端末を紛失した場合は、運営者が本人確認のうえで対象環境の管理者権限で `python manage.py reset_parent_mfa 親のメールアドレス` を実行します。必須設定の環境では次回の利用にパスワード、メールでの再確認、新しい認証端末の登録が必要です。
