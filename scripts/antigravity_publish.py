#!/usr/bin/env python3
"""
Antigravity クラウド定期実行（サブスク枠）用の日次ダッシュボード準備・公開ヘルパー。
GEMINI_API_KEY を使わず、Antigravity 上の gdocs / gsheets / gh プラグインを使って
データ準備と GitHub Pages（gh-pages ブランチ）へのビルド・公開を行う。

使い方:
  1. データ準備（ログ・履歴・前回データの取得と集計）:
     python3 scripts/antigravity_publish.py prepare
  2. ダッシュボード生成・検証・widget.json 出力（--push で gh-pages へ公開）:
     python3 scripts/antigravity_publish.py publish /tmp/ag_data.json [--push]
"""
from __future__ import annotations

import argparse
import csv
import json
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import generate_daily_dashboard as g  # noqa: E402

TMP_LOG = Path("/tmp/ag_running_log.txt")
TMP_RUNS_CSV = Path("/tmp/ag_sheet_runs.csv")
TMP_HEALTH_CSV = Path("/tmp/ag_sheet_health.csv")
TMP_HISTORY = Path("/tmp/ag_history.json")
TMP_PREV = Path("/tmp/ag_prev_data.json")
TMP_DATA_BLOCK = Path("/tmp/data_block.js")


def run_cmd(cmd: list[str], cwd: Path | None = None, capture: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        text=True,
        capture_output=capture,
        check=True,
    )


def parse_sheet_csvs(runs_csv: Path, health_csv: Path) -> list[dict]:
    """gsheets でエクスポートした CSV から dashboard/index.html の histRows 互換配列を作る。"""
    health_by_date: dict[str, dict] = {}
    if health_csv.exists():
        with health_csv.open("r", encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                d_str = str(row.get("日付") or "").strip()[:10]
                if not g.parse_iso_date(d_str):
                    continue
                entry: dict = {}
                vo2 = g.to_num(row.get("VO2max"))
                if vo2 is not None:
                    entry["vo2"] = vo2
                pred = str(row.get("フル予測") or "").strip()
                if pred:
                    entry["pred"] = pred
                if entry:
                    health_by_date[d_str] = entry

    if not runs_csv.exists():
        return []

    parsed_items = []
    with runs_csv.open("r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            raw_dt = str(row.get("日付") or "").strip()
            d_str = raw_dt[:10]
            dt_obj = g.parse_iso_date(d_str)
            if not dt_obj:
                continue
            km_val = g.to_num(row.get("距離 (km)"))
            if km_val is None or km_val <= 0:
                continue
            parsed_items.append((raw_dt, dt_obj, row))

    parsed_items.sort(key=lambda x: x[0])

    seq_counter: dict[str, int] = {}
    history: list[dict] = []
    for _raw_dt, dt_obj, r in parsed_items:
        d_str = dt_obj.strftime("%Y-%m-%d")
        seq = seq_counter.get(d_str, 0) + 1
        seq_counter[d_str] = seq

        km_val = round(float(g.to_num(r.get("距離 (km)"), 0) or 0), 2)
        pace_raw = str(r.get("平均ペース") or "").strip()
        pace_short = pace_raw.replace("/km", "").strip()
        hr_val = g.to_num(r.get("平均心拍"))
        hr_max = g.to_num(r.get("最大心拍"))
        cad_val = g.to_num(r.get("ピッチ"))
        cal_val = g.to_num(r.get("カロリー"))
        te_aer = str(r.get("有酸素TE") or "").strip()
        te_ana = str(r.get("無酸素TE") or "").strip()
        act_name = str(r.get("アクティビティ名") or r.get("詳細種目") or "ランニング").strip()
        run_type = str(r.get("詳細種目") or r.get("種目") or "ランニング").strip()

        stats = [{"label": "距離", "value": f"{km_val:.2f} km", "state": "ok", "sub": ""}]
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
            "dow": g.DOW_JA[dt_obj.weekday()],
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
            "laps": g.parse_sheet_laps(str(r.get("ラップ") or "")),
        }
        if seq > 1:
            doc["seq"] = seq
        if seq == 1 and d_str in health_by_date:
            if "pred" in health_by_date[d_str]:
                doc["pred"] = health_by_date[d_str]["pred"]
            if "vo2" in health_by_date[d_str]:
                doc["vo2"] = health_by_date[d_str]["vo2"]
        history.append(doc)

    history.reverse()
    return history


def cmd_prepare(args: argparse.Namespace) -> int:
    now_jst = datetime.now(g.JST)
    today_d = now_jst.date()
    today_str = today_d.strftime("%Y-%m-%d")

    # 1. Google ドキュメント取得
    res_doc = run_cmd(["gdocs", "readonly", "read", args.doc_id], capture=True)
    TMP_LOG.write_text(res_doc.stdout, encoding="utf-8")

    # 2. Google スプレッドシート取得
    run_cmd(
        ["gsheets", "readonly", "export", args.sheet_id, str(TMP_RUNS_CSV), "--format", "csv", "--sheet", "シート1"],
        capture=True,
    )
    try:
        run_cmd(
            ["gsheets", "readonly", "export", args.sheet_id, str(TMP_HEALTH_CSV), "--format", "csv", "--sheet", "Daily Health"],
            capture=True,
        )
    except subprocess.CalledProcessError as e:
        print(f"WARN: Daily Health の取得をスキップ ({e})", file=sys.stderr)

    # 3. 前回公開データ取得
    prev_data = g.fetch_published_dashboard_data(args.published_url)
    TMP_PREV.write_text(json.dumps(prev_data or {}, ensure_ascii=False), encoding="utf-8")

    # 4. 履歴統合 & 事前集計
    history_rows = parse_sheet_csvs(TMP_RUNS_CSV, TMP_HEALTH_CSV)
    history_rows = g.merge_history_with_prev_evaluations(history_rows, prev_data, today_str)
    TMP_HISTORY.write_text(json.dumps(history_rows, ensure_ascii=False), encoding="utf-8")

    week_summary = g.summarize_week_from_history(history_rows, now_jst)

    prev_summary = "（前回データなし）"
    used_urls: list[str] = []
    if isinstance(prev_data, dict):
        pt = prev_data.get("today") or {}
        pm = prev_data.get("tomorrow") or {}
        prev_summary = (
            f"前回日付: {pt.get('date')} / 種別: {pt.get('type')} / 判定: {pt.get('verdict')} ({pt.get('verdictLabel')})\n"
            f"前回見出し: {pt.get('headline')}\n"
            f"前回提示していた翌日メニュー: {pm.get('date')} {pm.get('title')} — {pm.get('headline')}"
        )
        pn = prev_data.get("news") or {}
        if isinstance(pn.get("url"), str) and pn["url"].startswith("http"):
            used_urls.append(pn["url"])
        for h in (prev_data.get("history") or []):
            if isinstance(h, dict) and isinstance(h.get("news"), dict):
                nu = h["news"].get("u")
                if isinstance(nu, str) and nu.startswith("http") and nu not in used_urls:
                    used_urls.append(nu)

    theme = g.WEEKDAY_NEWS_THEMES.get(today_d.weekday(), "トレーニング")
    first_line = next((l.strip() for l in res_doc.stdout.splitlines() if l.strip()), "（先頭行なし）")

    print(f"=== 準備完了 ({now_jst.strftime('%Y-%m-%d %H:%M JST')} / {g.DOW_JA[today_d.weekday()]}曜) ===")
    print(f"今日の読みものテーマ: {theme}")
    print(f"ログ先頭行: {first_line}")
    print(f"ログ保存先: {TMP_LOG} ({len(res_doc.stdout)} chars)")
    print(f"統合履歴件数: {len(history_rows)} 件 ({TMP_HISTORY})")
    print("\n--- 機械集計済みの走行距離（唯一の正） ---")
    print(week_summary)
    print("\n--- 前回コーチ評価・予定（引き継ぎ参考） ---")
    print(prev_summary)
    print("\n--- 既出ニュースURL（除外対象） ---")
    print("\n".join(used_urls[:10]) if used_urls else "（なし）")
    return 0


def push_gh_pages(public_dir: Path, today_str: str) -> None:
    """public_dir の中身（index.html, widget.json, .nojekyll）だけを gh-pages ブランチへ push する。"""
    remote_url = run_cmd(["git", "remote", "get-url", "origin"], cwd=ROOT, capture=True).stdout.strip()
    # gh auth status で git credential helper が最新であることを保証
    run_cmd(["gh", "auth", "status"], cwd=ROOT, capture=True)

    with tempfile.TemporaryDirectory(prefix="gh_pages_push_") as tmp:
        work = Path(tmp)
        run_cmd(["git", "init", "-b", "gh-pages"], cwd=work, capture=True)
        run_cmd(["git", "remote", "add", "origin", remote_url], cwd=work, capture=True)

        # 既存 gh-pages の履歴があれば親として引き継ぐ（無ければ初回 orphan コミット）
        fetch = subprocess.run(
            ["git", "fetch", "--depth=1", "origin", "gh-pages"],
            cwd=str(work),
            text=True,
            capture_output=True,
            check=False,
        )
        if fetch.returncode == 0:
            run_cmd(["git", "reset", "--soft", "FETCH_HEAD"], cwd=work, capture=True)

        for name in ("index.html", "widget.json"):
            src = public_dir / name
            if src.exists():
                shutil.copy2(src, work / name)
        (work / ".nojekyll").write_text("", encoding="utf-8")

        run_cmd(["git", "add", "-A"], cwd=work, capture=True)
        run_cmd(["git", "commit", "--allow-empty", "-m", f"Publish dashboard {today_str}"], cwd=work, capture=True)
        run_cmd(["git", "push", "origin", "HEAD:gh-pages"], cwd=work, capture=True)
        print(f"gh-pages ブランチへ push 完了 ({today_str})")

    run_cmd(["gh", "workflow", "run", "publish_dashboard.yml", "--ref", "main"], cwd=ROOT, capture=True)
    print("Publish Dashboard ワークフローを起動しました。")


def cmd_publish(args: argparse.Namespace) -> int:
    now_jst = datetime.now(g.JST)
    today_str = now_jst.date().strftime("%Y-%m-%d")

    data_path = Path(args.data_json)
    data = json.loads(data_path.read_text(encoding="utf-8"))

    history_rows: list[dict] = []
    if TMP_HISTORY.exists():
        history_rows = json.loads(TMP_HISTORY.read_text(encoding="utf-8"))

    data = g.normalize_data(data, now_jst, args.doc_id)
    g.recompute_week_from_history(data, history_rows, now_jst)
    if history_rows:
        data["history"] = history_rows

    TMP_DATA_BLOCK.write_text(
        "const DATA = " + json.dumps(data, ensure_ascii=False, indent=2) + ";\n",
        encoding="utf-8",
    )

    out_dir = ROOT / "public"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_html = out_dir / "index.html"
    out_widget = out_dir / "widget.json"

    res = subprocess.run(
        ["node", str(ROOT / "scripts" / "splice_dashboard.js"), str(TMP_DATA_BLOCK), str(out_html)],
        cwd=str(ROOT),
        check=False,
    )
    if res.returncode != 0:
        print("ERROR: splice_dashboard.js の検証に失敗しました。", file=sys.stderr)
        return res.returncode

    res_w = subprocess.run(
        ["node", str(ROOT / "scripts" / "export_widget_data.js"), str(out_html), str(out_widget), "--json"],
        cwd=str(ROOT),
        check=False,
    )
    if res_w.returncode != 0:
        print("ERROR: export_widget_data.js に失敗しました。", file=sys.stderr)
        return res_w.returncode

    if args.push:
        push_gh_pages(out_dir, today_str)

    print(f"完了: {out_html} & {out_widget}")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description="Antigravity 日次ダッシュボード準備・公開ヘルパー")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_prep = sub.add_parser("prepare", help="gdocs/gsheets からログと履歴を取得して事前集計する")
    p_prep.add_argument("--doc-id", default=g.DEFAULT_DOC_ID)
    p_prep.add_argument("--sheet-id", default=g.DEFAULT_SHEET_ID)
    p_prep.add_argument("--published-url", default=g.DEFAULT_PUBLISHED_URL)
    p_prep.set_defaults(func=cmd_prepare)

    p_pub = sub.add_parser("publish", help="DATA JSON を検証・HTML/widget.json 化し、任意で gh-pages へ push する")
    p_pub.add_argument("data_json", help="DATA JSON ファイルのパス")
    p_pub.add_argument("--doc-id", default=g.DEFAULT_DOC_ID)
    p_pub.add_argument("--push", action="store_true", help="gh-pages ブランチへ push して GitHub Pages を更新する")
    p_pub.set_defaults(func=cmd_publish)

    args = p.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
