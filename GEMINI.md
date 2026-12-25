# Gemini ランニングコーチ運用ガイド

このリポジトリは Claude 環境から **Gemini 環境**へ移行したランニングコーチの仕組みです。
質問への回答・講評・ニュース配信は、記憶や推測ではなく以下の最新データと正本を参照してください。

## データの正（唯一の正）

| 知りたいこと | 参照先 |
|---|---|
| 目標レース・目標タイム・ペースゾーン・ロードマップ・負荷の調整 | `docs/athlete_profile.md`（唯一の正） |
| 練習種別の判定基準・評価軸 | `docs/claude_project_running_instructions.md` |
| 直近の走り・ラップ・睡眠/HRV/ボディバッテリー・レース予測 | Google ドライブ「Garmin Running Log (Document)」(`1OnOX6UxztuNBqixW8g8-N8YljathVDJ26HboLNdQISU`) |
| 4週より前の全活動・日次の健康データ・週次推移 | Google ドライブ「Garmin Running Log」スプレッドシート (`1WHPNLA2xdDOHBB4aUMVaQyzOnSFZg0Xl-qFLwVLTc_Y`) |

## Gemini でのスケジュール（2026-12-26 移行・改訂）

- **毎日の講評**: 毎日 12:00 ごろ (JST) — ドライブの「Garmin Running Log (Document)」と最新プロファイル前提で講評・明日のメニュー・7日予定を出力
- **ランニング便り**: 毎週 月・木曜 19:45 ごろ (JST) — 最新ニュース・研究を調査して深掘り4〜7本・短信5〜10件を配信

## 移行後の構成と注意点

- **Garmin データの毎朝同期**: GitHub Actions（`.github/workflows/sync_garmin_to_notion.yml`）が引き続き Google ドライブのドキュメントとスプレッドシートを更新します。
  - Claude 時代は Routine「Garmin 同期キック」が 8:12 / 10:12 JST に `workflow_dispatch` で起動していましたが、Claude を停止すると **GitHub の予約実行（8:23 / 9:23 / 10:23 / 11:23 JST）のみ**になります。遅延や未実行が続く場合は、手動実行（Actions タブ → Run workflow）または別手段（macOS の `cron`/`launchd` や GAS 等）でのキックをご検討ください。
  - 最新コミット（`e479fbc`）で追加された Claude の Routine API 起動処理（`CLAUDE_FIRE_COACH_URL`）はローカルの `.github/workflows/sync_garmin_to_notion.yml` から削除済みです（GitHub へ反映するにはコミット・プッシュが必要です）。
- **ダッシュボード**: GitHub の `dashboard/index.html` **原本を土台**に最新データを差し込んで表示します（別デザインの再構築はしない）。体感メモ（脚の張り・痛み・補強の有無）はチャットで一言メモを返すか、ダッシュボード上のブラウザ内保存で記録します。
- **Claude と動作が異なる点（注意点）**:
  - Gemini の定期スケジュールはチャットへ講評を届ける仕組みのため、Claude Artifact のような「1つの固定URLを毎日自動で上書き更新し続ける」動作と、端末間のデータベース共有（過去の評価履歴・体感メモの自動引き継ぎ）はそのままではできません。
  - 毎日のダッシュボード更新が必要なときはチャットで依頼するか、Google ドライブ上の最新ログを都度読み込む運用になります。

## 回答・講評時の決まり

- ドキュメント先頭の `最終更新: YYYY-MM-DD HH:MM JST` を必ず確認し、今日（JST）より前なら「データが古い」と冒頭に明記する。
- ログに無い数字は推測で埋めない。上下動は cm としてそのまま読む（×10 しない）。
- 心拍を主、ペースを従に評価し、甘く評価しない。痛みがあれば休養かごく軽いジョグにする。
