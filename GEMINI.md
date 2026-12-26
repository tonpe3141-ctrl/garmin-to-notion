# Gemini ランニングコーチ運用ガイド

このリポジトリは Claude 環境から **Gemini 環境（GitHub Actions + GitHub Pages）** へ移行したランニングコーチの仕組みです。
質問への回答・講評・ダッシュボード更新は、記憶や推測ではなく以下の最新データと正本を参照してください。

## データの正（唯一の正）

| 知りたいこと | 参照先 |
|---|---|
| 目標レース・目標タイム・ペースゾーン・ロードマップ・負荷の調整 | `docs/athlete_profile.md`（唯一の正） |
| 練習種別の判定基準・評価軸 | `docs/claude_project_running_instructions.md` |
| 直近の走り・ラップ・睡眠/HRV/ボディバッテリー・レース予測 | Google ドライブ「Garmin Running Log (Document)」(`1OnOX6UxztuNBqixW8g8-N8YljathVDJ26HboLNdQISU`) |
| 4週より前の全活動・日次の健康データ・週次推移 | Google ドライブ「Garmin Running Log」スプレッドシート (`1WHPNLA2xdDOHBB4aUMVaQyzOnSFZg0Xl-qFLwVLTc_Y`) |
| 公開ダッシュボード（固定 URL） | `https://tonpe3141-ctrl.github.io/ai-running-coach/` |

## 自動実行スケジュール（Mac が閉じていても稼働・サブスク枠）

1. **Garmin 同期キック（Antigravity Cloud Automations）**:
   - 毎朝 `8:12 / 10:12 JST` に自動起動し、`gh workflow run sync_garmin_to_notion.yml -f skip_if_done=true` を実行
   - GitHub Actions（`.github/workflows/sync_garmin_to_notion.yml`）の予約実行（`8:23 / 9:23 / 10:23 / 11:23 JST`）も予備として稼働（最初に成功した 1 回のみ Garmin から取得し、Google ドライブを更新）
2. **日次ランニングコーチ分析・公開（Antigravity Cloud Automations）**:
   - 毎日 `12:00 JST` に **Google AI サブスク枠（`GEMINI_API_KEY` 不要）** で自動起動
   - 処理内容（`scripts/antigravity_publish.py`）:
     - `gdocs` / `gsheets` プラグインで Google ドライブ（ドキュメント＋スプレッドシート）を取得し、前回公開データと統合・事前集計（`prepare`）
     - `docs/athlete_profile.md` と `docs/claude_project_running_instructions.md` を参照して日次講評・翌日メニュー・7日予定を生成
     - Web 検索で曜日テーマに沿った実在するランニング記事を `news` として取得（見つからない日は `null`）
     - `scripts/splice_dashboard.js`（＋`check_dashboard.js` 検証）と `scripts/export_widget_data.js --json` で `index.html` と `widget.json` を生成し、`gh-pages` ブランチへ push（`publish --push`）
3. **GitHub Pages デプロイ（`Publish Dashboard`）**: `.github/workflows/publish_dashboard.yml`
   - `gh-pages` ブランチへの push をトリガーに `https://tonpe3141-ctrl.github.io/ai-running-coach/` へ自動デプロイ（API キー不要）

## 体感メモ・プライバシーの補足

- **体感メモ**: GitHub Pages 上ではブラウザ内（`localStorage`）に保存されます。別端末や AI への共有が必要な場合はチャットで一言メモを渡してください。
- **公開設定**: 現在の GitHub Pages は `public: true` です。健康データの外部公開が気になる場合は、GitHub Pages Private 化・Cloudflare Access・Artifact 閲覧運用等への切り替えを検討してください。

## 回答・講評時の決まり

- ドキュメント先頭の `最終更新: YYYY-MM-DD HH:MM JST` を必ず確認し、今日（JST）より前なら「データが古い」と冒頭に明記する。
- ログに無い数字は推測で埋めない。上下動は cm としてそのまま読む（×10 しない）。
- 心拍を主、ペースを従に評価し、甘く評価しない。痛みがあれば休養かごく軽いジョグにする。
