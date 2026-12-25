#!/usr/bin/env python3
"""
Threads 社群媒體自動發布腳本 — Taiwan Gray Zone Monitor
從 data.json 讀取最新監測數據，產生摘要圖表與可疑船隻航跡圖，
並以 Carousel 格式發布到 Threads。

環境變數:
  THREADS_USER_ID       — Threads 用戶 ID
  THREADS_ACCESS_TOKEN  — Threads API 存取權杖
  THREADS_APP_SECRET    — Threads App Secret
  GITHUB_TOKEN          — GitHub API token（圖片上傳用）
  GEMINI_API_KEY        — Google Gemini API key（LLM 產生貼文用，選填）

Usage: python publish_threads.py [--dry-run] [--mode daily|weekly]
"""
import argparse
import base64
import hashlib
import hmac
import json
import math
import os
import sys
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path

import requests

import supabase_store
from geo_utils import haversine_km as _haversine_km
from map_basemap import TAIWAN_COASTLINE, draw_land  # noqa: F401 (常數保留供相容)

BASE_DIR = Path(__file__).resolve().parent.parent
DOCS_DIR = BASE_DIR / "docs"
DATA_DIR = BASE_DIR / "data"
SRC_DIR = BASE_DIR / "src"

REPO_OWNER = "s0914712"
REPO_NAME = "taiwan-grayzone-monitor"
CHART_DIR = "data/charts"
CHART_FILENAME = "threads_summary.png"
CHART_REPO_PATH = f"{CHART_DIR}/{CHART_FILENAME}"

TW_TZ = timezone(timedelta(hours=8))

# LLM 產文模型（Google Generativelanguage API；可改用 gemini-* 或 gemma-* 系列）
LLM_MODEL = "gemma-4-26b-a4b-it"

# 台灣本島簡化輪廓 (lat, lon) 與陸地底圖繪製都移到 map_basemap.py，
# 由 draw_land() 統一畫真實海岸線（底圖檔缺失時自動退回簡化輪廓）。

MIN_TRACK_POINTS = 15


def _point_near_any_cable(lat, lon, cable_segments, threshold_km=5.0):
    """Check if a point is within threshold_km of any cable segment."""
    for cable in cable_segments:
        pts = cable['points']
        for i in range(len(pts) - 1):
            # Simple point-to-segment check using projection
            lat1, lon1 = pts[i]
            lat2, lon2 = pts[i + 1]
            dx, dy = lat2 - lat1, lon2 - lon1
            if dx == 0 and dy == 0:
                dist = _haversine_km(lat, lon, lat1, lon1)
            else:
                t = max(0, min(1, ((lat - lat1) * dx + (lon - lon1) * dy) / (dx * dx + dy * dy)))
                dist = _haversine_km(lat, lon, lat1 + t * dx, lon1 + t * dy)
            if dist < threshold_km:
                return True
    return False


def _load_cable_segments():
    """載入海纜 GeoJSON，提取台灣周邊的線段座標。

    優先讀 data/cable-geo.json（完整資料）；CI 環境該檔被 gitignore，
    退回讀已提交的 docs/taiwan_cables.json（相同 GeoJSON 結構）。
    """
    cable_file = DATA_DIR / "cable-geo.json"
    if not cable_file.exists():
        cable_file = DOCS_DIR / "taiwan_cables.json"
    if not cable_file.exists():
        return []

    with open(cable_file, 'r', encoding='utf-8') as f:
        data = json.load(f)

    segments = []
    for feat in data.get('features', []):
        slug = feat.get('properties', {}).get('slug', '')
        coords = feat.get('geometry', {}).get('coordinates', [])
        for segment in coords:
            tw_points = []
            for lon, lat in segment:
                if 19 <= lat <= 28 and 115 <= lon <= 130:
                    tw_points.append((lat, lon))
            if len(tw_points) >= 2:
                segments.append({'slug': slug, 'points': tw_points})
    return segments


CARGO_TYPES = {'cargo', 'tanker', 'lng'}


def select_top_suspicious_vessels(n=2):
    """Select top N vessels for visualization.

    Priority: cargo/tanker/lng vessels with highest cable loitering hours.
    Fallback: any suspicious vessel with highest loitering hours.
    """
    susp_file = DATA_DIR / "suspicious_vessels.json"
    if not susp_file.exists():
        print("⚠️ suspicious_vessels.json not found")
        return []

    with open(susp_file, encoding="utf-8") as f:
        data = json.load(f)

    vessels = data.get("suspicious_vessels", [])
    if not vessels:
        return []

    def _loiter_hours(v):
        return v.get("cable_details", {}).get("loiter_slow_hours", 0)

    def _with_track(v):
        route = None
        route_file = DATA_DIR / "vessel_routes" / f"{v['mmsi']}.json"
        if route_file.exists():
            try:
                with open(route_file, encoding="utf-8") as rf:
                    route = json.load(rf)
            except (json.JSONDecodeError, IOError):
                route = None
        if route is None:
            route = supabase_store.fetch_route(v['mmsi'])
        if route is None:
            return None
        track = route.get("track", [])
        return track if len(track) >= MIN_TRACK_POINTS else None

    # Prefer cargo/tanker/lng vessels with cable loitering, sorted by loiter hours
    cargo_loiterers = []
    for v in vessels:
        if v.get("vessel_type") not in CARGO_TYPES:
            continue
        if not v.get("cable_loitering"):
            continue
        track = _with_track(v)
        if track is None:
            continue
        cargo_loiterers.append((_loiter_hours(v), v, track))

    cargo_loiterers.sort(key=lambda x: -x[0])
    if cargo_loiterers:
        return [{**v, "_track": t} for _, v, t in cargo_loiterers[:n]]

    # Fallback: any vessel with highest loitering hours
    fallback = []
    for v in vessels:
        track = _with_track(v)
        if track is None:
            continue
        fallback.append((_loiter_hours(v), v, track))

    fallback.sort(key=lambda x: -x[0])
    return [{**v, "_track": t} for _, v, t in fallback[:n]]


def generate_track_map(vessel, output_path):
    """Generate a dark-themed vessel track map image with cable routes."""
    try:
        import matplotlib
        matplotlib.use('Agg')
        import matplotlib.pyplot as plt
        from matplotlib.collections import LineCollection
    except ImportError:
        print("⚠️ matplotlib not available, skipping track map generation")
        return None

    track = vessel.get("_track", [])
    if len(track) < MIN_TRACK_POINTS:
        return None

    cable_segments = _load_cable_segments()

    lats = [p["lat"] for p in track]
    lons = [p["lon"] for p in track]
    pad = 0.3
    lat_min, lat_max = min(lats) - pad, max(lats) + pad
    lon_min, lon_max = min(lons) - pad, max(lons) + pad

    fig, ax = plt.subplots(figsize=(8, 8))
    fig.patch.set_facecolor('#0a1628')
    ax.set_facecolor('#0a1628')

    # Land basemap (real coastlines: Taiwan + China coast + offshore islands)
    draw_land(ax, (lat_min, lat_max, lon_min, lon_max))

    # Cable routes within bounding box
    for cable in cable_segments:
        pts = cable['points']
        clats = [p[0] for p in pts]
        clons = [p[1] for p in pts]
        # Filter to visible area
        visible = any(lat_min - 0.5 <= la <= lat_max + 0.5 and
                       lon_min - 0.5 <= lo <= lon_max + 0.5
                       for la, lo in zip(clats, clons))
        if visible:
            ax.plot(clons, clats, color='#00f5ff', alpha=0.25, linewidth=0.8,
                    linestyle='--', zorder=2)

    # Vessel track with per-segment coloring
    segments = []
    colors = []
    for i in range(len(track) - 1):
        p1, p2 = track[i], track[i + 1]
        segments.append([(p1["lon"], p1["lat"]), (p2["lon"], p2["lat"])])

        heading_change = abs(p2.get("heading", 0) - p1.get("heading", 0))
        if heading_change > 180:
            heading_change = 360 - heading_change
        is_slow = p1.get("speed", 99) < 8.0
        is_near_cable = _point_near_any_cable(p1["lat"], p1["lon"], cable_segments)
        is_suspicious = (is_slow and is_near_cable) or heading_change > 45
        colors.append('#ff3366' if is_suspicious else '#00ff88')

    lc = LineCollection(segments, colors=colors, linewidths=1.8, zorder=3)
    ax.add_collection(lc)

    # Start / end markers
    ax.plot(track[0]["lon"], track[0]["lat"], 'o', color='#00ff88',
            markersize=8, zorder=4, markeredgecolor='white', markeredgewidth=0.5)
    ax.plot(track[-1]["lon"], track[-1]["lat"], 's', color='#ff3366',
            markersize=8, zorder=4, markeredgecolor='white', markeredgewidth=0.5)

    # Annotation box
    name_raw = vessel.get("names", ["Unknown"])[0]
    name = name_raw.split("--")[0]  # Strip AIS confidence suffix
    mmsi = vessel.get("mmsi", "?")
    cable_det = vessel.get("cable_details", {})
    zigzag_det = vessel.get("zigzag_details", {})
    loiter_h = round(vessel.get("_recent_loiter_hours",
                                cable_det.get("loiter_slow_hours", 0)) or 0)
    turns = zigzag_det.get("turn_count", 0)
    n_names = len(vessel.get("names", []))

    info_lines = [
        f"{name}  (MMSI: {mmsi})",
        f"Risk: {vessel.get('risk_level', '?').upper()} ({vessel.get('risk_score', '?')}/15)",
        f"Turns: {turns} | Cable loiter: {loiter_h}h | Names: {n_names}",
    ]
    if track:
        t_start = track[0].get("t", "")[:10]
        t_end = track[-1].get("t", "")[:10]
        info_lines.append(f"Track: {t_start} → {t_end}  ({len(track)} pts)")

    info_text = "\n".join(info_lines)
    ax.text(0.02, 0.98, info_text, transform=ax.transAxes, fontsize=8,
            color='#e8eef7', verticalalignment='top',
            bbox=dict(boxstyle='round,pad=0.5', facecolor='#141e32', alpha=0.9,
                      edgecolor='#2a3a5a'),
            zorder=5)

    # Legend
    ax.plot([], [], color='#ff3366', linewidth=2, label='Suspicious (slow near cable / zigzag)')
    ax.plot([], [], color='#00ff88', linewidth=2, label='Normal transit')
    ax.plot([], [], '--', color='#00f5ff', alpha=0.5, linewidth=1, label='Submarine cables')
    ax.legend(loc='lower right', fontsize=7, facecolor='#141e32', edgecolor='#2a3a5a',
              labelcolor='#8aa4c8')

    # Grid
    ax.set_xlim(lon_min, lon_max)
    ax.set_ylim(lat_min, lat_max)
    ax.tick_params(colors='#2a3a5a', labelsize=7)
    ax.grid(True, color='#1a2a40', linewidth=0.5, alpha=0.5)
    for spine in ax.spines.values():
        spine.set_color('#2a3a5a')

    ax.set_aspect('equal')
    ax.set_xlabel('Longitude', color='#445566', fontsize=8)
    ax.set_ylabel('Latitude', color='#445566', fontsize=8)

    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    fig.savefig(output_path, dpi=200, bbox_inches='tight', facecolor='#0a1628')
    plt.close(fig)
    print(f"✅ Track map saved: {output_path}")
    return output_path


def generate_summary(mode="daily"):
    """Run generate_summary.py and return the summary dict."""
    # Import the summary module directly
    sys.path.insert(0, str(SRC_DIR))
    from generate_summary import load_data, compute_daily_summary, compute_weekly_summary

    data = load_data()
    if mode == "weekly":
        return compute_weekly_summary(data), data
    return compute_daily_summary(data), data


def generate_chart(summary, output_path):
    """Generate a simple summary chart image for the Threads post."""
    try:
        import matplotlib
        matplotlib.use('Agg')
        import matplotlib.pyplot as plt
        import matplotlib.patches as mpatches
    except ImportError:
        print("⚠️ matplotlib not available, skipping chart generation")
        return None

    fig, ax = plt.subplots(figsize=(8, 4.5))
    fig.patch.set_facecolor('#0a1628')
    ax.set_facecolor('#0a1628')

    date_str = datetime.now(TW_TZ).strftime("%Y/%m/%d")
    is_weekly = summary.get("type") == "weekly"
    title = f"Taiwan Gray Zone {'Weekly' if is_weekly else 'Daily'} Report — {date_str}"

    ax.text(0.5, 0.92, title, transform=ax.transAxes,
            fontsize=16, fontweight='bold', color='#00f5ff',
            ha='center', va='top')

    # Key metrics as large text blocks
    metrics = [
        ("AIS Vessels", f"{summary.get('ais_total', 0):,}", "#00f5ff"),
        ("Dark Vessels", f"{summary.get('dark_vessels_total', 0)}", "#ff6b6b"),
        ("Suspicious", f"{summary.get('suspicious_count', 0)}", "#ffd93d"),
        ("LNG/Gas", f"{summary.get('lng_vessels', 0)}", "#f0e130"),
        ("ID Changes", f"{summary.get('identity_changes_24h', 0)}", "#ff8800"),
    ]

    n = len(metrics)
    for i, (label, value, color) in enumerate(metrics):
        x = (i + 0.5) / n
        # Value
        ax.text(x, 0.55, value, transform=ax.transAxes,
                fontsize=28, fontweight='bold', color=color,
                ha='center', va='center')
        # Label
        ax.text(x, 0.35, label, transform=ax.transAxes,
                fontsize=10, color='#8899aa',
                ha='center', va='center')

    # FOC info
    foc = summary.get("foc_vessels", 0)
    total = max(summary.get("ais_total", 1), 1)
    pct = round(foc / total * 100, 1)
    ax.text(0.5, 0.12, f"FOC Vessels: {foc} ({pct}%)  |  Cable Faults: {summary.get('cable_faults', 0)}",
            transform=ax.transAxes, fontsize=10, color='#667788', ha='center')

    ax.text(0.5, 0.03, "Taiwan Gray Zone Monitor — s0914712.github.io/taiwan-grayzone-monitor",
            transform=ax.transAxes, fontsize=8, color='#445566', ha='center')

    ax.axis('off')
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    fig.savefig(output_path, dpi=150, bbox_inches='tight', facecolor='#0a1628')
    plt.close(fig)
    print(f"✅ Chart saved: {output_path}")
    return output_path


def _upload_single_file_to_github(local_path, repo_path, github_token):
    """Upload a single file to GitHub repo, return raw URL."""
    url = f"https://api.github.com/repos/{REPO_OWNER}/{REPO_NAME}/contents/{repo_path}"
    headers = {
        "Authorization": f"Bearer {github_token}",
        "Accept": "application/vnd.github.v3+json",
    }

    with open(local_path, "rb") as f:
        content_b64 = base64.b64encode(f.read()).decode()

    sha = None
    resp = requests.get(url, headers=headers)
    if resp.status_code == 200:
        sha = resp.json().get("sha")

    payload = {
        "message": f"Update Threads chart — {datetime.now(TW_TZ).strftime('%Y-%m-%d')}",
        "content": content_b64,
        "branch": "main",
    }
    if sha:
        payload["sha"] = sha

    resp = requests.put(url, headers=headers, json=payload)
    if resp.status_code not in (200, 201):
        print(f"❌ GitHub upload failed for {repo_path}: {resp.status_code} {resp.text}")
        return None

    cache_bust = int(datetime.now().timestamp())
    raw_url = (
        f"https://raw.githubusercontent.com/{REPO_OWNER}/{REPO_NAME}"
        f"/main/{repo_path}?t={cache_bust}"
    )
    print(f"✅ Uploaded: {raw_url}")
    return raw_url


def upload_charts_to_github(chart_files, github_token):
    """Upload multiple chart images to GitHub. Returns list of raw URLs.

    chart_files: list of (local_path, repo_path) tuples
    """
    urls = []
    for local_path, repo_path in chart_files:
        url = _upload_single_file_to_github(local_path, repo_path, github_token)
        if url:
            urls.append(url)
    return urls


def collect_5day_briefing(data):
    """Collect recent 5-day statistics from ais_history.json for LLM context."""
    history_path = DOCS_DIR / "ais_history.json"
    if not history_path.exists():
        return None

    with open(history_path, encoding="utf-8") as f:
        history = json.load(f)

    now = datetime.now(TW_TZ)
    cutoff = (now - timedelta(days=5)).strftime("%Y-%m-%d")
    recent = [e for e in history if e.get("date", "") >= cutoff]
    if not recent:
        return None

    # Aggregate per-day stats
    from collections import defaultdict
    daily = defaultdict(lambda: {"counts": [], "fishing": [], "suspicious": [], "by_type": defaultdict(list)})
    for e in recent:
        day = e["date"][:10]
        s = e.get("stats", {})
        daily[day]["counts"].append(s.get("total_vessels", 0))
        daily[day]["fishing"].append(s.get("fishing_vessels", 0))
        daily[day]["suspicious"].append(s.get("suspicious_count", 0))
        for t, c in s.get("by_type", {}).items():
            daily[day]["by_type"][t].append(c)

    days_summary = []
    for day in sorted(daily.keys()):
        d = daily[day]
        avg_total = round(sum(d["counts"]) / len(d["counts"]))
        avg_fishing = round(sum(d["fishing"]) / len(d["fishing"]))
        max_susp = max(d["suspicious"]) if d["suspicious"] else 0
        types_avg = {t: round(sum(v) / len(v)) for t, v in d["by_type"].items()}
        days_summary.append({
            "date": day,
            "avg_vessels": avg_total,
            "avg_fishing": avg_fishing,
            "max_suspicious": max_susp,
            "types": types_avg,
        })

    # Current snapshot extras
    susp_analysis = data.get("suspicious_analysis", {})
    dark = data.get("dark_vessels", {})
    identity = data.get("identity_events", {})

    # LNG vessels from current snapshot
    vessels = data.get("ais_snapshot", {}).get("vessels", [])
    lng_count = sum(1 for v in vessels if v.get("is_lng"))

    return {
        "days": days_summary,
        "current_suspicious_count": susp_analysis.get("summary", {}).get("suspicious_count", 0),
        "dark_vessels_total": dark.get("overall", {}).get("dark_vessels", 0),
        "identity_changes_24h": identity.get("summary", {}).get("count_24h", 0),
        "identity_changes_7d": identity.get("summary", {}).get("count_7d", 0),
        "lng_vessels": lng_count,
    }


def _load_eternal1_context():
    """Load ETERNAL 1 (MMSI 677058400) current intelligence for LLM prompt."""
    susp_file = DATA_DIR / "suspicious_vessels.json"
    if not susp_file.exists():
        return ""
    with open(susp_file, encoding="utf-8") as f:
        data = json.load(f)

    all_vessels = data.get("suspicious_vessels", []) + data.get("all_classifications", [])
    for v in all_vessels:
        if v.get("mmsi") != "677058400":
            continue
        cable_det = v.get("cable_details", {})
        zigzag_det = v.get("zigzag_details", {})
        spoof_det = v.get("spoof_physics_details", {})
        dark_count = sum(
            1 for a in v.get("ais_anomalies", []) if a.get("type") == "going_dark"
        )
        cables = ", ".join(cable_det.get("cables_nearby", []))
        return (
            f"\n\n本週重點船隻 ETERNAL 1（MMSI: 677058400）最新情資：\n"
            f"- 旗籍：坦尚尼亞（FOC 權宜旗籍，MID 677）\n"
            f"- 風險等級：{v.get('risk_level', '?').upper()}（評分 {v.get('risk_score', '?')}）\n"
            f"- 距海纜最近：{cable_det.get('min_distance_km', '?')} km（靠近 {cables}）\n"
            f"- 海纜旁低速徘徊：{cable_det.get('loiter_slow_hours', 0):.1f} 小時（<8kn）\n"
            f"- Z字型大幅轉向：{zigzag_det.get('turn_count', 0)} 次"
            f"（平均轉向幅度 {zigzag_det.get('avg_heading_change', 0):.1f}°）\n"
            f"- AIS 訊號消失：{dark_count} 次\n"
            f"- AIS 航向物理異常：{spoof_det.get('bearing_mismatch_count', 0)} 次"
            f"（回報航向與計算航向差 >60°，疑似 AIS 數據造假）\n"
            f"- 目前幾乎靜止（速度 0.2kn），停在台灣灘漁場附近\n"
            f"- 目的地持續異常變更（最近一次改為香港）\n"
            f"- IMO 欄位存在不一致，疑似身份操弄\n"
            f"- 行為高度符合「錨拖海纜」或「主動偵察水下設施」特徵"
        )
    return ""


def _collect_gov_vessels_context(data):
    """彙整目前在監測海域的中國公務/關注船（海警/海巡/海救/科研），供 LLM 撰文。"""
    try:
        sys.path.insert(0, str(SRC_DIR))
        from fetch_ais_data import classify_gov_vessel
    except Exception:
        return ""

    vessels = (data.get("ais_snapshot", {}) or {}).get("vessels", []) or []
    cat_label = {
        "coastguard": "海警船",
        "msa": "海巡（海事局）公務船",
        "rescue": "海救（救助局）公務船",
        "research": "科研／情報船",
    }
    groups = {k: [] for k in cat_label}
    for v in vessels:
        cat = classify_gov_vessel(v.get("name", ""))
        if cat in groups:
            groups[cat].append(v)
    if not any(groups.values()):
        return ""

    lines = ["\n\n目前在監測海域的中國公務／關注船（依船名關鍵字辨識）："]
    for cat, label in cat_label.items():
        vs = groups[cat]
        if not vs:
            continue
        names = []
        for v in vs[:6]:
            nm = (v.get("name") or "").strip() or f"MMSI-{v.get('mmsi')}"
            names.append(f"{nm}（{round(v.get('lat', 0), 2)}N,{round(v.get('lon', 0), 2)}E）")
        lines.append(f"- {label}：{len(vs)} 艘 — " + "；".join(names))
    return "\n".join(lines)


def generate_llm_post(summary, data, top_vessels=None):
    """Use Gemini API to generate a witty, informative 5-day briefing for Threads."""
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        print("⚠️ GEMINI_API_KEY not set, falling back to template text")
        return None

    briefing = collect_5day_briefing(data)
    if not briefing:
        print("⚠️ No 5-day history available, falling back to template text")
        return None

    # Build context for LLM
    days_text = []
    for d in briefing["days"]:
        types_str = ", ".join(f"{t}: {c}" for t, c in sorted(d["types"].items(), key=lambda x: -x[1])[:5])
        days_text.append(
            f"  {d['date']}: 平均 {d['avg_vessels']} 艘 (漁船 {d['avg_fishing']}, "
            f"可疑 {d['max_suspicious']}) [{types_str}]"
        )

    context = f"""近 5 日台灣周邊灰色地帶海域監測數據：
{chr(10).join(days_text)}

今日摘要：
- AIS 船隻總數: {summary.get('ais_total', 0)}
- SAR 暗船: {briefing['dark_vessels_total']}
- 可疑船隻 (CSIS 方法): {briefing['current_suspicious_count']}
- LNG/天然氣船: {summary.get('lng_vessels', 0)}
- 24h 內 AIS 身份變更: {briefing['identity_changes_24h']}
- 7日內身份變更: {briefing['identity_changes_7d']}
- 權宜船 (FOC): {summary.get('foc_vessels', 0)}"""

    # Add suspicious vessel context if available
    vessel_context = ""
    if top_vessels:
        vessel_lines = []
        for v in top_vessels:
            name_raw = v.get("names", ["Unknown"])[0]
            name = name_raw.split("--")[0]
            cable_det = v.get("cable_details", {})
            zigzag_det = v.get("zigzag_details", {})
            cables_nearby = cable_det.get("cables_nearby", [])
            loiter_hours = round(cable_det.get("loiter_slow_hours", 0))
            loiter_days = round(loiter_hours / 24, 1)
            loiter_str = f"{loiter_days} 天（{loiter_hours} 小時）" if loiter_hours >= 24 else f"{loiter_hours} 小時"
            vtype = v.get("vessel_type", "unknown")
            vessel_lines.append(
                f"- MMSI: {v['mmsi']} | 船型: {vtype} | 名稱: {name}\n"
                f"  在海纜附近低速滯留: {loiter_str}\n"
                f"  靠近海纜: {', '.join(cables_nearby[:3]) if cables_nearby else 'N/A'}\n"
                f"  風險等級: {v.get('risk_level', '?')} | 分數: {v.get('risk_score', '?')}"
            )
        vessel_context = "\n\n本週海纜附近滯留最久的貨輪：\n" + "\n".join(vessel_lines)

    has_vessel_images = bool(top_vessels)
    eternal1_context = _load_eternal1_context()
    gov_context = _collect_gov_vessels_context(data)

    prompt = f"""你是一條養在 GitHub 上的蝦子，每天被煮人狂操，工作根本做不完。
請用這個角色設定，根據以下近 5 天的數據，用**中文**撰寫一則 Threads 週報貼文。

角色背景（重要，請自然融入文章中）：
你每 2 小時要跑一次 AIS 抓船隻位置，每 12 小時跑一次完整分析流程
（依序：抓 SAR 暗船 → 偵測換手交易 → 威脅評分 → 輸出航跡 → 產出儀表板），
每週還要幫煮人生這篇 Threads。工作清單沒有盡頭，蝦子快撐不住了。
要求：
1. 開頭讓蝦子大聲抱怨工作排程有多爆：每 2 小時、每 12 小時、每週 Threads，煮人到底有沒有在考慮蝦子的感受
2. 中間自然帶出偵測邏輯：分數怎麼算的、這週有沒有高風險船隻、蝦子的看法
3. 重點報告本周商船危險係數最高者
4. 若資料中出現中國公務／關注船（海警、海巡、海救、科研／情報船），務必用一段話點名說明牠們的「入侵」意涵：
   - 海警船：以執法為名在台灣周邊海域常態化巡弋、施壓，是典型灰色地帶脅迫手段
   - 科研／情報船（如「同濟號」「向陽紅18號」「東方紅3號」）：名為海洋科研，實則曾涉嫌違法投放儀器、闖入台灣限制水域進行水文與海底地形測繪，具軍事偵察用途
   只描述資料中實際出現的船種，沒出現的就別硬掰
5. 結尾蝦子小聲吐槽：「附帶一提，現在幫我生這篇文的是 Gemma。但煮人你看看這串 context 有多長，Gemma 的 token 根本不夠用啊。下次能不能麻煩用 Claude token 來餵我？蝦子謝謝。」
6. 語氣：詼諧幽默、知性、帶點怨氣但不失專業，就是一條工作過量快崩潰的蝦子
7. 長度：{"150~250 字" if has_vessel_images else "250~400 字"}
8. emoji 只用一次 🦐，放在最合適的地方
9. 最後一行加上: https://s0914712.github.io/taiwan-grayzone-monitor/
10. 不要用 markdown 格式，純文字即可

{context}{vessel_context}{gov_context}{eternal1_context}

直接輸出貼文內容，不要加任何前言或解釋。"""

    try:
        resp = requests.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{LLM_MODEL}:generateContent?key={api_key}",
            headers={
                "content-type": "application/json",
            },
            json={
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {
                    "maxOutputTokens": 320,
                    "temperature": 0.9,
                },
            },
            timeout=30,
        )
        if resp.status_code != 200:
            print(f"⚠️ LLM API error ({LLM_MODEL}): {resp.status_code} {resp.text[:200]}")
            return None

        result = resp.json()
        text = result["candidates"][0]["content"]["parts"][0]["text"].strip()
        print(f"✅ LLM generated post ({len(text)} chars)")
        return text

    except Exception as e:
        print(f"⚠️ LLM API call failed ({LLM_MODEL}): {e}")
        return None


def compose_post_text(summary, data=None, top_vessels=None):
    """Compose Threads post text — try LLM first, fall back to template."""
    if data:
        llm_text = generate_llm_post(summary, data, top_vessels=top_vessels)
        if llm_text:
            return llm_text

    # Fallback: deterministic template
    from generate_summary import format_text_report
    text = format_text_report(summary)
    text += "\n\nhttps://s0914712.github.io/taiwan-grayzone-monitor/"
    return text


def _make_appsecret_proof(access_token, app_secret):
    """Generate appsecret_proof = HMAC-SHA256(access_token, app_secret)."""
    return hmac.new(
        app_secret.encode("utf-8"),
        access_token.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


THREADS_MAX_CHARS = 500
THREADS_IMAGE_CHARS = 150  # Each image attachment counts as 150 chars

THREADS_FOOTER = (
    "\n\n#TaiwanSecurity #GrayZone #OSINT #MaritimeSecurity"
    "\nhttps://s0914712.github.io/taiwan-grayzone-monitor/"
)


def _truncate_for_threads(text, n_images=0):
    """Ensure text fits within Threads character limit.

    Each image counts as 150 chars against the 500-char limit.
    Preserves the standard footer (hashtags + URL) and truncates the body,
    adding '…' if needed.
    """
    limit = THREADS_MAX_CHARS - n_images * THREADS_IMAGE_CHARS
    if len(text) <= limit:
        return text

    footer = THREADS_FOOTER
    # Strip existing footer variants so we don't double-append
    for marker in ("#TaiwanSecurity", "https://s0914712"):
        idx = text.find(marker)
        if idx != -1:
            text = text[:idx].rstrip()
            break

    max_body = limit - len(footer) - 1  # -1 for the ellipsis
    body = text[:max_body].rstrip()
    # Try to break at a sentence boundary (。！？\n)
    for sep in ('。', '！', '？', '\n'):
        cut = body.rfind(sep)
        if cut > max_body * 0.6:  # Don't cut too aggressively
            body = body[:cut + 1]
            break
    else:
        body = body + '…'

    result = body + footer
    # Final safety hard-cut
    if len(result) > limit:
        result = result[:limit - 1] + '…'
    print(f"ℹ️ Text truncated to {len(result)} chars (limit={limit}, images={n_images})")
    return result


def publish_to_threads(text, image_urls, user_id, access_token, app_secret):
    """Publish to Threads. Single image or text-only."""
    text = _truncate_for_threads(text, n_images=len(image_urls))
    base_url = "https://graph.threads.net/v1.0"
    proof = _make_appsecret_proof(access_token, app_secret) if app_secret else None

    def _auth_params():
        params = {"access_token": access_token}
        if proof:
            params["appsecret_proof"] = proof
        return params

    if len(image_urls) >= 2:
        # ── Carousel flow ────────────────────────────────────
        print(f"📎 Creating carousel with {len(image_urls)} images...")
        child_ids = []
        for url in image_urls:
            resp = requests.post(f"{base_url}/{user_id}/threads", data={
                "media_type": "IMAGE",
                "image_url": url,
                "is_carousel_item": "true",
                **_auth_params(),
            })
            if resp.status_code != 200:
                print(f"⚠️ Child container failed: {resp.status_code} {resp.text}")
                continue
            child_ids.append(resp.json()["id"])
            print(f"  ✅ Child container: {resp.json()['id']}")

        if len(child_ids) < 2:
            # Not enough children for carousel — fall back to single image
            print("⚠️ Not enough carousel items, falling back to single image")
            image_urls = image_urls[:1]
        else:
            resp = requests.post(f"{base_url}/{user_id}/threads", data={
                "media_type": "CAROUSEL",
                "children": ",".join(child_ids),
                "text": text,
                **_auth_params(),
            })
            if resp.status_code != 200:
                print(f"⚠️ Carousel container failed: {resp.status_code} {resp.text}")
                print("⚠️ Falling back to single image post")
                image_urls = image_urls[:1]
            else:
                container_id = resp.json()["id"]
                print(f"✅ Carousel container created: {container_id}")
                print("⏳ Waiting 45s for Threads to process carousel...")
                time.sleep(45)

                resp = requests.post(f"{base_url}/{user_id}/threads_publish", data={
                    "creation_id": container_id,
                    **_auth_params(),
                })
                if resp.status_code != 200:
                    print(f"❌ Carousel publish failed: {resp.status_code} {resp.text}")
                    sys.exit(1)
                result = resp.json()
                print(f"✅ Carousel published! Post ID: {result.get('id')}")
                return result

    # ── Single image or text-only flow ────────────────────
    image_url = image_urls[0] if image_urls else None
    create_params = {
        "media_type": "IMAGE" if image_url else "TEXT",
        "text": text,
        **_auth_params(),
    }
    if image_url:
        create_params["image_url"] = image_url

    resp = requests.post(f"{base_url}/{user_id}/threads", data=create_params)
    if resp.status_code != 200:
        print(f"❌ Create container failed: {resp.status_code} {resp.text}")
        sys.exit(1)

    container_id = resp.json().get("id")
    print(f"✅ Media container created: {container_id}")

    wait_sec = 30 if image_url else 5
    print(f"⏳ Waiting {wait_sec}s for Threads to process...")
    time.sleep(wait_sec)

    publish_params = {"creation_id": container_id, **_auth_params()}
    resp = requests.post(f"{base_url}/{user_id}/threads_publish", data=publish_params)
    if resp.status_code != 200:
        print(f"❌ Publish failed: {resp.status_code} {resp.text}")
        sys.exit(1)

    result = resp.json()
    print(f"✅ Published! Post ID: {result.get('id')}")
    return result


def check_threads_token(user_id, access_token, app_secret):
    """唯讀檢查權杖（GET /me），不發文。長效權杖 60 天過期，排程停了幾個月就會失效。"""
    params = {"fields": "id,username", "access_token": access_token}
    if app_secret:
        params["appsecret_proof"] = _make_appsecret_proof(access_token, app_secret)
    try:
        r = requests.get("https://graph.threads.net/v1.0/me", params=params, timeout=30)
    except requests.RequestException as e:
        print(f"❌ Threads 權杖檢查連線失敗：{e}")
        return False
    if r.status_code != 200:
        err = (r.json().get("error", {}) if r.headers.get("content-type", "").startswith("application/json") else {})
        print(f"❌ Threads 權杖無效或已過期（HTTP {r.status_code}，{err.get('type', '')} {err.get('code', '')}"
              f"/{err.get('error_subcode', '')}：{err.get('message', '')}）："
              "請重新產生長效權杖並更新 THREADS_ACCESS_TOKEN secret")
        return False
    me = r.json()
    if user_id and str(me.get("id")) != str(user_id):
        print(f"⚠️ 權杖帳號 id 與 THREADS_USER_ID 不符")
    print(f"✅ Threads 權杖有效（@{me.get('username')}）")
    return True


def publish_prepared(post_file, dry_run=False):
    """發一則人工確認過的貼文（`publish-threads.yml` 的 `post_file` 輸入）。

    post_file 是 repo 內的 JSON：`{"text": "...", "images": ["data/threads/x.png", ...]}`。
    圖片要已經 commit，網址釘在本次執行的 commit（`GITHUB_SHA`），之後改檔也不會換圖。
    文字超過字數上限就直接失敗，不自動截斷——確認過的文字不能被改掉。
    """
    post = json.loads((BASE_DIR / post_file).read_text(encoding="utf-8"))
    text = (post.get("text") or "").strip()
    images = post.get("images") or []
    missing = [p for p in images if not (BASE_DIR / p).exists()]
    if not text or missing:
        print(f"❌ 貼文檔不完整：text={'有' if text else '無'}，缺圖 {missing}")
        sys.exit(1)
    limit = THREADS_MAX_CHARS - len(images) * THREADS_IMAGE_CHARS
    print("\n📝 Post content:\n" + "─" * 40 + f"\n{text}\n  [{len(text)}/{limit} chars]\n" + "─" * 40)
    if len(text) > limit:
        print(f"❌ 超過字數上限 {limit}（{len(images)} 張圖各佔 {THREADS_IMAGE_CHARS}）")
        sys.exit(1)
    repo = os.environ.get("GITHUB_REPOSITORY") or f"{REPO_OWNER}/{REPO_NAME}"
    sha = os.environ.get("GITHUB_SHA") or "main"
    image_urls = [f"https://raw.githubusercontent.com/{repo}/{sha}/{p}" for p in images]
    for u in image_urls:
        print(f"🖼  {u}")
    user_id = (os.environ.get("THREADS_USER_ID") or "").strip()
    access_token = (os.environ.get("THREADS_ACCESS_TOKEN") or "").strip()  # 貼上時常多帶換行
    app_secret = (os.environ.get("THREADS_APP_SECRET") or "").strip()
    has_creds = all([user_id, access_token, app_secret])
    if has_creds and not check_threads_token(user_id, access_token, app_secret):
        sys.exit(1)
    if dry_run:
        print("\n🏁 Dry-run mode — not publishing")
        return
    if not has_creds:
        print("❌ Missing Threads API env vars (THREADS_USER_ID, THREADS_ACCESS_TOKEN, THREADS_APP_SECRET)")
        sys.exit(1)
    print(f"📤 Publishing prepared post to Threads ({len(image_urls)} image(s))...")
    publish_to_threads(text, image_urls, user_id, access_token, app_secret)
    print("\n🎉 Done!")


def main():
    parser = argparse.ArgumentParser(description="Publish Taiwan Gray Zone Monitor summary to Threads")
    parser.add_argument("--dry-run", action="store_true", help="Preview content without publishing")
    parser.add_argument("--mode", choices=["daily", "weekly"], default="daily", help="Report type")
    parser.add_argument("--chart-dir", default=str(BASE_DIR / CHART_DIR), help="Chart output directory")
    parser.add_argument("--post-file", help="發一則已確認的貼文（repo 內 JSON：text + images），不產生週報")
    args = parser.parse_args()

    if args.post_file:
        publish_prepared(args.post_file, dry_run=args.dry_run)
        return

    # 1. Generate summary
    print("📊 Generating summary...")
    summary, data = generate_summary(args.mode)
    print(f"  AIS: {summary['ais_total']} | Dark: {summary.get('dark_vessels_total', 0)} | "
          f"Suspicious: {summary.get('suspicious_count', 0)} | LNG: {summary.get('lng_vessels', 0)}")

    # 2. Select top vessel for track map (loitering cargo, top 1 only)
    print("🔍 Selecting top suspicious vessel...")
    top_vessels = select_top_suspicious_vessels(n=1)
    for v in top_vessels:
        name = v.get("names", ["?"])[0].split("--")[0]
        loiter_h = v.get("cable_details", {}).get("loiter_slow_hours", 0)
        print(f"  → {name} (MMSI: {v['mmsi']}, loiter: {loiter_h}h)")

    # 3. Generate track map for top vessel (1 image only)
    chart_path = None
    chart_repo_path = None
    if top_vessels:
        v = top_vessels[0]
        mmsi = v["mmsi"]
        map_path = os.path.join(args.chart_dir, f"threads_track_{mmsi}.png")
        print(f"🗺️  Generating track map for {mmsi}...")
        result = generate_track_map(v, map_path)
        if result:
            chart_path = result
            chart_repo_path = f"{CHART_DIR}/threads_track_{mmsi}.png"

    # 4. Compose post text (LLM-powered, 1 image → 350 char limit)
    has_image = chart_path is not None
    post_text = compose_post_text(summary, data, top_vessels=top_vessels or None)
    print("\n📝 Post content:")
    print("─" * 40)
    print(post_text)
    print(f"  [{len(post_text)} chars]")
    print("─" * 40)

    if args.dry_run:
        print("\n🏁 Dry-run mode — not publishing")
        return

    # 5. Upload track map to GitHub (if generated)
    image_urls = []
    github_token = os.environ.get("GITHUB_TOKEN")
    if has_image and github_token:
        print("📤 Uploading track map to GitHub...")
        image_urls = upload_charts_to_github([(chart_path, chart_repo_path)], github_token)
    elif has_image:
        print("⚠️ GITHUB_TOKEN not set, skipping image upload")

    # 6. Publish to Threads
    user_id = os.environ.get("THREADS_USER_ID")
    access_token = os.environ.get("THREADS_ACCESS_TOKEN")
    app_secret = os.environ.get("THREADS_APP_SECRET")

    if not all([user_id, access_token, app_secret]):
        print("❌ Missing Threads API env vars (THREADS_USER_ID, THREADS_ACCESS_TOKEN, THREADS_APP_SECRET)")
        sys.exit(1)

    print(f"📤 Publishing to Threads ({len(image_urls)} image(s))...")
    publish_to_threads(post_text, image_urls, user_id, access_token, app_secret)
    print("\n🎉 Done!")


if __name__ == "__main__":
    main()
