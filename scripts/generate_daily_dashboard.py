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
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DOC_ID = "1OnOX6UxztuNBqixW8g8-N8YljathVDJ26HboLNdQISU"
DEFAULT_SHEET_ID = "1WHPNLA2xdDOHBB4aUMVaQyzOnSFZg0Xl-qFLwVLTc_Y"
DEFAULT_MODEL = "gemini-3.5-flash-lite"
FALLBACK_MODELS = ("gemini-3.1-flash-lite-preview", "gemini-3.5-flash", "gemini-3-flash-preview")
JST = timezone(timedelta(hours=9))
DOW_JA = ["月", "火", "水", "木", "金", "土", "日"]
VALID_ZONES = {"E", "S", "M", "T", "R", "rest"}
VALID_TONES = {"good", "bad", "note"}
VALID_STAT_STATES = {"ok", "warn", "crit"}
VALID_AXIS_STATES = {"good", "warn", "crit"}
VALID_VERDICTS = {"◎", "○", "△", "✕", "—"}
VALID_NEWS_THEMES = {
    "研究・科学",
    "トレーニング",
    "レース・大会",
    "栄養・回復",
    "シューズ・ギア",
    "コラム・人物",
    "メンタル・戦略",
}
VALID_NEWS_KINDS = {"ニュース", "コラム", "研究"}


def fmt_md(dt: date | datetime) -> str:
    return f"{dt.month}/{dt.day}"


def parse_iso_date(val: object) -> date | None:
    if not isinstance(val, str):
        return None
    s = val.strip()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", s):
        return None
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except ValueError:
        return None


def to_num(val: object, default: float | int | None = None) -> float | int | None:
    if isinstance(val, bool):
        return default
    if isinstance(val, (int, float)) and val == val:
        return val
    if isinstance(val, str):
        m = re.search(r"-?\d+(?:\.\d+)?", val)
        if m:
            f = float(m.group(0))
            return int(f) if f.is_integer() else f
    return default


def to_str(val: object, default: str = "") -> str:
    if val is None:
        return default
    s = str(val).strip()
    return s if s else default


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


def parse_sheet_laps(raw_laps: str) -> str:
    """スプレッドシートのラップ文字列を `秒:心拍,...` のコンパクト形式に変換する。"""
    if not raw_laps:
        return ""
    out = []
    for line in str(raw_laps).splitlines():
        m = re.search(r"(\d+):(\d+)\s*/km(?:\s+HR:(\d+))?", line)
        if not m:
            continue
        sec = int(m.group(1)) * 60 + int(m.group(2))
        if sec <= 0:
            continue
        hr = m.group(3) or ""
        out.append(f"{sec}:{hr}")
    return ",".join(out)


def read_sheet_history(sheet_id: str, sa_json_str: str) -> list[dict]:
    """Google スプレッドシート（Garmin Running Log）から過去のランニング履歴を取得し、
    dashboard/index.html の histRows 互換配列を返す。"""
    from google.oauth2 import service_account
    from googleapiclient.discovery import build

    info = json.loads(sa_json_str)
    creds = service_account.Credentials.from_service_account_info(
        info, scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"]
    )
    sheets = build("sheets", "v4", credentials=creds, cache_discovery=False)

    # Daily Health から日別の VO2max / フル予測を引けるようにする
    health_by_date: dict[str, dict] = {}
    try:
        dh_res = (
            sheets.spreadsheets()
            .values()
            .get(spreadsheetId=sheet_id, range="'Daily Health'!A1:Z2000")
            .execute()
        )
        dh_rows = dh_res.get("values", [])
        if dh_rows:
            dh_head = {str(h).strip(): idx for idx, h in enumerate(dh_rows[0])}
            i_d = dh_head.get("日付", 0)
            i_vo2 = dh_head.get("VO2max")
            i_full = dh_head.get("フル予測")
            for r in dh_rows[1:]:
                if i_d >= len(r):
                    continue
                d_str = str(r[i_d]).strip()[:10]
                if not parse_iso_date(d_str):
                    continue
                entry: dict = {}
                if i_vo2 is not None and i_vo2 < len(r):
                    v = to_num(r[i_vo2])
                    if v is not None:
                        entry["vo2"] = v
                if i_full is not None and i_full < len(r):
                    p = str(r[i_full]).strip()
                    if p:
                        entry["pred"] = p
                if entry:
                    health_by_date[d_str] = entry
    except Exception as e:
        print(f"WARN: Daily Health の取得をスキップ ({e})", file=sys.stderr)

    # シート1（個別ラン記録）を取得
    run_res = (
        sheets.spreadsheets()
        .values()
        .get(spreadsheetId=sheet_id, range="'シート1'!A1:Z2000")
        .execute()
    )
    rows = run_res.get("values", [])
    if len(rows) < 2:
        return []

    head = {str(h).strip(): idx for idx, h in enumerate(rows[0])}

    def cell(r: list, key: str, default: str = "") -> str:
        idx = head.get(key)
        if idx is None or idx >= len(r):
            return default
        return str(r[idx]).strip()

    # 日付・時刻昇順にして同日複数本の seq を振る
    parsed_items = []
    for r in rows[1:]:
        raw_dt = cell(r, "日付")
        d_str = raw_dt[:10]
        dt_obj = parse_iso_date(d_str)
        if not dt_obj:
            continue
        km_val = to_num(cell(r, "距離 (km)"))
        if km_val is None or km_val <= 0:
            continue
        parsed_items.append((raw_dt, dt_obj, r))

    parsed_items.sort(key=lambda x: x[0])

    seq_counter: dict[str, int] = {}
    history: list[dict] = []
    for _raw_dt, dt_obj, r in parsed_items:
        d_str = dt_obj.strftime("%Y-%m-%d")
        seq = seq_counter.get(d_str, 0) + 1
        seq_counter[d_str] = seq

        km_val = round(float(to_num(cell(r, "距離 (km)"), 0) or 0), 2)
        pace_raw = cell(r, "平均ペース")
        pace_short = pace_raw.replace("/km", "").strip()
        hr_val = to_num(cell(r, "平均心拍"))
        hr_max = to_num(cell(r, "最大心拍"))
        cad_val = to_num(cell(r, "ピッチ"))
        cal_val = to_num(cell(r, "カロリー"))
        te_aer = cell(r, "有酸素TE")
        te_ana = cell(r, "無酸素TE")
        act_name = cell(r, "アクティビティ名") or cell(r, "詳細種目") or "ランニング"
        run_type = cell(r, "詳細種目") or cell(r, "種目") or "ランニング"

        stats = [
            {"label": "距離", "value": f"{km_val:.2f} km", "state": "ok", "sub": ""},
        ]
        if pace_raw:
            stats.append({"label": "平均ペース", "value": pace_raw, "state": "ok", "sub": ""})
        if hr_val is not None:
            stats.append({"label": "平均心拍", "value": f"{int(round(hr_val))} bpm", "state": "ok", "sub": ""})
        if hr_max is not None:
            stats.append({"label": "最大心拍", "value": f"{int(round(hr_max))} bpm", "state": "ok", "sub": ""})
        if cad_val is not None:
            stats.append({"label": "ピッチ", "value": f"{int(round(cad_val))} spm", "state": "ok", "sub": ""})
        if cal_val is not None:
            stats.append({"label": "消費カロリー", "value": f"{int(round(cal_val))} kcal", "state": "ok", "sub": ""})

        effect_parts = []
        if te_aer:
            effect_parts.append(f"有酸素TE {te_aer}")
        if te_ana:
            effect_parts.append(f"無酸素TE {te_ana}")
        effect = " / ".join(effect_parts) if effect_parts else "—"

        headline_bits = [f"{km_val:.2f} km"]
        if pace_raw:
            headline_bits.append(pace_raw)
        if hr_val is not None:
            headline_bits.append(f"平均心拍 {int(round(hr_val))} bpm")
        headline = f"{act_name}（{' / '.join(headline_bits)}）"

        doc: dict = {
            "d": d_str,
            "dow": DOW_JA[dt_obj.weekday()],
            "type": run_type,
            "verdict": "—",
            "verdictLabel": "Garmin",
            "km": km_val,
            "pace": pace_short or pace_raw,
            "hr": int(round(hr_val)) if hr_val is not None else None,
            "headline": headline,
            "points": [],
            "stats": stats,
            "effect": effect,
            "laps": parse_sheet_laps(cell(r, "ラップ")),
        }
        if seq > 1:
            doc["seq"] = seq
        if seq == 1 and d_str in health_by_date:
            if "pred" in health_by_date[d_str]:
                doc["pred"] = health_by_date[d_str]["pred"]
            if "vo2" in health_by_date[d_str]:
                doc["vo2"] = health_by_date[d_str]["vo2"]
        history.append(doc)

    # 新しい順にして返す（dashboard の orderBy("d", "desc") と同様）
    history.reverse()
    return history


def call_gemini_json(api_key: str, model: str, prompt: str) -> dict:
    """Gemini API を REST 呼び出しし、構造化 JSON を返す。一時エラー時はリトライ＋フォールバックする。"""
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
        },
    }
    models_to_try = [model] + [m for m in FALLBACK_MODELS if m != model]
    last_err: Exception | None = None
    body: dict | None = None
    for m_name in models_to_try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{m_name}:generateContent?key={api_key}"
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        for attempt in range(2):
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                if m_name != model:
                    print(f"フォールバックモデル {m_name} で生成しました。")
                break
            except urllib.error.HTTPError as e:
                err = e.read().decode("utf-8", errors="replace")
                last_err = RuntimeError(f"Gemini API ({m_name}) HTTP {e.code}: {err[:500]}")
                if e.code in (429, 500, 502, 503, 504) and attempt < 1:
                    wait = 5
                    print(f"Gemini API ({m_name}) HTTP {e.code} のため {wait} 秒後にリトライします...", file=sys.stderr)
                    time.sleep(wait)
                    continue
                if e.code in (404, 429, 500, 502, 503, 504):
                    print(f"Gemini API ({m_name}) HTTP {e.code} のため別モデルを試します...", file=sys.stderr)
                    break
                raise last_err from e
            except (urllib.error.URLError, TimeoutError) as e:
                last_err = RuntimeError(f"Gemini API ({m_name}) 通信/タイムアウト: {e}")
                print(f"Gemini API ({m_name}) 通信/タイムアウトのため別モデルを試します... ({e})", file=sys.stderr)
                break
        if body is not None:
            break
    if body is None:
        raise last_err or RuntimeError("Gemini API 呼び出しに失敗しました")

    text = body["candidates"][0]["content"]["parts"][0]["text"].strip()
    # 念のためコードフェンスが混じっていても剥がす
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.S)
    return json.loads(text)


def normalize_data(data: dict, now_jst: datetime, doc_id: str) -> dict:
    """scripts/check_dashboard.js の全エラー条件を決定的に満たすよう整形する。"""
    today_d = now_jst.date()
    today_str = today_d.strftime("%Y-%m-%d")
    tomorrow_d = today_d + timedelta(days=1)
    tomorrow_str = tomorrow_d.strftime("%Y-%m-%d")
    gen_at = now_jst.strftime("%Y-%m-%d %H:%M JST")

    # 廃止キー除去
    data.pop("alerts", None)

    # --- meta ---
    meta = data.setdefault("meta", {})
    meta["generatedAt"] = gen_at
    meta["sourceUpdatedAt"] = to_str(meta.get("sourceUpdatedAt"), "不明")
    meta["sourceFresh"] = today_str in meta["sourceUpdatedAt"]
    meta.pop("note", None)

    # --- race / tuneup / phase ---
    race = data.setdefault("race", {})
    race["name"] = to_str(race.get("name"), "板橋Cityマラソン")
    r_date = parse_iso_date(race.get("date")) or date(2027, 3, 21)
    race["date"] = r_date.strftime("%Y-%m-%d")
    race["goal"] = to_str(race.get("goal"), "2:49:59")
    race["pace"] = to_str(race.get("pace"), "4:01 /km")
    race["daysLeft"] = (r_date - today_d).days

    tuneup = data.get("tuneup")
    if isinstance(tuneup, dict) and to_str(tuneup.get("name")):
        t_date = parse_iso_date(tuneup.get("date"))
        if t_date:
            tuneup["date"] = t_date.strftime("%Y-%m-%d")
            tuneup["daysLeft"] = (t_date - today_d).days
        else:
            data["tuneup"] = None
    else:
        data["tuneup"] = None

    phase = data.setdefault("phase", {})
    phase["name"] = to_str(phase.get("name"), "Phase 10 マラソン特異")
    phase["window"] = to_str(phase.get("window"), "—")
    phase["policy"] = to_str(phase.get("policy"), "—")
    phase["weeklyTarget"] = to_str(phase.get("weeklyTarget"), "85〜95 km")

    # --- news ---
    news = data.setdefault("news", {})
    news["title"] = to_str(news.get("title"), "Garmin Running Log 最新状況")
    news["source"] = to_str(news.get("source"), "Garmin Running Log")
    news["summary"] = to_str(news.get("summary"), "Googleドライブのランニングログをもとに自動更新しています。")
    news["takeaway"] = to_str(news.get("takeaway"), "心拍を主・ペースを従に継続確認します。")
    if news.get("theme") not in VALID_NEWS_THEMES:
        news["theme"] = "トレーニング"
    if news.get("kind") not in VALID_NEWS_KINDS:
        news["kind"] = "コラム"
    url = to_str(news.get("url"))
    if not re.match(r"^https?://[^\s\"<>]+$", url, flags=re.I):
        news["url"] = f"https://docs.google.com/document/d/{doc_id}/edit"
    pub = to_str(news.get("published"), today_str)
    if not re.match(r"^\d{4}-\d{2}(-\d{2})?$", pub):
        pub = today_str
    elif len(pub) == 7:
        if pub >= today_d.strftime("%Y-%m"):
            pub = today_str
        else:
            pub = pub + "-01"
    else:
        pub_d = parse_iso_date(pub)
        if not pub_d or pub_d > today_d:
            pub = today_str
    news["published"] = pub
    news.pop("more", None)  # URL検証エラーを避ける

    # --- today ---
    today = data.setdefault("today", {})
    today.pop("verdictReason", None)
    today.pop("extra", None)
    today["date"] = today_str
    today["dow"] = DOW_JA[today_d.weekday()]
    today["type"] = to_str(today.get("type"), "休養日")
    verdict = to_str(today.get("verdict"), "—")
    if verdict not in VALID_VERDICTS:
        verdict = "—"
    if not meta["sourceFresh"]:
        today["type"] = "休養日"
        verdict = "—"
        today["verdictLabel"] = "データ未更新"
    elif today["type"] == "休養日" or verdict == "—":
        today["type"] = "休養日"
        verdict = "—"
        today["verdictLabel"] = to_str(today.get("verdictLabel"), "休養日")
    today["verdict"] = verdict
    today["verdictLabel"] = to_str(today.get("verdictLabel"), "データ未更新")
    today["headline"] = to_str(today.get("headline"), f"最終更新は {meta['sourceUpdatedAt']} です。")

    plan = today.get("plan")
    if isinstance(plan, dict) and to_str(plan.get("title")):
        plan_km = to_num(plan.get("km"), 0)
        today["plan"] = {"title": to_str(plan.get("title")), "km": float(plan_km) if plan_km is not None else 0}
    else:
        today["plan"] = {"title": "休養・調整", "km": 0}

    is_rest = today["type"] == "休養日" or today["verdict"] == "—"
    if is_rest:
        today["stats"] = []
        today["laps"] = []
    else:
        raw_stats = today.get("stats") if isinstance(today.get("stats"), list) else []
        norm_stats = []
        for s in raw_stats:
            if not isinstance(s, dict):
                continue
            lbl = to_str(s.get("label"))
            val = s.get("value")
            if not lbl or val is None or val == "":
                continue
            st = to_str(s.get("state"), "ok")
            if st not in VALID_STAT_STATES:
                st = "warn" if st == "bad" else "ok"
            norm_stats.append({"label": lbl, "value": val, "state": st, "sub": to_str(s.get("sub"), "")})
        for need in ("距離", "平均ペース", "平均心拍"):
            if not any(s["label"] == need for s in norm_stats):
                norm_stats.append({"label": need, "value": "—", "state": "ok", "sub": ""})
        today["stats"] = norm_stats
        today["effect"] = to_str(today.get("effect"), "—")
        raw_laps = today.get("laps") if isinstance(today.get("laps"), list) else []
        norm_laps = []
        for idx, l in enumerate(raw_laps):
            if not isinstance(l, dict):
                continue
            sec = to_num(l.get("sec"))
            if sec is None or sec <= 0:
                continue
            sec_i = int(round(sec))
            pace = f"{sec_i // 60}:{sec_i % 60:02d}"
            hr = to_num(l.get("hr"))
            norm_laps.append({"n": idx + 1, "km": float(to_num(l.get("km"), 1.0) or 1.0), "pace": pace, "sec": sec_i, "hr": hr})
        today["laps"] = norm_laps

    raw_pts = today.get("points") if isinstance(today.get("points"), list) else []
    norm_pts = []
    for p in raw_pts[:5]:
        if not isinstance(p, dict):
            continue
        tone = to_str(p.get("tone"), "note")
        if tone not in VALID_TONES:
            tone = "note"
        item = {
            "tone": tone,
            "label": to_str(p.get("label"), "確認事項"),
            "text": to_str(p.get("text"), "ログを確認してください。"),
        }
        if tone != "good":
            item["action"] = to_str(p.get("action"), f"{fmt_md(tomorrow_d)} に状態を確認する。")
        norm_pts.append(item)
    if not norm_pts:
        norm_pts = [{
            "tone": "note",
            "label": "データ確認",
            "text": f"ログ最終更新は {meta['sourceUpdatedAt']} です。",
            "action": f"{fmt_md(tomorrow_d)} に最新データと体調を確認する。",
        }]
    today["points"] = norm_pts

    # --- axes / good / issues ---
    axis_names = ["ペース管理", "心拍コントロール", "フォーム指標", "疲労・コンディション"]
    raw_axes = data.get("axes") if isinstance(data.get("axes"), list) else []
    norm_axes = []
    for i in range(4):
        a = raw_axes[i] if i < len(raw_axes) and isinstance(raw_axes[i], dict) else {}
        st = to_str(a.get("state"), "warn")
        if st == "bad":
            st = "crit"
        if st not in VALID_AXIS_STATES:
            st = "warn"
        norm_axes.append({
            "name": to_str(a.get("name"), axis_names[i]),
            "state": st,
            "summary": to_str(a.get("summary"), "最新ログの確定値を確認中です。"),
        })
    data["axes"] = norm_axes

    good = [to_str(x) for x in (data.get("good") if isinstance(data.get("good"), list) else []) if to_str(x)]
    issues = [to_str(x) for x in (data.get("issues") if isinstance(data.get("issues"), list) else []) if to_str(x)]
    if not good:
        good = ["直近の確定値を確認し、回復と継続性を維持している。"]
    if not meta["sourceFresh"] and not any(("最新" in s or "日前" in s or "同期" in s) for s in issues):
        issues.insert(0, f"データが最新ではありません（最終更新: {meta['sourceUpdatedAt']}）。同期状態を確認してください。")
    if not issues:
        issues = ["大きな懸念点は見当たらない。"]
    data["good"] = good[:3]
    data["issues"] = issues[:3]

    # --- tomorrow ---
    tm = data.setdefault("tomorrow", {})
    tm.pop("next", None)
    tm["date"] = tomorrow_str
    tm["dow"] = DOW_JA[tomorrow_d.weekday()]
    tm["title"] = to_str(tm.get("title"), "Eジョグ 10km")
    tm["headline"] = to_str(tm.get("headline"), "心拍上限を守って余裕のある範囲で走ります。")
    tm["why"] = to_str(tm.get("why"), "体調と直近の負荷に合わせて無理のない強度にしています。")
    raw_segs = tm.get("segments") if isinstance(tm.get("segments"), list) else []
    norm_segs = []
    for s in raw_segs:
        if not isinstance(s, dict):
            continue
        z = to_str(s.get("zone"), "E")
        if z not in VALID_ZONES:
            z = "E"
        km = to_num(s.get("km"), 10)
        norm_segs.append({
            "zone": z,
            "km": float(km) if km is not None else 10,
            "label": to_str(s.get("label"), "メイン"),
            "pace": to_str(s.get("pace"), "—"),
            "hr": to_str(s.get("hr"), "—"),
            "note": to_str(s.get("note"), "—"),
        })
    if not norm_segs:
        norm_segs = [{"zone": "E", "km": 10, "label": "Eジョグ", "pace": "5:20〜6:00", "hr": "≤140", "note": "痛みが出たら中止"}]
    tm["segments"] = norm_segs

    raw_rx = tm.get("prescription") if isinstance(tm.get("prescription"), list) else []
    tm["prescription"] = [{"k": to_str(p.get("k"), "確認"), "v": to_str(p.get("v"), "—")} for p in raw_rx[:3] if isinstance(p, dict)]
    raw_alt = [to_str(x) for x in (tm.get("alt") if isinstance(tm.get("alt"), list) else []) if to_str(x)]
    tm["alt"] = raw_alt[:3] if raw_alt else ["痛みや違和感がある場合は休養に切り替える。"]

    # --- weekPlan (7 consecutive days starting tomorrow) ---
    wp_dates = [tomorrow_d + timedelta(days=i) for i in range(7)]
    wp = data.setdefault("weekPlan", {})
    wp.pop("policy", None)
    raw_wp = wp.get("days") if isinstance(wp.get("days"), list) else []
    norm_wp = []
    for i, dt in enumerate(wp_dates):
        item = raw_wp[i] if i < len(raw_wp) and isinstance(raw_wp[i], dict) else {}
        z = to_str(item.get("type"), "E")
        if z not in VALID_ZONES:
            z = "E"
        km_s = to_str(item.get("km"), "0" if z == "rest" else "10")
        norm_wp.append({
            "d": fmt_md(dt),
            "dow": DOW_JA[dt.weekday()],
            "type": z,
            "title": to_str(item.get("title"), "休養" if z == "rest" else "Eジョグ"),
            "km": km_s,
            "note": to_str(item.get("note"), ""),
        })
    wp["days"] = norm_wp
    wp["label"] = f"{fmt_md(wp_dates[0])}({DOW_JA[wp_dates[0].weekday()]}) 〜 {fmt_md(wp_dates[-1])}({DOW_JA[wp_dates[-1].weekday()]})"
    wp["aim"] = to_str(wp.get("aim"), "体調と心拍を優先して組み立てた7日予定です。")
    wp_sum = sum(float(to_num(x["km"], 0) or 0) for x in norm_wp)
    wp["totalKm"] = str(int(round(wp_sum)))

    # --- Helper to map existing rows by M/D ---
    def index_by_md(rows: list) -> dict:
        out = {}
        for r in rows:
            if isinstance(r, dict) and r.get("d"):
                out[str(r["d"]).strip()] = r
        return out

    last7_dates = [today_d - timedelta(days=i) for i in range(6, -1, -1)]

    # --- week (7 consecutive days ending today) ---
    wk = data.setdefault("week", {})
    wk.pop("remainingDays", None)
    raw_wk_map = index_by_md(wk.get("days") if isinstance(wk.get("days"), list) else [])
    norm_wk_days = []
    wk_total = 0.0
    wk_runs = 0
    for dt in last7_dates:
        md = fmt_md(dt)
        item = raw_wk_map.get(md, {})
        km = float(to_num(item.get("km"), 0) or 0)
        z = to_str(item.get("type"), "rest" if km == 0 else "E")
        if z not in VALID_ZONES:
            z = "rest" if km == 0 else "E"
        if km == 0:
            z = "rest"
        hr = to_num(item.get("hr"))
        norm_wk_days.append({"d": md, "dow": DOW_JA[dt.weekday()], "km": round(km, 2), "hr": hr, "type": z})
        wk_total += round(km, 2)
        if km > 0:
            wk_runs += 1
    wk["days"] = norm_wk_days
    wk["label"] = f"{fmt_md(last7_dates[0])}({DOW_JA[last7_dates[0].weekday()]}) 〜 {fmt_md(last7_dates[-1])}({DOW_JA[last7_dates[-1].weekday()]})　直近7日"
    wk["totalKm"] = round(wk_total, 2)
    wk["runs"] = wk_runs
    wk["prevKm"] = float(to_num(wk.get("prevKm"), 0) or 0)
    wk["monthKm"] = float(to_num(wk.get("monthKm"), 0) or 0)
    wk["monthTargetKm"] = float(to_num(wk.get("monthTargetKm"), 380) or 380)
    wk["monthDayCount"] = int(today_d.day)
    wk["targetKm"] = to_str(wk.get("targetKm"), "85〜95")

    # --- health (7 consecutive days ending today) ---
    health = data.setdefault("health", {})
    health["label"] = f"{fmt_md(last7_dates[0])}({DOW_JA[last7_dates[0].weekday()]}) 〜 {fmt_md(last7_dates[-1])}({DOW_JA[last7_dates[-1].weekday()]})"
    bl = health.setdefault("baseline", {})
    bl.pop("hrvStatus", None)
    bl["hrvLow"] = float(to_num(bl.get("hrvLow"), 78) or 78)
    bl["hrvHigh"] = float(to_num(bl.get("hrvHigh"), 112) or 112)
    health["sleepTargetMin"] = int(to_num(health.get("sleepTargetMin"), 420) or 420)

    raw_hs = health.get("summary") if isinstance(health.get("summary"), list) else []
    norm_hs = []
    for s in raw_hs:
        if not isinstance(s, dict):
            continue
        lbl = to_str(s.get("label"))
        if not lbl:
            continue
        st = to_str(s.get("state"), "ok")
        if st == "bad":
            st = "crit"
        if st not in VALID_STAT_STATES:
            st = "ok"
        item = {
            "label": lbl,
            "value": to_num(s.get("value")),
            "unit": to_str(s.get("unit"), ""),
            "avg": to_num(s.get("avg")),
            "prev": to_num(s.get("prev")),
            "state": st,
            "note": to_str(s.get("note"), "—"),
        }
        if "安静" in lbl or "ストレス" in lbl:
            item["lowerIsBetter"] = True
        norm_hs.append(item)
    if not norm_hs:
        norm_hs = [{"label": "HRV（前夜平均）", "value": None, "unit": "ms", "avg": None, "prev": None, "state": "ok", "note": "ログ確認中"}]
    health["summary"] = norm_hs

    raw_h_map = index_by_md(health.get("days") if isinstance(health.get("days"), list) else [])
    norm_h_days = []
    h_keys = ("hrv", "rhr", "sleep", "sleepMin", "sleepDeep", "sleepRem", "sleepLight", "bbLow", "stress", "readiness", "steps")
    for idx, dt in enumerate(last7_dates):
        md = fmt_md(dt)
        src_row = raw_h_map.get(md, {})
        row = {"d": md, "dow": DOW_JA[dt.weekday()]}
        for k in h_keys:
            row[k] = to_num(src_row.get(k))
        if idx == len(last7_dates) - 1:  # 当日は途中値なので null
            row["bbLow"] = None
            row["stress"] = None
            row["steps"] = None
        norm_h_days.append(row)
    health["days"] = norm_h_days
    health["read"] = to_str(health.get("read"), "最新ログの確定値をもとに回復状況を確認しています。")

    fitness = health.setdefault("fitness", {})
    fitness.setdefault("race", {"k5": "", "k10": "", "half": "", "full": ""})

    return data


def build_prompt(now_jst: datetime, doc_text: str, profile_text: str, doc_id: str) -> str:
    today_d = now_jst.date()
    today_str = today_d.strftime("%Y-%m-%d")
    dow_ja = DOW_JA[today_d.weekday()]
    tomorrow_d = today_d + timedelta(days=1)
    tomorrow_str = tomorrow_d.strftime("%Y-%m-%d")
    tomorrow_dow = DOW_JA[tomorrow_d.weekday()]
    gen_at = now_jst.strftime("%Y-%m-%d %H:%M JST")

    last7_labels = ", ".join(f"{fmt_md(today_d - timedelta(days=i))}({DOW_JA[(today_d - timedelta(days=i)).weekday()]})" for i in range(6, -1, -1))
    next7_labels = ", ".join(f"{fmt_md(today_d + timedelta(days=i))}({DOW_JA[(today_d + timedelta(days=i)).weekday()]})" for i in range(1, 8))

    return f"""あなたは専属ランニングコーチです。以下の「athlete_profile.md」と「Garmin Running Log」だけを使い、
dashboard/index.html の `const DATA = ...` にそのまま差し込む JSON オブジェクトを1つだけ返してください。

【絶対ルール】
- ログに無い数字は絶対に作らない・推測しない。欠測や途中値は null にする。
- ログ先頭の「最終更新: YYYY-MM-DD HH:MM JST」が今日（{today_str}）でなければ、
  `meta.sourceFresh` を `false` にし、`today.type` を `"休養日"`、`today.verdict` を `"—"`、`today.verdictLabel` を `"データ未更新"`、`today.stats` と `today.laps` を空配列 `[]` にし、`issues` の先頭にデータ鮮度の注意を書く。
- `today.points` は 3〜5 個作り、good 以外の項目には `action`（日付 M/D を含む次の行動1文）を書く。
- `health.days` と `week.days` は今日を末尾にした昇順7日（{last7_labels}）にする。当日（{fmt_md(today_d)}）の `bbLow` / `stress` / `steps` は必ず `null`。
- `weekPlan.days` は明日から連続7日（{next7_labels}）にし、Phase の規定に沿って組む。
- `state` は axes / stats / summary すべて `good/warn/crit`（stats/summaryは `ok/warn/crit`）を使い、`bad` は使わない。
- `health.summary` の「安静時心拍」「平均ストレス」には `"lowerIsBetter": true` を付ける。
- `news.theme` は `研究・科学 / トレーニング / レース・大会 / 栄養・回復 / シューズ・ギア / コラム・人物 / メンタル・戦略` のいずれか、`news.kind` は `ニュース / コラム / 研究` のいずれか。
- 上下動は cm のまま扱う（×10 しない）。
- Markdown のコードフェンスや説明文は付けず、純粋な JSON オブジェクトのみ返す。

【現在日時】
{gen_at}（{today_str} {dow_ja}曜） / 明日: {tomorrow_str}（{tomorrow_dow}曜）

【出力 JSON スキーマ】
{{
  "meta": {{ "generatedAt": "{gen_at}", "sourceUpdatedAt": "ログ先頭の最終更新日時", "sourceFresh": false }},
  "news": {{ "theme": "トレーニング", "kind": "コラム", "title": "...", "source": "...", "url": "https://docs.google.com/document/d/{doc_id}/edit", "published": "{today_str}", "summary": "...", "takeaway": "..." }},
  "race": {{ "name": "...", "date": "YYYY-MM-DD", "goal": "...", "pace": "...", "daysLeft": 0 }},
  "tuneup": {{ "name": "...", "date": "YYYY-MM-DD", "daysLeft": 0 }},
  "phase": {{ "name": "...", "window": "...", "policy": "...", "weeklyTarget": "..." }},
  "today": {{
    "date": "{today_str}", "dow": "{dow_ja}", "type": "休養日",
    "verdict": "—", "verdictLabel": "データ未更新",
    "plan": {{ "title": "...", "km": 0 }},
    "headline": "...",
    "points": [ {{ "tone": "good|bad|note", "label": "...", "text": "...", "action": "..." }} ],
    "stats": [],
    "effect": "—",
    "laps": []
  }},
  "axes": [ {{ "name": "ペース管理", "state": "good|warn|crit", "summary": "..." }} ],
  "good": [ "..." ],
  "issues": [ "..." ],
  "tomorrow": {{
    "date": "{tomorrow_str}", "dow": "{tomorrow_dow}", "title": "...", "headline": "...",
    "segments": [ {{ "zone": "E|S|M|T|R", "km": 10, "label": "...", "pace": "...", "hr": "...", "note": "..." }} ],
    "prescription": [ {{ "k": "...", "v": "..." }} ],
    "why": "...",
    "alt": [ "..." ]
  }},
  "weekPlan": {{
    "label": "...", "totalKm": "0", "aim": "...",
    "days": [ {{ "d": "M/D", "dow": "曜", "type": "E|S|M|T|R|rest", "title": "...", "km": "0", "note": "..." }} ]
  }},
  "week": {{
    "label": "...", "totalKm": 0, "prevKm": 0, "targetKm": "85〜95",
    "runs": 0, "monthKm": 0, "monthTargetKm": 380, "monthDayCount": {today_d.day},
    "days": [ {{ "d": "M/D", "dow": "曜", "km": 0, "hr": null, "type": "rest" }} ]
  }},
  "health": {{
    "label": "...",
    "baseline": {{ "hrvLow": 78, "hrvHigh": 112 }},
    "summary": [ {{ "label": "...", "value": null, "unit": "...", "avg": null, "prev": null, "state": "ok|warn|crit", "lowerIsBetter": false, "note": "..." }} ],
    "sleepTargetMin": 420,
    "days": [ {{ "d": "M/D", "dow": "曜", "hrv": null, "rhr": null, "sleep": null, "sleepMin": null, "sleepDeep": null, "sleepRem": null, "sleepLight": null, "bbLow": null, "stress": null, "readiness": null, "steps": null }} ],
    "fitness": {{ "vo2max": null, "vo2maxPrev": null, "trainingStatus": "...", "race": {{ "k5": "", "k10": "", "half": "", "full": "" }} }},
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
    sheet_id = os.environ.get("DRIVE_SHEET_ID", DEFAULT_SHEET_ID).strip() or DEFAULT_SHEET_ID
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

    history_rows: list[dict] = []
    if sheet_id:
        print(f"Google スプレッドシートから過去履歴を取得中 ({sheet_id})...")
        try:
            history_rows = read_sheet_history(sheet_id, sa_json)
            print(f"過去履歴 {len(history_rows)} 件を取得しました。")
        except Exception as e:
            print(f"WARN: 過去履歴の取得に失敗しましたが続行します ({e})", file=sys.stderr)

    print(f"Gemini API ({model}) で日次データを生成中...")
    data = call_gemini_json(api_key, model, build_prompt(now_jst, doc_text, profile_text, doc_id))
    data = normalize_data(data, now_jst, doc_id)
    if history_rows:
        data["history"] = history_rows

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
