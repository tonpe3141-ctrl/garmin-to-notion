#!/usr/bin/env python3
"""
Googleドライブ「Garmin Running Log (Document)」と docs/athlete_profile.md を読み込み、
Gemini API でダッシュボード用 DATA ブロックを生成して public/index.html をビルドする。

必要な環境変数:
  - GEMINI_API_KEY               : Gemini API キー（GitHub Secrets に登録）
  - GOOGLE_SERVICE_ACCOUNT_JSON  : 既存ワークフローと同じサービスアカウント JSON
  - DRIVE_LOG_DOC_ID             : 省略可（既定: 1OnOX6UxztuNBqixW8g8-N8YljathVDJ26HboLNdQISU）
  - GEMINI_MODEL                 : 省略可（既定: gemini-3.5-flash-lite）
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
DOW_JA = ["月", "火", "水", "木", "金", "土", "日"]
VALID_NEWS_THEMES = {
    "研究・科学",
    "トレーニング",
    "レース・大会",
    "栄養・回復",
    "シューズ・ギア",
    "コラム・人物",
    "メンタル・戦略",
}


def fmt_md(dt: datetime) -> str:
    return f"{dt.month}/{dt.day}"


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


def normalize_data(data: dict, now_jst: datetime, doc_id: str) -> dict:
    """check_dashboard.js の厳格な日付・曜日・途中値・URL 規則を決定的に整形する。"""
    today_str = now_jst.strftime("%Y-%m-%d")
    gen_at = now_jst.strftime("%Y-%m-%d %H:%M JST")

    meta = data.setdefault("meta", {})
    meta["generatedAt"] = gen_at
    src_updated = str(meta.get("sourceUpdatedAt", ""))
    meta["sourceFresh"] = today_str in src_updated

    # news: valid theme & http(s) URL
    news = data.setdefault("news", {})
    if news.get("theme") not in VALID_NEWS_THEMES:
        news["theme"] = "トレーニング"
    url = str(news.get("url") or "").strip()
    if not (url.startswith("https://") or url.startswith("http://")):
        news["url"] = f"https://docs.google.com/document/d/{doc_id}/edit"

    # today: enforce date/dow & points action fallback
    today = data.setdefault("today", {})
    today["date"] = today_str
    today["dow"] = DOW_JA[now_jst.weekday()]
    points = today.get("points")
    if isinstance(points, list):
        for p in points:
            if isinstance(p, dict) and not p.get("action"):
                p["action"] = "ログの最新更新と当日の体感を確認して次走を判断する。"

    # issues: ensure data freshness warning exists when stale
    issues = data.setdefault("issues", [])
    if not meta["sourceFresh"] and isinstance(issues, list):
        if not any(("古" in str(x) or "未更新" in str(x) or "同期" in str(x) or "鮮度" in str(x)) for x in issues):
            issues.insert(0, f"データが最新ではありません（最終更新: {src_updated or '不明'}）。")

    # weekPlan.days: 7 consecutive days starting tomorrow
    wp_target_dates = [now_jst + timedelta(days=i) for i in range(1, 8)]
    wp = data.setdefault("weekPlan", {})
    raw_wp_days = wp.get("days") if isinstance(wp.get("days"), list) else []
    wp_days = []
    for i, dt in enumerate(wp_target_dates):
        item = dict(raw_wp_days[i]) if i < len(raw_wp_days) and isinstance(raw_wp_days[i], dict) else {}
        item["d"] = fmt_md(dt)
        item["dow"] = DOW_JA[dt.weekday()]
        item.setdefault("type", "E" if i != 0 else "E")
        item.setdefault("title", "休養" if item["type"] == "rest" else "Eジョグ")
        item.setdefault("km", "0" if item["type"] == "rest" else "10")
        item.setdefault("note", "")
        wp_days.append(item)
    wp["days"] = wp_days
    wp["label"] = f"{fmt_md(wp_target_dates[0])}({DOW_JA[wp_target_dates[0].weekday()]}) 〜 {fmt_md(wp_target_dates[-1])}({DOW_JA[wp_target_dates[-1].weekday()]})"

    # Helper to index rows by M/D
    def index_by_md(rows: list) -> dict:
        out = {}
        for r in rows:
            if isinstance(r, dict) and r.get("d"):
                out[str(r["d"]).strip()] = r
        return out

    last7_dates = [now_jst - timedelta(days=i) for i in range(6, -1, -1)]

    # week.days: 7 consecutive days ending today
    wk = data.setdefault("week", {})
    raw_wk_map = index_by_md(wk.get("days") if isinstance(wk.get("days"), list) else [])
    wk_days = []
    for dt in last7_dates:
        md = fmt_md(dt)
        item = dict(raw_wk_map.get(md, {}))
        item["d"] = md
        item["dow"] = DOW_JA[dt.weekday()]
        item.setdefault("km", 0)
        item.setdefault("hr", None)
        item.setdefault("type", "rest" if not item["km"] else "E")
        wk_days.append(item)
    wk["days"] = wk_days
    wk["label"] = f"{fmt_md(last7_dates[0])}({DOW_JA[last7_dates[0].weekday()]}) 〜 {fmt_md(last7_dates[-1])}({DOW_JA[last7_dates[-1].weekday()]})　直近7日"

    # health.days: 7 consecutive days ending today; mask today's partial values
    health = data.setdefault("health", {})
    raw_h_map = index_by_md(health.get("days") if isinstance(health.get("days"), list) else [])
    h_days = []
    for idx, dt in enumerate(last7_dates):
        md = fmt_md(dt)
        item = dict(raw_h_map.get(md, {}))
        item["d"] = md
        item["dow"] = DOW_JA[dt.weekday()]
        for k in ("hrv", "rhr", "sleep", "sleepMin", "sleepDeep", "sleepRem", "sleepLight", "bbLow", "stress", "readiness", "steps"):
            item.setdefault(k, None)
        if idx == len(last7_dates) - 1:  # today: partial values must be null
            item["bbLow"] = None
            item["stress"] = None
            item["steps"] = None
        h_days.append(item)
    health["days"] = h_days
    health["label"] = f"{fmt_md(last7_dates[0])}({DOW_JA[last7_dates[0].weekday()]}) 〜 {fmt_md(last7_dates[-1])}({DOW_JA[last7_dates[-1].weekday()]})"

    # health.summary: ensure lowerIsBetter on RHR / stress
    summary = health.get("summary")
    if isinstance(summary, list):
        for s in summary:
            if isinstance(s, dict):
                lbl = str(s.get("label", ""))
                if "安静" in lbl or "ストレス" in lbl:
                    s["lowerIsBetter"] = True

    return data


def build_prompt(now_jst: datetime, doc_text: str, profile_text: str, doc_id: str) -> str:
    today_str = now_jst.strftime("%Y-%m-%d")
    dow_ja = DOW_JA[now_jst.weekday()]
    tomorrow_dt = now_jst + timedelta(days=1)
    tomorrow_str = tomorrow_dt.strftime("%Y-%m-%d")
    tomorrow_dow = DOW_JA[tomorrow_dt.weekday()]
    gen_at = now_jst.strftime("%Y-%m-%d %H:%M JST")

    last7_labels = ", ".join(f"{fmt_md(now_jst - timedelta(days=i))}({DOW_JA[(now_jst - timedelta(days=i)).weekday()]})" for i in range(6, -1, -1))
    next7_labels = ", ".join(f"{fmt_md(now_jst + timedelta(days=i))}({DOW_JA[(now_jst + timedelta(days=i)).weekday()]})" for i in range(1, 8))

    return f"""あなたは専属ランニングコーチです。以下の「athlete_profile.md」と「Garmin Running Log」だけを使い、
dashboard/index.html の `const DATA = ...` にそのまま差し込む JSON オブジェクトを1つだけ返してください。

【絶対ルール】
- ログに無い数字は絶対に作らない・推測しない。欠測や途中値は null にする。
- ログ先頭の「最終更新: YYYY-MM-DD HH:MM JST」が今日（{today_str}）でなければ、
  `meta.sourceFresh` を `false` にし、`today.verdict` を `"—"`、`today.verdictLabel` を `"データ未更新"` にし、`issues` の先頭にデータ鮮度の注意を書く。
- `today.points` は必ず 3〜5 個作り、それぞれに `action`（次にどうするかを1文）を含める。
- 当日（{fmt_md(now_jst)}）のボディバッテリー・ストレス・歩数は途中値なので判定に使わず、`health.days` の当日行は必ず `bbLow: null, stress: null, steps: null` にする。
- `health.days` と `week.days` は今日を末尾にした昇順7日（{last7_labels}）にする。
- `weekPlan.days` は明日から連続7日（{next7_labels}）にし、Phase の規定に沿って組む（落とす場合は理由を `aim` と `issues` に明記）。
- `health.summary` の「安静時心拍」「平均ストレス」には必ず `"lowerIsBetter": true` を付ける。
- `news.theme` は `研究・科学 / トレーニング / レース・大会 / 栄養・回復 / シューズ・ギア / コラム・人物 / メンタル・戦略` のいずれかにし、`news.url` は有効な https URL（無ければ `https://docs.google.com/document/d/{doc_id}/edit`）にする。
- 上下動は cm のまま扱う（×10 しない）。
- 心拍を主、ペースを従に厳しく評価する。痛みがあれば休養かごく軽いジョグにする。
- Markdown のコードフェンスや説明文は付けず、純粋な JSON オブジェクトのみ返す。

【現在日時】
{gen_at}（{today_str} {dow_ja}曜） / 明日: {tomorrow_str}（{tomorrow_dow}曜）

【出力 JSON スキーマ（必須キー）】
{{
  "meta": {{ "generatedAt": "{gen_at}", "sourceUpdatedAt": "ログ先頭の最終更新日時", "sourceFresh": true/false }},
  "news": {{ "theme": "トレーニング", "kind": "方針", "title": "...", "source": "...", "url": "https://docs.google.com/document/d/{doc_id}/edit", "published": "YYYY-MM", "summary": "...", "takeaway": "..." }},
  "race": {{ "name": "...", "date": "YYYY-MM-DD", "goal": "...", "pace": "...", "daysLeft": 数値 }},
  "tuneup": {{ "name": "...", "date": "YYYY-MM-DD", "daysLeft": 数値 }},
  "phase": {{ "name": "...", "window": "...", "policy": "...", "weeklyTarget": "..." }},
  "today": {{
    "date": "{today_str}", "dow": "{dow_ja}", "type": "E|M|T|R|S|休養日",
    "verdict": "◎|○|△|✕|—", "verdictLabel": "...",
    "plan": {{ "title": "...", "km": 数値 }},
    "headline": "...",
    "points": [ {{ "tone": "good|bad|note", "label": "...", "text": "...", "action": "..." }} ],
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
    "label": "...", "totalKm": "文字列", "aim": "...",
    "days": [ {{ "d": "M/D", "dow": "曜", "type": "E|S|M|T|R|rest", "title": "...", "km": "文字列", "note": "..." }} ]
  }},
  "week": {{
    "label": "...", "totalKm": 数値, "prevKm": 数値, "targetKm": "85〜95",
    "runs": 数値, "monthKm": 数値, "monthTargetKm": 数値, "monthDayCount": 数値,
    "days": [ {{ "d": "M/D", "dow": "曜", "km": 数値, "hr": 数値|null, "type": "E|S|M|T|R|rest" }} ]
  }},
  "health": {{
    "label": "...",
    "baseline": {{ "hrvLow": 数値, "hrvHigh": 数値 }},
    "summary": [ {{ "label": "...", "value": 数値, "unit": "...", "avg": 数値, "prev": 数値, "state": "ok|warn|bad", "lowerIsBetter": false, "note": "..." }} ],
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
    data = call_gemini_json(api_key, model, build_prompt(now_jst, doc_text, profile_text, doc_id))
    data = normalize_data(data, now_jst, doc_id)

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
