# ChronoWire JP — Gemini API × Cloudflare Pages 自動更新ニュースサイト

Gemini API（**Google検索グラウンディング / Google Search Grounding** 有効）を用いて1日2回（JST 07:00 / 16:00）最新ニュースを自動収集・解説し、GitHub Actions経由で **Cloudflare Pages** 上に静的Webサイトとして自動公開・更新するプロジェクト一式です。

---

## 主な特徴

- **Astro 静的サイト生成（Static Output）**：`src/content/news/` 配下の `.md` ファイルを Astro Content Collections で型安全に読み込み、高速な一覧・詳細ページを静的ビルドします。
- **Google検索グラウンディング連携（`google-genai` 公式SDK）**：リアルタイムのGoogle検索結果に基づいて記事を生成し、`grounding_metadata` に含まれる出典URLを本文中および記事末尾の「参考リンク・出典」一覧へ自動整形します。
- **プロンプト外部ファイル管理**：収集ジャンルや文体・構成は [`scripts/prompt.txt`](./scripts/prompt.txt) を編集するだけで自由に変更可能です。
- **ニュースメディア風レスポンシブUI**：メインカラー `#2A5C91`・アクセントカラー `#B32428` を基調としたPC・スマホ両対応デザイン。トップページでの**新着降順表示**・**タグ絞り込み機能**、詳細ページでの**見出し・箇条書き・テーブル・引用の整形表示**および**外部リンクの別タブ遷移**に対応しています。

---

## ディレクトリ構成

```text
.
├── .github/
│   └── workflows/
│       └── update-news.yml       # 1日2回定時更新 + 定刻反映同期 (workflow_dispatch / schedule)
├── cron-worker/                  # 定刻ジャスト起動用 Cloudflare Cron Worker（無料枠）
│   ├── src/index.mjs             # 06:56 / 15:56 JST に workflow_dispatch を呼び出すハンドラ
│   ├── package.json
│   └── wrangler.jsonc            # Cron Triggers 設定 ('56 21 * * *', '56 6 * * *')
├── public/
│   └── favicon.svg               # サイトアイコン
├── scripts/
│   ├── fetch_news.py             # Gemini API ニュース収集・Markdown生成スクリプト
│   ├── prompt.txt                # 編集可能なシステムプロンプト／執筆指示書
│   └── requirements.txt          # Python 依存パッケージ (google-genai, PyYAML)
├── src/
│   ├── components/
│   │   ├── Header.astro          # ヘッダー（配信スケジュール表示付き）
│   │   ├── Footer.astro          # フッター
│   │   └── NewsCard.astro        # トップページ記事カード
│   ├── content/
│   │   └── news/                 # 自動生成される記事 Markdown (YYYY-MM-DD-HHMM.md)
│   │       ├── 2026-12-18-0800.md  # 動作確認用ダミー記事①
│   │       └── 2026-12-18-1300.md  # 動作確認用ダミー記事②
│   ├── layouts/
│   │   └── BaseLayout.astro      # 共通レイアウト・SEOメタタグ
│   ├── pages/
│   │   ├── index.astro           # トップページ（降順一覧＋タグ絞り込み）
│   │   └── news/
│   │       └── [id].astro        # 記事詳細ページ
│   ├── styles/
│   │   └── global.css            # デザインシステム（#2A5C91 / #B32428）
│   ├── utils/
│   │   └── date.ts               # 日本時間（JST）日時フォーマット処理
│   ├── consts.ts                 # サイト名・説明文などの定数管理
│   └── content.config.ts         # Astro Content Collections スキーマ定義
├── .node-version                 # Cloudflare Pages 用 Node.js バージョン指定 (22)
├── astro.config.mjs              # Astro 設定（静的出力モード・外部リンク別タブ設定）
└── package.json
```

---

## ① ローカルでのスクリプトテスト・表示確認方法

### 前提環境

- **Node.js**：v22 以上
- **Python**：3.10 以上（3.12 推奨）
- **Gemini API キー**：[Google AI Studio](https://aistudio.google.com/apikey) で取得

### 1. フロントエンド（Astro）のローカル起動

```bash
# Node.js パッケージのインストール
npm install

# 開発サーバーの起動（ダミー記事2件の見た目・タグ絞り込みを確認できます）
npm run dev
```

起動後、ブラウザで `http://localhost:4321` を開くとトップページおよび記事詳細ページを確認できます。

本番と同じ静的ビルドをテストする場合は以下を実行します。

```bash
npm run build
npm run preview
```

### 2. Pythonスクリプト（`scripts/fetch_news.py`）のセットアップ

```bash
# Python 仮想環境の作成と有効化
python3 -m venv .venv
source .venv/bin/activate   # Windows (PowerShell) の場合: .venv\Scripts\Activate.ps1

# 依存パッケージのインストール
pip install -r scripts/requirements.txt
```

### 3. APIキーなしでの事前整形テスト（`--dry-run`）

APIキーを設定する前に、プロンプト読み込み・YAML Frontmatter整形・グラウンディング出典リンク付与の動作をモックデータで確認できます（ファイル書き込みは行われません）。

```bash
python scripts/fetch_news.py --dry-run
```

### 4. 実際の Gemini API を使ったニュース生成テスト

環境変数 `GEMINI_API_KEY` を設定してスクリプトを実行すると、`src/content/news/YYYY-MM-DD-HHMM.md`（JST基準）に最新ニュース記事が生成されます。

```bash
# APIキーを環境変数に設定
export GEMINI_API_KEY="AIzaSy..."   # Windows (PowerShell): $env:GEMINI_API_KEY="AIzaSy..."

# ニュース記事を自動収集・生成
python scripts/fetch_news.py
```

モデルを一時的に切り替えて試したい場合は、環境変数 `GEMINI_MODEL` または `--model` 引数を指定できます（常時変更したい場合は `scripts/fetch_news.py` 先頭の `DEFAULT_MODEL` 定数を編集してください）。

```bash
GEMINI_MODEL="gemini-4-hydrogen" python scripts/fetch_news.py
# または
python scripts/fetch_news.py --model gemini-3.8-flash
```

生成後、`npm run dev` で起動中の画面をリロードすると新しい記事がトップページの最上部に追加されます。

---

## ② GitHub Secretsへの `GEMINI_API_KEY` 登録手順

GitHub Actions から Gemini API を安全に呼び出すため、リポジトリの Secrets に APIキーを登録します。

### ステップ 1：GitHub リポジトリへコードをプッシュ

このプロジェクト一式をご自身の GitHub リポジトリ（Public / Private どちらでも可）へ push します。

### ステップ 2：Repository Secret の登録

1. GitHub 上で対象リポジトリのページを開き、上部タブの **[Settings]** をクリックします。
2. 左サイドバーの **[Secrets and variables]** > **[Actions]** を開きます。
3. **[New repository secret]** ボタンをクリックします。
4. 以下の内容を入力して **[Add secret]** をクリックします。
   - **Name**：`GEMINI_API_KEY`
   - **Secret**：Google AI Studio で取得した Gemini API キー文字列

### ステップ 3：GitHub Actions の権限確認と手動実行テスト

`.github/workflows/update-news.yml` には `permissions: contents: write` を設定済みですが、念のためリポジトリ設定も確認してください。

1. リポジトリの **[Settings]** > **[Actions]** > **[General]** を開きます。
2. ページ下部の **Workflow permissions** が **Read and write permissions** になっていることを確認します（変更した場合は Save）。
3. 上部タブの **[Actions]** を開き、左一覧から **[Update News with Gemini API]** を選択します。
4. 右側の **[Run workflow]** ドロップダウンを開き、緑色の **[Run workflow]** ボタンを押して手動実行（`workflow_dispatch`）をテストします。
5. ジョブが緑色のチェック（成功）になり、`src/content/news/` に新しい `YYYY-MM-DD-HHMM.md` が自動コミットされていれば完了です。

> **定時実行スケジュールと定刻ジャスト反映の仕組み**  
> 本プロジェクトでは **毎日 07:00 / 16:00（JST）ジャスト** に本番サイトの更新が完了するよう、以下の3段階で制御しています。
> 1. **定刻4分前の事前起動**：**JST 06:56**（UTC `21:56` / `'56 21 * * *'`）および **JST 15:56**（UTC `06:56` / `'56 6 * * *'`）にジョブを開始し、Gemini API による検索・執筆（約1.5〜2.5分）を事前に完了させます。
> 2. **公開タイムスタンプの定刻固定**：記事ファイル名（`YYYY-MM-DD-0700.md` / `YYYY-MM-DD-1600.md`）および記事日時は `07:00` / `16:00` ジャストに揃えられ、遅れて起動したバックアップ `schedule` ジョブの二重実行も自動スキップされます。
> 3. **Cloudflare Pages ビルド時間を逆算した定刻同期 push**：記事生成が早く終わった場合でも定刻55秒前（`06:59:05` / `15:59:05` JST）まで待機してから `git push` するため、Cloudflare Pages のビルド完了（約50〜55秒）が **07:00 / 16:00 ジャスト** に揃います。
>
> ※GitHub Actions 標準の `on: schedule` は共有キューの混雑で数時間の遅延が起きるため、下記の **④ Cloudflare Cron Worker** を有効化することで秒単位の定刻起動になります。

---

## ③ Cloudflare PagesとGitHubの連携手順

GitHub リポジトリに新しいニュース記事（`.md`）がコミットされるたびに、Cloudflare Pages が自動で Astro をビルドしてサイトを公開・更新します。

### ステップ 1：Cloudflare ダッシュボードから GitHub リポジトリを接続

1. [Cloudflare ダッシュボード](https://dash.cloudflare.com/) にログインします。
2. 左メニューの **[Workers & Pages]**（または **[Compute (Workers)]** > **[Workers & Pages]**）を開き、**[Create]**（作成）をクリックします。
3. 画面下部の **「Looking to deploy Pages? Get started」** から **[Pages]** 作成画面に進み、**[Import an existing Git repository]** をクリックします。
4. GitHub アカウントを連携し、作成したニュースサイトのリポジトリを選択して **[Begin setup]** をクリックします。

### ステップ 2：ビルド設定の入力

**Set up builds and deployments（ビルドとデプロイの設定）** 画面で以下を設定します。

| 項目 | 設定値 |
| :--- | :--- |
| **Project name** | 任意のプロジェクト名（`*.pages.dev` のサブドメインになります） |
| **Production branch** | `main`（お使いのデフォルトブランチ名） |
| **Framework preset** | `Astro` |
| **Build command** | `npm run build` |
| **Build output directory** | `dist` |

> **Node.js バージョンについて**  
> リポジトリ直下に [`.node-version`](./.node-version)（`22`）を配置しているため Cloudflare Pages は自動的に Node.js 22 系を使用します。もしビルド環境変数で明示したい場合は、**Environment variables (optional)** に `NODE_VERSION` = `22` を追加してください。  
> ※ニュース収集は GitHub Actions 側で完結するため、Cloudflare Pages 側に `GEMINI_API_KEY` を設定する必要はありません。

### ステップ 3：デプロイ完了と自動更新の確認

1. **[Save and Deploy]** をクリックすると初回ビルドが開始され、1〜2分ほどで `https://<プロジェクト名>.pages.dev` にサイトが公開されます。
2. 以降は GitHub Actions が1日2回 `src/content/news/YYYY-MM-DD-HHMM.md` を自動コミット＆プッシュするたびに、Cloudflare Pages が変更を検知して自動的に再ビルド・エッジ配信を更新します。

---

## ④ 定刻ジャスト反映（07:00 / 16:00 JST）の有効化手順（Cloudflare Cron Worker）

GitHub Actions 標準の `schedule` は数時間の起動遅延が発生するため、リポジトリ同梱の [`cron-worker/`](./cron-worker/) を Cloudflare Workers（無料枠）にデプロイして `workflow_dispatch` API を定刻呼び出しします。

### ステップ 1：GitHub の Fine-grained Personal Access Token を発行

1. GitHub の **[Fine-grained personal access tokens 作成画面](https://github.com/settings/personal-access-tokens/new)** を開きます。
2. 以下のように最小権限で設定して **[Generate token]** を押し、表示されたトークン（`github_pat_...`）をコピーします。
   - **Token name**：`chronowire-jp-cron`
   - **Expiration**：任意（例：1年 / No expiration）
   - **Repository access**：**Only select repositories** を選び、`chronowire-jp` を選択
   - **Permissions** > **Repository permissions** > **Actions**：**Read and write** を選択（他はすべてアクセス権なしでOK）

### ステップ 2：Cloudflare Workers に `cron-worker` をデプロイ

1. Cloudflare ダッシュボードの **[Workers & Pages]** > **[Create application]** を開きます。
2. **Workers** タブのまま **[Import a repository]** を選択し、`chronowire-jp` リポジトリを選びます。
3. 設定画面で以下を入力して **[Create and deploy]** をクリックします（[`cron-worker/wrangler.jsonc`](./cron-worker/wrangler.jsonc) の Cron 設定 `56 21 * * *` / `56 6 * * *` が自動登録されます）。
   - **Project name**：`chronowire-jp-cron`
   - **Build command**：空欄のまま
   - **Deploy command**：`npx wrangler deploy`（デフォルトのまま）
   - **Advanced settings** を開き、**Root directory** に `cron-worker` と入力

### ステップ 3：Worker に `GITHUB_PAT` シークレットを登録

1. デプロイされた `chronowire-jp-cron` の管理画面で **[Settings]** タブを開きます。
2. **Variables and Secrets** の **[+ Add]** をクリックします。
3. 以下を入力して **[Deploy]**（保存）します。
   - **Type**：`Secret`
   - **Variable name**：`GITHUB_PAT`
   - **Value**：ステップ1で発行した GitHub トークン（`github_pat_...`）
4. 発行された `*.workers.dev` のURLにアクセスし、`"github_pat_configured": true` と表示されれば設定完了です。

---

## カスタマイズガイド

- **サイト名・説明文の変更**：[`src/consts.ts`](./src/consts.ts) の `SITE_TITLE`・`SITE_TAGLINE`・`SITE_DESCRIPTION` を編集します。
- **収集するニュースジャンルや文体の変更**：[`scripts/prompt.txt`](./scripts/prompt.txt) を編集します。
- **Gemini モデル・思考レベルの変更**：[`scripts/fetch_news.py`](./scripts/fetch_news.py) 冒頭の `DEFAULT_MODEL`（初期値: `gemini-helium`）および `DEFAULT_THINKING_LEVEL`（初期値: `MEDIUM`）を編集します。
