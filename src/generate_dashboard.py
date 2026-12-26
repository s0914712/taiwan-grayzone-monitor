#!/usr/bin/env python3
"""
================================================================================
Dashboard 資料生成腳本
Generate dashboard-ready data from vessel monitoring
================================================================================
"""

import json
import re
import shutil
from datetime import datetime, timezone, timedelta
from pathlib import Path

from io_utils import atomic_write_json

DATA_DIR = Path("data")
DOCS_DIR = Path("docs")
DOCS_DIR.mkdir(exist_ok=True)

# 各資料源的新鮮度設定（供前端「資料健康」狀態表使用）
# key, 中文標籤, 英文標籤, 來源檔, 預期更新間隔（小時）
DATA_SOURCE_SPECS = [
    ('ais',            'AIS 船舶定位',  'AIS vessel positions',      DATA_DIR / 'ais_snapshot.json',       2),
    ('dark_vessels',   'SAR 暗船偵測',  'SAR dark-vessel detection', DATA_DIR / 'dark_vessels.json',       12),
    ('sar_ais_match',  'SAR×AIS 重比對', 'SAR–AIS local re-match',   DATA_DIR / 'sar_ais_matches.json',    12),
    ('suspicious',     '可疑船隻分析',  'Suspicious-vessel analysis', DATA_DIR / 'suspicious_vessels.json', 12),
    ('ship_transfers', '旁靠偵測',      'Ship-to-ship transfers',    DATA_DIR / 'ship_transfers.json',      2),
    ('identity',       'AIS 身分變更',  'AIS identity changes',      DATA_DIR / 'identity_events.json',      2),
    ('scfi',           'SCFI 運價指數', 'SCFI freight index',        DATA_DIR / 'scfi_history.json',       168),
    ('cable_status',   '海纜狀態',      'Submarine cable status',    DOCS_DIR / 'cable_status.json',        24),
]


def _normalize_iso(v):
    """修正部分來源檔的時間戳瑕疵（例如同時帶 +00:00 與 Z）。"""
    s = v.strip()
    if s.endswith('Z') and ('+00:00' in s or '+0000' in s):
        s = s[:-1]  # 去掉多餘的尾端 Z
    return s


def _source_updated_at(path):
    """取得資料源的 updated_at（ISO 字串），優先讀檔內欄位，否則退回檔案 mtime。"""
    if not path.exists():
        return None
    try:
        with open(path, 'r', encoding='utf-8') as f:
            d = json.load(f)
        if isinstance(d, dict):
            for k in ('updated_at', 'generated_at', 'timestamp', 'last_updated'):
                v = d.get(k)
                if isinstance(v, str) and v:
                    return _normalize_iso(v)
    except (OSError, ValueError):
        pass
    try:
        mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
        return mtime.isoformat().replace('+00:00', 'Z')
    except OSError:
        return None


def build_data_sources():
    """組出各資料源的新鮮度清單；status 由前端依 updated_at 即時計算。"""
    sources = []
    for key, label, label_en, path, interval in DATA_SOURCE_SPECS:
        sources.append({
            'key': key,
            'label': label,
            'label_en': label_en,
            'updated_at': _source_updated_at(path),
            'interval_hours': interval,
        })
    return sources


# 暗船每日歷史持久檔（跨執行累積，避免 vessel_monitoring 趨勢凍結）
DARK_HISTORY_PATH = DATA_DIR / 'dark_vessel_history.json'
DARK_HISTORY_MAX_DAYS = 365


def repair_all_dark_entries(history, min_total=10):
    """修掉 GFW 不再回 vesselId 那段期間寫進歷史的「暗船數 = 總偵測數」。

    2026-11 上旬起 report 端點不再回逐船 vesselId，fetch_gfw_data 舊判斷因此把
    每一筆偵測都當暗船（dark_ratio 100%），30 天視窗內的日期全被覆寫成 dark == total。
    fetch_gfw_data 改用 matched 篩選後，視窗內日期會拿到正確值，但：
      - 首次看到就已經是壞值的日期（first_dark == first_total）沒有可信的首次觀測值，
        留著會讓 summarize_dark_revision 把修正當成一次巨大的「回溯下修」→ 整筆刪掉，
        視窗內的由本輪重建，視窗外的變成缺口（比錯的數字誠實）；
      - 壞掉之前就看過的日期，first_dark 是當時正確的值 → 退回它、修訂次數歸零。
    真實資料暗船比例約 20~40%，total ≥ min_total 還剛好 100% 的日期不會是真的。
    就地更新，回傳 (刪除數, 退回數)。冪等。
    """
    removed = restored = 0
    for d in list(history):
        e = history[d]
        if not isinstance(e, dict) or not e.get('total_is_measured'):
            continue
        dark, total = e.get('dark_vessels'), e.get('total_detections')
        if not isinstance(total, int) or total < min_total or dark != total:
            continue
        fd, ft = e.get('first_dark'), e.get('first_total')
        if isinstance(fd, int) and isinstance(ft, int) and fd < ft:
            e['dark_vessels'], e['total_detections'] = fd, ft
            e['revisions'] = 0
            restored += 1
        else:
            del history[d]
            removed += 1
    return removed, restored


def merge_dark_history(history, dark_by_date, total_by_date, observed_on):
    """把本輪的逐日暗船／總偵測數併進持久歷史，並保留「首次觀測到的值」。

    GFW 的 AIS 配對是**回溯補**的：同一個偵測日在 30 天滾動視窗裡會被重查約
    30 次，暗船數會隨著配對補完而下修。原本的寫法用最新值直接覆蓋，修訂被
    靜默蓋掉——頁面上的暗船比例等於「最近一次查詢說了算」，而近期月份的比例
    正好因為配對還沒跑完而被高估（實測 2024-01~2025-08 穩定在 18~20%，
    2026-05 後跳到 39~40%）。這裡多存 first_* 與觀測日期，
    summarize_dark_revision() 就能直接量出回溯修訂的幅度，不必等幾個月。

    就地更新並回傳 history。observed_on 是本輪的觀測日（UTC YYYY-MM-DD）。
    """
    for d in sorted(set(dark_by_date) | set(total_by_date)):
        try:
            dark = int(dark_by_date.get(d, 0))
        except (TypeError, ValueError):
            continue
        has_total = d in total_by_date
        try:
            total = int(total_by_date[d]) if has_total else dark
        except (TypeError, ValueError):
            has_total, total = False, dark

        entry = history.get(d)
        if entry is None:
            # 本輪才第一次看到這個偵測日 → 現在的值就是首次觀測值
            entry = {'first_dark': dark, 'first_seen': observed_on, 'revisions': 0}
            if has_total:
                entry['first_total'] = total
            history[d] = entry
        elif 'first_dark' not in entry:
            # 舊格式（只有 dark_vessels/total_detections）→ 既有值視為首次觀測值。
            # 舊格式的 total_detections 是「沿用暗船數」的假分母，不能拿來算比例，
            # 所以不回填 first_total。
            entry['first_dark'] = int(entry.get('dark_vessels', dark))
            entry.setdefault('revisions', 0)

        if 'dark_vessels' in entry and (
                entry.get('dark_vessels') != dark
                or (has_total and entry.get('total_detections') != total)):
            entry['revisions'] = int(entry.get('revisions', 0)) + 1

        entry['dark_vessels'] = dark
        if has_total:
            entry['total_detections'] = total
            entry['total_is_measured'] = True
        else:
            entry.setdefault('total_detections', dark)
        entry['last_seen'] = observed_on
    return history


def summarize_dark_revision(history):
    """量出 GFW 回溯配對對已發布數字的修訂幅度（首次觀測值 vs 目前值）。

    dark_delta_pct 為負 = 暗船數被回溯下修，也就是先前公布的暗船比例偏高。
    ratio_* 只計算分母是實測總偵測數的日期（舊格式的假分母不列入）。

    這個量測只會**低估**修訂幅度：偵測日在被本站第一次看到之前可能已經被 GFW
    改寫過（部署當下 30 天視窗裡的舊日期尤其如此），那段修訂沒有記錄可比。
    """
    tracked = revised = revised_down = 0
    first_dark = latest_dark = 0
    ratio_dates = 0
    f_num = f_den = l_num = l_den = 0

    for entry in history.values():
        if not isinstance(entry, dict) or 'first_dark' not in entry:
            continue
        tracked += 1
        fd = int(entry['first_dark'])
        ld = int(entry.get('dark_vessels', fd))
        first_dark += fd
        latest_dark += ld
        if ld != fd:
            revised += 1
            if ld < fd:
                revised_down += 1

        ft = entry.get('first_total')
        lt = entry.get('total_detections')
        if ft and lt and entry.get('total_is_measured'):
            ratio_dates += 1
            f_num, f_den = f_num + fd, f_den + int(ft)
            l_num, l_den = l_num + ld, l_den + int(lt)

    out = {
        'dates_tracked': tracked,
        'dates_revised': revised,
        'dates_revised_down': revised_down,
        'first_dark_total': first_dark,
        'latest_dark_total': latest_dark,
        'dark_delta_pct': round((latest_dark - first_dark) / first_dark * 100, 1)
                          if first_dark else 0.0,
        'ratio_dates': ratio_dates,
    }
    if f_den and l_den:
        first_ratio = f_num / f_den * 100
        latest_ratio = l_num / l_den * 100
        out['first_ratio_pct'] = round(first_ratio, 1)
        out['latest_ratio_pct'] = round(latest_ratio, 1)
        out['ratio_delta_pts'] = round(latest_ratio - first_ratio, 1)
    return out


def refresh_vessel_monitoring_daily(vessel_data, dark_vessels_data):
    """
    用最新的 dark_vessels.json (overall.dark_by_date) 更新並累積一份持久的
    暗船每日歷史，再覆寫 vessel_monitoring.daily / summary，讓前端趨勢圖
    不再凍結在 vessel_data.json 最後一次手動產生的日期。

    - 逐日暗船數來自 dark_by_date、逐日總偵測數來自 total_by_date（分母）。
      舊資料沒有 total_by_date，那些日期沿用歷史慣例讓 total_detections 與
      dark_vessels 相同（不捏造數字），且不輸出 dark_ratio —— 那是假分母。
    - 首次執行會以既有 vessel_data.json 的 daily 作為種子，保留舊日期的資料。
    - 同時量測 GFW 的回溯修訂（見 merge_dark_history / summarize_dark_revision），
      結果掛回 dark_vessels_data['revision'] 供前端標注暫定值。
    """
    # 1. 載入既有持久歷史 {date: {dark_vessels, total_detections}}
    history = {}
    if DARK_HISTORY_PATH.exists():
        try:
            with open(DARK_HISTORY_PATH, 'r', encoding='utf-8') as f:
                history = json.load(f)
        except (json.JSONDecodeError, IOError) as e:
            print(f"⚠️ 讀取 {DARK_HISTORY_PATH.name} 失敗，將重建: {e}")
            history = {}

    # 2. 種子：用 vessel_data.json 既有 daily 補上歷史尚未涵蓋的日期
    for entry in (vessel_data.get('daily') or []):
        d = entry.get('date')
        if d and d not in history:
            dark = entry.get('dark_vessels', 0)
            history[d] = {
                'dark_vessels': dark,
                'total_detections': entry.get('total_detections', dark),
            }

    removed, restored = repair_all_dark_entries(history)
    if removed or restored:
        print(f"🩹 暗船歷史：移除 {removed} 筆、退回首次觀測值 {restored} 筆"
              "「暗船數 = 總偵測數」的壞值（GFW vesselId 消失期間）")

    # 3. 併入本輪：最新值為權威值，但保留首次觀測值以偵測 GFW 的回溯修訂
    if dark_vessels_data:
        overall = dark_vessels_data.get('overall') or {}
        merge_dark_history(
            history,
            overall.get('dark_by_date') or {},
            overall.get('total_by_date') or {},
            datetime.now(timezone.utc).strftime('%Y-%m-%d'),
        )

    if not history:
        return vessel_data  # 無任何暗船資料可用，維持原樣

    # 4. 修剪保留天數並排序
    for d in sorted(history.keys())[:-DARK_HISTORY_MAX_DAYS] if len(history) > DARK_HISTORY_MAX_DAYS else []:
        del history[d]

    # 5. 持久化
    try:
        atomic_write_json(DARK_HISTORY_PATH, history)
    except IOError as e:
        print(f"⚠️ 寫入 {DARK_HISTORY_PATH.name} 失敗: {e}")

    # 6. 組裝 daily 並覆寫 vessel_monitoring
    daily = []
    for d in sorted(history.keys()):
        e = history[d]
        row = {'date': d, 'dark_vessels': e['dark_vessels'],
               'total_detections': e['total_detections']}
        # 只有分母是實測總偵測數時才給比例；舊格式的 total==dark 是假分母
        if e.get('total_is_measured') and e['total_detections']:
            row['dark_ratio'] = round(
                e['dark_vessels'] / e['total_detections'] * 100, 1)
        daily.append(row)
    vessel_data['daily'] = daily

    # 回溯修訂量測 → 掛回 dark_vessels 區塊供前端標注「暫定值」
    revision = summarize_dark_revision(history)
    if dark_vessels_data is not None:
        dark_vessels_data['revision'] = revision
    if revision['dates_revised']:
        print(f"🔁 GFW 回溯修訂: {revision['dates_revised']}/{revision['dates_tracked']} 天有變動"
              f"（下修 {revision['dates_revised_down']} 天，暗船數合計 "
              f"{revision['dark_delta_pct']:+}%）")

    dark_counts = [e['dark_vessels'] for e in daily]
    # 有實測總數的日期才拿來算平均總偵測數；一天都沒有時沿用舊慣例（＝暗船數）
    total_counts = [e['total_detections'] for e in daily
                    if history[e['date']].get('total_is_measured')] or dark_counts
    recent_7d = dark_counts[-7:]
    summary = vessel_data.get('summary') or {}
    summary.update({
        'total_days': len(daily),
        'avg_daily_dark_vessels': round(sum(dark_counts) / len(dark_counts), 1) if dark_counts else 0,
        'avg_daily_detections': round(sum(total_counts) / len(total_counts), 1) if total_counts else 0,
        'measured_total_days': sum(1 for e in daily
                                   if history[e['date']].get('total_is_measured')),
        'recent_7d_avg': round(sum(recent_7d) / len(recent_7d), 1) if recent_7d else 0,
    })
    vessel_data['summary'] = summary

    if daily:
        vessel_data['data_range'] = {'start': daily[0]['date'], 'end': daily[-1]['date']}
    vessel_data['updated_at'] = datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')

    print(f"📈 已更新 vessel_monitoring.daily: {len(daily)} 天 "
          f"({daily[0]['date']} ~ {daily[-1]['date']})")
    return vessel_data

GOV_RECENT_WINDOW_HOURS = 48
GOV_CATEGORY_ORDER = ('coastguard', 'msa', 'rescue', 'research')


def build_gov_recent(track_path, window_hours=GOV_RECENT_WINDOW_HOURS,
                     now=None):
    """近 window_hours 小時內出現過的中國公務／科研船名冊。

    首頁的公務船磚原本只讀**當前快照**，船一停播就整個消失 —— 實測
    2026-08-21 23:14 之後向陽紅03 與兩艘護航海警同時停止廣播，隔天早上
    首頁看不到任何跡象。改以 tier-1 航跡歷史回溯 48 小時，停播的船仍列出
    並附「最後訊號距今幾小時」。
    """
    if not track_path.exists():
        return None
    try:
        with open(track_path, 'r', encoding='utf-8') as f:
            track_data = json.load(f)
    except (json.JSONDecodeError, IOError) as e:
        print(f"⚠️ 讀取 {track_path.name} 失敗: {e}")
        return None

    if now is None:
        now = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=window_hours)

    latest = {}
    for entry in track_data or []:
        ts = _normalize_iso(entry.get('timestamp'))
        if not ts:
            continue
        try:
            dt = datetime.fromisoformat(ts.replace('Z', '+00:00'))
        except ValueError:
            continue
        if dt < cutoff:
            continue
        for v in entry.get('vessels', []):
            cat = v.get('gov') or v.get('type_name')
            if cat not in GOV_CATEGORY_ORDER or not v.get('mmsi'):
                continue
            mmsi = str(v['mmsi'])
            prev = latest.get(mmsi)
            if prev and prev['_dt'] >= dt:
                continue
            latest[mmsi] = {
                '_dt': dt,
                'mmsi': mmsi,
                'name': v.get('name') or '',
                'gov_type': cat,
                'lat': v.get('lat'),
                'lon': v.get('lon'),
                'speed': v.get('speed', 0),
                'last_seen': dt.isoformat().replace('+00:00', 'Z'),
            }

    vessels = []
    for rec in latest.values():
        age = (now - rec.pop('_dt')).total_seconds() / 3600
        rec['age_hours'] = round(max(age, 0), 1)
        vessels.append(rec)
    order = {c: i for i, c in enumerate(GOV_CATEGORY_ORDER)}
    vessels.sort(key=lambda v: (order.get(v['gov_type'], 9), v['age_hours']))

    counts = {}
    for v in vessels:
        counts[v['gov_type']] = counts.get(v['gov_type'], 0) + 1
    return {
        'window_hours': window_hours,
        'as_of': now.isoformat().replace('+00:00', 'Z'),
        'counts': counts,
        'total': len(vessels),
        'vessels': vessels,
    }


def main():
    print("📊 生成 Dashboard 資料...")

    # 讀取 GFW vessel 資料
    vessel_path = DATA_DIR / 'vessel_data.json'
    if vessel_path.exists():
        with open(vessel_path, 'r', encoding='utf-8') as f:
            vessel_data = json.load(f)
    else:
        print("⚠️ 找不到 vessel_data.json，跳過")
        vessel_data = {'daily': [], 'summary': {}}

    # 讀取 CSIS 可疑船隻分析結果
    suspicious_path = DATA_DIR / 'suspicious_vessels.json'
    if suspicious_path.exists():
        with open(suspicious_path, 'r', encoding='utf-8') as f:
            suspicious_data = json.load(f)
        print(f"🔍 已載入可疑船隻分析: {suspicious_data.get('summary', {}).get('suspicious_count', 0)} 艘可疑")
    else:
        print("⚠️ 找不到 suspicious_vessels.json，跳過")
        suspicious_data = None

    # 讀取暗船偵測資料
    dark_vessels_path = DATA_DIR / 'dark_vessels.json'
    dark_vessels_data = None
    if dark_vessels_path.exists():
        with open(dark_vessels_path, 'r', encoding='utf-8') as f:
            dark_vessels_data = json.load(f)
        overall = dark_vessels_data.get('overall', {})
        print(f"🔦 已載入暗船資料: {overall.get('dark_vessels', 0)} 艘暗船 / "
              f"{overall.get('total_detections', 0)} 總偵測 "
              f"({overall.get('dark_ratio', 0)}%)")
    else:
        print("⚠️ 找不到 dark_vessels.json，跳過")

    # 讀取 Cloudflare Radar 流量異常（只嵌 summary + 異常事件，不嵌完整時間序列）。
    # 這個檔每 2 小時被 cloudflare-radar.yml 重寫一次，為了不讓 repo 膨脹，**只有
    # docs/ 那一份會被提交**；data/ 的版本只在同一輪 job 內存在，所以兩處都要找。
    cf_radar_path = DATA_DIR / 'cf_radar.json'
    if not cf_radar_path.exists():
        cf_radar_path = DOCS_DIR / 'cf_radar.json'
    cf_radar_data = None
    if cf_radar_path.exists():
        try:
            with open(cf_radar_path, 'r', encoding='utf-8') as f:
                cf_full = json.load(f)
            cf_radar_data = {
                'generated_at': cf_full.get('generated_at'),
                'window_days': cf_full.get('window_days'),
                'summary': cf_full.get('summary', {}),
                # 每條序列只留 metadata 與異常事件；672 點 × 6 序列不進 data.json
                'series': [{k: v for k, v in s.items()
                            if k not in ('timestamps', 'values', 'baseline')}
                           for s in cf_full.get('series', [])],
                'outage_annotations': cf_full.get('outage_annotations', [])[:20],
            }
            cs = cf_radar_data['summary']
            print(f"🌐 已載入流量異常偵測: {cs.get('anomaly_count', 0)} 件異常 "
                  f"({cs.get('by_severity', {})})，"
                  f"其中 {cs.get('anomalies_with_commercial_or_gov_candidates', 0)} 件有商船／公務船候選")
        except (json.JSONDecodeError, IOError) as e:
            print(f"⚠️ 讀取 cf_radar.json 失敗: {e}")
    else:
        print("⚠️ 找不到 cf_radar.json，跳過")

    # 讀取 SAR×AIS 本地重比對結果（只嵌 summary，全檔另複製到 docs/）
    sar_ais_path = DATA_DIR / 'sar_ais_matches.json'
    sar_ais_summary = None
    if sar_ais_path.exists():
        try:
            with open(sar_ais_path, 'r', encoding='utf-8') as f:
                sar_ais_full = json.load(f)
            sar_ais_summary = {
                'updated_at': sar_ais_full.get('updated_at'),
                'summary': sar_ais_full.get('summary', {}),
            }
            s = sar_ais_summary['summary']
            print(f"🎯 已載入 SAR×AIS 重比對: 暗偵測 {s.get('dark_total', 0)} → "
                  f"殘餘 {s.get('residual_dark', 0)} "
                  f"(剔除 {s.get('false_dark_removed_pct', 0)}%)")
        except (json.JSONDecodeError, IOError) as e:
            print(f"⚠️ 讀取 sar_ais_matches.json 失敗: {e}")
    else:
        print("⚠️ 找不到 sar_ais_matches.json，跳過")

    # 用最新暗船資料刷新並累積 vessel_monitoring 每日趨勢（避免凍結在舊日期）
    vessel_data = refresh_vessel_monitoring_daily(vessel_data, dark_vessels_data)

    # 讀取 AIS 快照資料（由 fetch_ais_data.py 產生）
    ais_path = DATA_DIR / 'ais_snapshot.json'
    ais_snapshot = None
    if ais_path.exists():
        try:
            with open(ais_path, 'r', encoding='utf-8') as f:
                ais_raw = json.load(f)
            ais_snapshot = {
                'updated_at': ais_raw.get('updated_at', ''),
                'ais_data': ais_raw.get('statistics', {}),
                'vessels': ais_raw.get('vessels', [])
            }
            if not ais_snapshot['vessels']:
                print("⚠️ AIS 快照為空 (0 艘船)，跳過以保留前次有效資料")
                ais_snapshot = None
            else:
                print(f"📡 已載入 AIS 快照: {len(ais_snapshot['vessels'])} 艘船")
        except (json.JSONDecodeError, IOError) as e:
            print(f"⚠️ 讀取 ais_snapshot.json 失敗: {e}")
    else:
        print("⚠️ 找不到 ais_snapshot.json，跳過")

    # 讀取軍演預測分析結果
    prediction_path = DATA_DIR / 'exercise_prediction.json'
    prediction_data = None
    if prediction_path.exists():
        try:
            with open(prediction_path, 'r', encoding='utf-8') as f:
                prediction_data = json.load(f)
            status = prediction_data.get('status', 'unknown')
            print(f"📈 已載入軍演預測分析: status={status}")
        except (json.JSONDecodeError, IOError) as e:
            print(f"⚠️ 讀取 exercise_prediction.json 失敗: {e}")
    else:
        print("⚠️ 找不到 exercise_prediction.json，跳過")

    # 讀取 SCFI vs 船舶流量相關性分析
    scfi_corr_path = DATA_DIR / 'scfi_vessel_correlation.json'
    scfi_correlation_data = None
    if scfi_corr_path.exists():
        try:
            with open(scfi_corr_path, 'r', encoding='utf-8') as f:
                scfi_correlation_data = json.load(f)
            status = scfi_correlation_data.get('status', 'unknown')
            n = scfi_correlation_data.get('sample_size', 0)
            print(f"📊 已載入 SCFI 相關性分析: status={status}, n={n} 週")
        except (json.JSONDecodeError, IOError) as e:
            print(f"⚠️ 讀取 scfi_vessel_correlation.json 失敗: {e}")
    else:
        print("⚠️ 找不到 scfi_vessel_correlation.json，跳過")

    # 讀取身分變更事件（由 fetch_ais_data.py 產生）
    identity_path = DATA_DIR / 'identity_events.json'
    identity_events_data = None
    if identity_path.exists():
        try:
            with open(identity_path, 'r', encoding='utf-8') as f:
                all_events = json.load(f)

            now = datetime.now(timezone.utc)
            cutoff_24h = now - timedelta(hours=24)
            cutoff_7d = now - timedelta(days=7)

            events_24h = []
            events_7d = []
            for ev in all_events:
                try:
                    ts = datetime.fromisoformat(ev['timestamp'].replace('Z', '+00:00'))
                except (ValueError, KeyError):
                    continue
                if ts >= cutoff_7d:
                    events_7d.append(ev)
                    if ts >= cutoff_24h:
                        events_24h.append(ev)

            mmsi_24h = set(ev['mmsi'] for ev in events_24h)
            mmsi_7d = set(ev['mmsi'] for ev in events_7d)

            identity_events_data = {
                'events_24h': events_24h[:50],
                'events_7d': events_7d[:100],
                'summary': {
                    'count_24h': len(events_24h),
                    'count_7d': len(events_7d),
                    'vessels_24h': len(mmsi_24h),
                    'vessels_7d': len(mmsi_7d),
                },
            }
            print(f"🔄 已載入身分變更事件: 24h={len(events_24h)}, 7d={len(events_7d)}")
        except (json.JSONDecodeError, IOError) as e:
            print(f"⚠️ 讀取 identity_events.json 失敗: {e}")
    else:
        print("⚠️ 找不到 identity_events.json，跳過")

    # 近 48h 公務／科研船名冊（首頁不再只看當前快照）
    gov_recent = build_gov_recent(DOCS_DIR / 'ais_track_history.json')
    if gov_recent:
        print(f"🛡️ 近 {gov_recent['window_hours']}h 公務／科研船: "
              f"{gov_recent['total']} 艘 {gov_recent['counts']}")
    else:
        print("⚠️ 無法建立近 48h 公務船名冊（缺 ais_track_history.json）")

    # 公務船編隊事件（detect_gov_formation.py）
    formations_path = DATA_DIR / 'gov_formations.json'
    gov_formations = None
    if formations_path.exists():
        try:
            with open(formations_path, 'r', encoding='utf-8') as f:
                fdata = json.load(f)
            # data.json 只帶進行中的編隊 + 摘要；完整歷史另存 docs/ 供細節頁取用
            gov_formations = {
                'updated_at': fdata.get('updated_at', ''),
                'criteria': fdata.get('criteria', {}),
                'summary': fdata.get('summary', {}),
                'active_formations': fdata.get('active_formations', [])[:10],
                # 伴航船：去掉逐點航跡（完整檔另複製到 docs/）
                'active_companions': [
                    {k: v for k, v in c.items() if k != 'track'}
                    for c in fdata.get('active_companions', [])[:10]
                ],
            }
            print(f"🛡️ 公務船編隊: 進行中 "
                  f"{fdata.get('summary', {}).get('active_formations', 0)} 件"
                  f"（護航科考 "
                  f"{fdata.get('summary', {}).get('escorted_research', 0)} 件）")
        except (json.JSONDecodeError, IOError) as e:
            print(f"⚠️ 讀取 gov_formations.json 失敗: {e}")
    else:
        print("⚠️ 找不到 gov_formations.json，跳過")

    output_path = DOCS_DIR / 'data.json'

    # 合併所有資料
    dashboard = {
        # tz-aware isoformat() already ends in +00:00 — appending 'Z' produced
        # '…+00:00Z', which Date() rejects (front-end showed "Invalid Date")
        'updated_at': datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'),
        'vessel_monitoring': vessel_data,
        'suspicious_analysis': suspicious_data,
        'dark_vessels': dark_vessels_data,
        'sar_ais_matching': sar_ais_summary,
        'network_anomalies': cf_radar_data,
        'exercise_prediction': prediction_data,
        'scfi_correlation': scfi_correlation_data,
        'ais_snapshot': ais_snapshot or {'updated_at': '', 'ais_data': {}, 'vessels': []},
        'gov_vessels_recent': gov_recent,
        'gov_formations': gov_formations,
        'identity_events': identity_events_data,
        'data_sources': build_data_sources(),
        'status': 'operational',
        'version': '3.3.0'
    }

    # 儲存至 docs 目錄（供 GitHub Pages 使用）
    atomic_write_json(output_path, dashboard)

    print(f"✅ Dashboard 資料已儲存: {output_path}")

    # 資料版本 manifest：前端先抓這個小檔取得版本，再以 data.json?v=<version>
    # 取主資料 —— 同一版資料可被瀏覽器/CDN 快取，新資料才會 bust cache。
    data_version = re.sub(r'[^0-9TZ]', '', dashboard['updated_at'])
    manifest = {
        'data_version': data_version,
        'updated_at': dashboard['updated_at'],
        'files': {'data': f'data.json?v={data_version}'},
    }
    atomic_write_json(DOCS_DIR / 'data-manifest.json', manifest)
    print(f"🔖 資料版本 manifest 已儲存: data-manifest.json (v={data_version})")

    # 複製公務船編隊全檔至 docs（含歷史事件與中心軌跡）
    if formations_path.exists():
        shutil.copy2(formations_path, DOCS_DIR / 'gov_formations.json')
        print(f"🛡️ 已複製公務船編隊結果至 docs/gov_formations.json")

    # 複製暗船動畫資料至 docs（獨立檔案，避免主 data.json 過大）
    weekly_dark_path = DATA_DIR / 'weekly_dark_vessels.json'
    if weekly_dark_path.exists():
        shutil.copy2(weekly_dark_path, DOCS_DIR / 'weekly_dark_vessels.json')
        print(f"🎬 已複製暗船動畫資料至 docs/weekly_dark_vessels.json")

    # 複製 SAR×AIS 重比對全檔至 docs（密度網格 + 法域時間序列等輸出層）
    if sar_ais_path.exists():
        shutil.copy2(sar_ais_path, DOCS_DIR / 'sar_ais_matches.json')
        print(f"🎯 已複製 SAR×AIS 重比對結果至 docs/sar_ais_matches.json")

    # Sentinel-2 光學 × AIS 重比對（dark-vessels.html 的光學殘餘暗船圖層）
    optical_path = DATA_DIR / 'optical_ais_matches.json'
    if optical_path.exists():
        shutil.copy2(optical_path, DOCS_DIR / 'optical_ais_matches.json')
        print(f"📷 已複製光學×AIS 重比對結果至 docs/optical_ais_matches.json")

    # 複製流量異常全檔至 docs（network-traffic.html 要畫時間序列，
    # 而 data.json 裡的 network_anomalies 已把原始陣列剝掉）
    if cf_radar_path.exists() and cf_radar_path != DOCS_DIR / 'cf_radar.json':
        shutil.copy2(cf_radar_path, DOCS_DIR / 'cf_radar.json')
        print(f"🌐 已複製流量異常偵測結果至 docs/cf_radar.json")

    # 複製 SAR 取證清單至 docs（報告頁「取證清單」面板）
    worklist_path = DATA_DIR / 'sar_chip_worklist.json'
    if worklist_path.exists():
        shutil.copy2(worklist_path, DOCS_DIR / 'sar_chip_worklist.json')
        print(f"🧰 已複製 SAR 取證清單至 docs/sar_chip_worklist.json")

    # 複製身分變更事件至 docs（供身分追蹤頁面使用）
    if identity_path.exists():
        shutil.copy2(identity_path, DOCS_DIR / 'identity_events.json')
        print(f"🔄 已複製身分變更事件至 docs/identity_events.json")

    # 複製 AIS 歷史快照至 docs（供前端趨勢圖使用）
    ais_history_path = DATA_DIR / 'ais_history.json'
    if ais_history_path.exists():
        shutil.copy2(ais_history_path, DOCS_DIR / 'ais_history.json')
        print(f"📅 已複製 AIS 歷史快照至 docs/ais_history.json")

    # AIS 軌跡歷史 (tier-1/tier-2) 由 fetch_ais_data.py 直接寫入 docs/，此處不再複製

    # 複製 UN 制裁清單至 docs（供前端制裁警告使用）
    sanctions_path = DATA_DIR / 'un_sanctions_vessels.json'
    if sanctions_path.exists():
        shutil.copy2(sanctions_path, DOCS_DIR / 'un_sanctions_vessels.json')
        print(f"🚫 已複製 UN 制裁清單至 docs/un_sanctions_vessels.json")

    # 複製旁靠偵測資料至 docs（供旁靠偵測頁面使用）
    transfers_path = DATA_DIR / 'ship_transfers.json'
    if transfers_path.exists():
        shutil.copy2(transfers_path, DOCS_DIR / 'ship_transfers.json')
        print(f"🚢 已複製旁靠偵測資料至 docs/ship_transfers.json")

    # 複製 SCFI 歷史資料至 docs（供前端雙軸圖表使用）
    scfi_history_path = DATA_DIR / 'scfi_history.json'
    if scfi_history_path.exists():
        shutil.copy2(scfi_history_path, DOCS_DIR / 'scfi_history.json')
        print(f"📊 已複製 SCFI 歷史資料至 docs/scfi_history.json")


def update_structured_data_dates():
    """Refresh dateModified (data pages) + sitemap <lastmod> (data pages only).

    Evergreen content — blog-*, intro, research, glossary, and /en/ mirrors —
    keeps its existing lastmod so search engines aren't told it changed daily.
    """
    today = datetime.now(timezone.utc).strftime('%Y-%m-%d')

    html_files = [
        'dark-vessels.html', 'sar-ais-match.html', 'statistics.html',
        'identity-history.html', 'ship-transfers.html',
    ]
    date_re = re.compile(r'"dateModified"\s*:\s*"[0-9]{4}-[0-9]{2}-[0-9]{2}"')
    for fname in html_files:
        fpath = DOCS_DIR / fname
        if not fpath.exists():
            continue
        text = fpath.read_text(encoding='utf-8')
        new_text = date_re.sub(f'"dateModified": "{today}"', text)
        if new_text != text:
            fpath.write_text(new_text, encoding='utf-8')

    sitemap = DOCS_DIR / 'sitemap.xml'
    if sitemap.exists():
        text = sitemap.read_text(encoding='utf-8')
        new_text = bump_sitemap_lastmod(text, today)
        new_text = sync_report_sitemap_entries(new_text)
        if new_text != text:
            sitemap.write_text(new_text, encoding='utf-8')
            print(f"📅 已更新 sitemap.xml lastmod（資料型頁面）→ {today}")


# 只有「資料型/每日更新」頁面的 <loc> 才隨資料更新 lastmod。
# 文章型/常青頁面（blog-*, intro, research, glossary, /en/*）保持原值。
SITEMAP_DATA_PAGE_SUFFIXES = (
    'taiwan-grayzone-monitor/',   # 首頁儀表板（根 URL）
    'dark-vessels.html',
    'sar-ais-match.html',
    'statistics.html',
    'identity-history.html',
    'ship-transfers.html',
    'ais-animation.html',
    'weekly-report.html',         # 高風險船週報（每週更新）
    'monitor/vessel.html',        # 船舶卷宗（每小時）。帶目錄前綴：裸 'vessel.html' 會配到 blog-what-is-dark-vessel.html
    'reports/',                   # 每日報告索引
)


SITE_BASE_URL = 'https://s0914712.github.io/taiwan-grayzone-monitor/'


def sync_report_sitemap_entries(text, reports_dir=None):
    """把 docs/reports/YYYY-MM-DD.html 逐日報告補進 sitemap（GEO：讓搜尋/AI 引擎
    收錄有日期的每日情報頁）。已列出的不重複加；報告發布後內容固定，
    lastmod 用報告日期本身、changefreq=never。"""
    reports_dir = Path(reports_dir) if reports_dir else DOCS_DIR / 'reports'
    if not reports_dir.is_dir() or '</urlset>' not in text:
        return text
    date_name_re = re.compile(r'^\d{4}-\d{2}-\d{2}\.html$')
    entries = []
    for name in sorted(p.name for p in reports_dir.glob('*.html')
                       if date_name_re.match(p.name)):
        loc = f'{SITE_BASE_URL}reports/{name}'
        if f'<loc>{loc}</loc>' in text:
            continue
        entries.append(
            '  <url>\n'
            f'    <loc>{loc}</loc>\n'
            f'    <lastmod>{name[:-5]}</lastmod>\n'
            '    <changefreq>never</changefreq>\n'
            '    <priority>0.4</priority>\n'
            '  </url>\n'
        )
    if entries:
        text = text.replace('</urlset>', ''.join(entries) + '</urlset>')
        print(f"🗺️ sitemap.xml 新增 {len(entries)} 篇每日報告")
    return text


def bump_sitemap_lastmod(text, today):
    """把 sitemap 中『資料型頁面』的 <lastmod> 更新為 today；其餘保持不變。"""
    lastmod_re = re.compile(r'(<lastmod>)[0-9]{4}-[0-9]{2}-[0-9]{2}(</lastmod>)')

    def _bump(block_match):
        block = block_match.group(0)
        loc = re.search(r'<loc>\s*([^<]+?)\s*</loc>', block)
        if loc and loc.group(1).endswith(SITEMAP_DATA_PAGE_SUFFIXES):
            return lastmod_re.sub(rf'\g<1>{today}\2', block)
        return block

    return re.sub(r'<url>.*?</url>', _bump, text, flags=re.S)


if __name__ == "__main__":
    main()
    update_structured_data_dates()
