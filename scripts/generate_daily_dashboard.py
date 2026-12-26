#!/usr/bin/env python3
"""
Googleドライブ「Garmin Running Log (Document)」と docs/athlete_profile.md を読み込み、
Gemini API でダッシュボード用 DATA ブロックを生成して public/index.html をビルドする。

必要な環境変数:
  - GEMINI_API_KEY               : Gemini API キー（GitHub Secrets に登録）
  - GOOGLE_SERVICE_ACCOUNT_JSON  : 既存ワークフローと同じサービスアカウント JSON
  - DRIVE_LOG_DOC_ID             : 省略可（既定: 1OnOX6UxztuNBqixW8g8-N8YljathVDJ26HboLNdQISU）
  - GEMINI_MODEL                 : 省略可（既定: gemini-2.5-flash）
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DOC_ID = "1OnOX6UxztuNBqixW8g8-N8YljathVDJ26HboLNdQISU"
DEFAULT_MODEL = "gemini-3.5-flash-lite"
JST = timezone(timedelta(hours=9))


def read_drive_doc_text(doc_id: str, sa_json_str: str) -> str:
    """既存のサービスアカウント認証で Google ドキュメント本文をプレーンテキスト取得する。"""
    from google.oauth2 import service_account
    from googleapiclient.discovery import build

    info = json.loads(sa_json_str)
    creds = service_account.Credentials.from_service_account_info(
        info, scopes=["https://www.googleapis.com/auth/drive.readonly"]
    )
    drive = build("drive", "v3", credentials=creds, cache_discovery=False)
    data = drive.files().export(fileId=doc_id, mimeType="text/plain").execute()
    return data.decode("utf-8", errors="replace")


def call_gemini_json(api_key: str, model: str, prompt: str) -> dict:
    """Gemini API を REST 呼び出しし、構造化 JSON を返す。"""
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
        },
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        err = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Gemini API HTTP {e.code}: {err[:500]}") from e

    text = body["candidates"][0]["content"]["parts"][0]["text"]
    return json.loads(text)


def build_prompt(now_jst: datetime, doc_text: str, profile_text: str) -> str:
    today_str = now_jst.strftime("%Y-%m-%d")
    dow_ja = ["月", "火", "水", "木", "金", "土", "日"][now_jst.weekday()]
    tomorrow_dt = now_jst + timedelta(days=1)
    tomorrow_str = tomorrow_dt.strftime("%Y-%m-%d")
    tomorrow_dow = ["月", "火", "水", "木", "金", "土", "日"][tomorrow_dt.weekday()]
    gen_at = now_jst.strftime("%Y-%m-%d %H:%M JST")

    return f"""あなたは専属ランニングコーチです。以下の「athlete_profile.md」と「Garmin Running Log」だけを使い、
dashboard/index.html の `const DATA = ...` にそのまま差し込む JSON オブジェクトを1つだけ返してください。

【絶対ルール】
- ログに無い数字は絶対に作らない・推測しない。欠測や途中値は null にする。
- ログ先頭の「最終更新: YYYY-MM-DD HH:MM JST」が今日（{today_str}）でなければ、
  `meta.sourceFresh` を `false` にし、`today.verdict` を `"—"`、`today.verdictLabel` を `"データ未更新"` にして、今日の走りは分からないものとして扱う。
- 当日のボディバッテリー・ストレス・歩数は途中値なので判定に使わず、`health.days` の該当日は null にする。
- 上下動は cm のまま扱う（×10 しない）。
- 心拍を主、ペースを従に厳しく評価する。痛みがあれば休養かごく軽いジョグにする。
- `race` / `tuneup` / `phase` は athlete_profile.md を正とする。
- Markdown のコードフェンスや説明文は付けず、純粋な JSON オブジェクトのみ返す。

【現在日時】
{gen_at}（{today_str} {dow_ja}曜） / 明日: {tomorrow_str}（{tomorrow_dow}曜）

【出力 JSON スキーマ（必須キー）】
{{
  "meta": {{ "generatedAt": "{gen_at}", "sourceUpdatedAt": "ログ先頭の最終更新日時", "sourceFresh": true/false }},
  "news": {{ "theme": "...", "kind": "...", "title": "...", "source": "...", "url": "", "published": "YYYY-MM", "summary": "...", "takeaway": "..." }},
  "race": {{ "name": "...", "date": "YYYY-MM-DD", "goal": "...", "pace": "...", "daysLeft": 数値 }},
  "tuneup": {{ "name": "...", "date": "YYYY-MM-DD", "daysLeft": 数値 }},
  "phase": {{ "name": "...", "window": "...", "policy": "...", "weeklyTarget": "..." }},
  "today": {{
    "date": "{today_str}", "dow": "{dow_ja}", "type": "E|M|T|R|S|休養日",
    "verdict": "◎|○|△|✕|—", "verdictLabel": "...",
    "plan": {{ "title": "...", "km": 数値 }},
    "headline": "...",
    "points": [ {{ "tone": "good|bad|note", "label": "...", "text": "..." }} ],
    "stats": [ {{ "label": "...", "value": "...", "sub": "..." }} ],
    "effect": "...",
    "laps": [ {{ "n": 1, "km": 1.0, "pace": "5:50", "sec": 350, "hr": 135 }} ]
  }},
  "axes": [ {{ "name": "ペース管理|心拍コントロール|フォーム指標|疲労・コンディション", "state": "good|warn|bad", "summary": "..." }} ],
  "good": [ "文字列..." ],
  "issues": [ "文字列..." ],
  "tomorrow": {{
    "date": "{tomorrow_str}", "dow": "{tomorrow_dow}", "title": "...", "headline": "...",
    "segments": [ {{ "zone": "E|S|M|T|R", "km": 数値, "label": "...", "pace": "...", "hr": "...", "note": "..." }} ],
    "prescription": [ {{ "k": "...", "v": "..." }} ],
    "why": "...",
    "alt": [ "文字列..." ]
  }},
  "weekPlan": {{
    "label": "M/D(曜) 〜 M/D(曜)", "totalKm": "文字列", "aim": "...",
    "days": [ {{ "d": "M/D", "dow": "曜", "type": "E|S|M|T|R|rest", "title": "...", "km": "文字列", "note": "..." }} ]
  }},
  "week": {{
    "label": "直近7日ラベル", "totalKm": 数値, "prevKm": 数値, "targetKm": "85〜95",
    "runs": 数値, "monthKm": 数値, "monthTargetKm": 数値, "monthDayCount": 数値,
    "days": [ {{ "d": "M/D", "dow": "曜", "km": 数値, "hr": 数値またはnull, "type": "E|S|M|T|R|rest" }} ]
  }},
  "health": {{
    "label": "M/D(曜) 〜 M/D(曜)",
    "baseline": {{ "hrvLow": 数値, "hrvHigh": 数値 }},
    "summary": [ {{ "label": "...", "value": 数値, "unit": "...", "avg": 数値, "prev": 数値, "state": "ok|warn|bad", "note": "..." }} ],
    "sleepTargetMin": 420,
    "days": [ {{ "d": "M/D", "dow": "曜", "hrv": 数値|null, "rhr": 数値|null, "sleep": 数値|null, "sleepMin": 数値|null, "sleepDeep": 数値|null, "sleepRem": 数値|null, "sleepLight": 数値|null, "bbLow": 数値|null, "stress": 数値|null, "readiness": 数値|null, "steps": 数値|null }} ],
    "fitness": {{ "vo2max": 数値, "vo2maxPrev": 数値, "trainingStatus": "...", "race": {{ "k5": "...", "k10": "...", "half": "...", "full": "..." }} }},
    "read": "..."
  }}
}}

=== athlete_profile.md ===
{profile_text[:12000]}

=== Garmin Running Log (Document) ===
{doc_text[:28000]}
"""


def main() -> int:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    sa_json = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    doc_id = os.environ.get("DRIVE_LOG_DOC_ID", DEFAULT_DOC_ID).strip() or DEFAULT_DOC_ID
    model = os.environ.get("GEMINI_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL

    if not api_key:
        print("ERROR: GEMINI_API_KEY が未設定です。", file=sys.stderr)
        return 1
    if not sa_json:
        print("ERROR: GOOGLE_SERVICE_ACCOUNT_JSON が未設定です。", file=sys.stderr)
        return 1

    now_jst = datetime.now(JST)
    profile_path = ROOT / "docs" / "athlete_profile.md"
    profile_text = profile_path.read_text(encoding="utf-8")

    print(f"Google ドライブからログを取得中 ({doc_id})...")
    doc_text = read_drive_doc_text(doc_id, sa_json)

    print(f"Gemini API ({model}) で日次データを生成中...")
    data = call_gemini_json(api_key, model, build_prompt(now_jst, doc_text, profile_text))

    tmp_data = Path("/tmp/data_block.js")
    tmp_data.write_text(
        "const DATA = " + json.dumps(data, ensure_ascii=False, indent=2) + ";\n",
        encoding="utf-8",
    )

    out_dir = ROOT / "public"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_html = out_dir / "index.html"

    print("scripts/splice_dashboard.js でダッシュボードをビルド・検証中...")
    res = subprocess.run(
        ["node", str(ROOT / "scripts" / "splice_dashboard.js"), str(tmp_data), str(out_html)],
        cwd=str(ROOT),
        check=False,
    )
    if res.returncode != 0:
        print("ERROR: splice_dashboard.js の検証に失敗しました。", file=sys.stderr)
        return res.returncode

    print(f"完了: {out_html}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
