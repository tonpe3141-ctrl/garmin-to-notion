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
| 公開ダッシュボード（固定 URL） | `https://tonpe3141-ctrl.github.io/garmin-to-notion/` |

## 自動実行スケジュール（Mac が閉じていても稼働）

1. **Garmin データ同期（`Running Log`）**: `.github/workflows/sync_garmin_to_notion.yml`
   - GitHub Actions 予約実行: `8:23 / 9:23 / 10:23 / 11:23 JST`（最初に成功した 1 回のみ取得し、Google ドライブを更新）
2. **ダッシュボード生成・公開（`Publish Dashboard`）**: `.github/workflows/publish_dashboard.yml`
   - 連動実行: `Running Log` 完了時に自動起動
   - 定時予備: 毎日 `12:17 JST`（`03:17 UTC`、`:00` の混雑を回避）
   - 処理内容（`scripts/generate_daily_dashboard.py`）:
     - Google ドライブ（ドキュメント＋スプレッドシート）と前回公開ページのデータを取得
     - `docs/athlete_profile.md` **全文** を渡して Gemini API（`gemini-3.5-flash-lite`、混雑・タイムアウト時はフォールバックモデルへ自動切替）で日次講評・翌日メニュー・7日予定を生成
     - Google Search Grounding で曜日テーマに沿った実在するランニング記事を `news` として取得
     - 過去のラン履歴（スプレッドシート生データ＋前回までの AI 評価済みエントリ）を `DATA.history` に統合し、`week`（直近7日・前週・当月累計）を機械的に再計算
     - `scripts/splice_dashboard.js` で原本 `dashboard/index.html` に差し込み、`scripts/check_dashboard.js` 検証通過後に GitHub Pages へデプロイ

## 体感メモ・プライバシーの補足

- **体感メモ**: GitHub Pages 上ではブラウザ内（`localStorage`）に保存されます。別端末や AI への共有が必要な場合はチャットで一言メモを渡してください。
- **公開設定**: 現在の GitHub Pages は `public: true` です。健康データの外部公開が気になる場合は、GitHub Pages Private 化・Cloudflare Access・Artifact 閲覧運用等への切り替えを検討してください。

## 回答・講評時の決まり

- ドキュメント先頭の `最終更新: YYYY-MM-DD HH:MM JST` を必ず確認し、今日（JST）より前なら「データが古い」と冒頭に明記する。
- ログに無い数字は推測で埋めない。上下動は cm としてそのまま読む（×10 しない）。
- 心拍を主、ペースを従に評価し、甘く評価しない。痛みがあれば休養かごく軽いジョグにする。
