# CLAUDE.md — Taiwan Gray Zone Monitor

## Overview
Real-time OSINT monitoring of Taiwan's gray zone maritime activity. Integrates AIS vessel data, GFW SAR satellite imagery, and CSIS threat methodology. Static site on GitHub Pages with Python data pipelines automated via GitHub Actions.

**Sub-directory docs** (auto-loaded when working in those dirs):
- `src/CLAUDE.md` — Python pipeline details, data structures, file-by-file reference
- `docs/CLAUDE.md` — Frontend architecture, JS modules, CSS design system, z-index, i18n

## Directory Structure
- `docs/` — Frontend (GitHub Pages root). HTML, CSS, JS, and JSON data files
- `src/` — Python data pipeline scripts (fetch, analyze, generate)
- `data/` — Working/intermediate data (not in the Pages artifact). `data/vessel_routes/{mmsi}.json` is gitignored on main; the canonical store is the **Supabase `vessel_routes` table** (one row per MMSI, `track` as jsonb — `src/supabase_store.py`), which the frontend point-queries by MMSI. 30k route files in main history bloated the repo to 200MB+ and made Pages deployments time out; the older workaround — a single-commit **`vessel-data` branch** force-pushed each run — is still the automatic fallback when `SUPABASE_SERVICE_KEY` is unset
- **`ais-archive` branch** — permanent AIS snapshot archive for offline track-prediction training (the main tier-1/tier-2 files are append-and-trim, 14/28 days, so they drop old snapshots). `update-ais.yml` writes each run's delta as a **new gzipped file** under `archive/<YYYY-MM>/<DD>/ais_{track,commercial}_<YYYYMMDDTHHMMSSZ>.jsonl.gz`. It used to append into one monthly file; `ais_commercial_2026-08.jsonl` reached 99.95 MiB and the next append blew GitHub's 100 MiB blob limit — GH001, push rejected, and every later run of the month would have hit the same wall. One file per run never approaches the limit, and the step clones with `--filter=blob:none --sparse --no-cone` (current day's directory only) so it no longer downloads ~180MB of existing archive each run. The pre-existing `archive/ais_*_2026-0{7,8}.jsonl` monthly files are left frozen in place. Reassemble locally with `cat archive/2026-08/*/ais_track_*.jsonl.gz | gunzip > ais_track_2026-08.jsonl` (filenames sort chronologically). `src/build_trajectory_dataset.py` reads both layouts directly (see **Trajectory Prediction** below). Not in the Pages artifact
- `.github/workflows/` — 7 CI workflows (**`pipeline-heartbeat.yml`** every 20 min dispatches the AIS update — hourly daytime / 2h overnight — and the network scan when overdue, because GitHub silently dropped ~2/3 of their own schedule events; see **Trajectory Prediction →「快照間隔的根因與修正」**, full pipeline every 12h incl. once-daily 00:00 UTC gov-vessel track map, **網路異常掃描 every 2h via heartbeat（Cloudflare Radar 國家級 + ADM1 分區級 + IODA 全台 22 縣市可達性）**, `radar-region-probe.yml` 手動觸發的 Radar 縣市粒度能力實測, darkship SAR forensics daily 22:00 UTC, Threads weekly, LINE push **一天只推一次**（00:00 UTC=08:00 TW）：平日推日報，**週一改推高風險船週報、1 號改推月報**（取代當天日報）；週/月報檔由 update-data.yml 同一條 00:00 cron 產出，LINEBot 會輪詢 main 最多 3 小時等檔，等不到就 `--fallback-daily` 改推日報). All data workflows share the `data-pipeline` concurrency group — they commit to main and would otherwise race on rebase
  - **使用者已停用（2026-12）**：`cloudflare-radar.yml`（網路異常掃描，最後一次 11-29；心跳會跳過停用的 workflow，`docs/cf_radar*.json`／`ioda.json` 因此停在 11 月，網路頁顯示「資料已停止更新」）與 Track CoastGuard（MyShipTracking 私有追蹤）。是刻意取消，不是故障
- `docs/tw_counties.geojson` — 22 縣市界（geoBoundaries gbOpen TWN ADM1，CC BY 4.0），由 `src/build_tw_counties.py` 精簡後**提交**的靜態資產（81KB）。縣市界幾年才變一次，不進 CI 定期執行。**不要改用 Natural Earth 的 admin-1**：它只有 21 個縣市、缺連江（馬祖），而馬祖正是本專案最關鍵的一塊
- `chips/` + `reports/` — darkship SAR forensics outputs (chip PNGs, `chips/results.json` cumulative log, daily Markdown reports), committed by `darkship-cron.yml`; **not** in the Pages artifact but public in the repo — a deliberate trade-off chosen when the cron was set up. The public daily report page (`docs/reports/<date>.html`, `generate_report.py`) surfaces this work: SAR×AIS 比對成效 funnel + the latest run's chip images (520px thumbnails in `docs/reports/chips/`, 14-day mtime rotation, `<img onerror>` falls back to the raw.githubusercontent original) with verdict badges
- `docs/sts_chips/` — **旁靠事件 × 衛星過境**取證：本機管線 darkship job 的 `localpipe/sts_chips.py` 挑出「旁靠進行中剛好有 Sentinel-2（~02:36 UTC）或 Sentinel-1（`data/s1_pass_times.json`）經過」的事件（排除信標、港內），到該點切影像；成像時刻須落在旁靠時窗 ±1.5h 才算數。寫入切片 JPEG + 白名單 `results.json`（只含抓到影像的筆）。**發現**＝在時窗內、拍到目標、非岸際（離 Natural Earth 海岸 ≥1km、光學 land<5%）、非飽和，且（AIS 判為可疑，或目標長 ≥ 單船典型長度 1.5 倍）——只有出現新發現才改寫 `alert.json`，push 後 `sts-line-notify.yml`（paths 觸發，與日報共用 `line-push` 群組）以 `src/notify_sts.py` 推一則 LINE（文字＋最多 4 張圖，圖片 URL 釘在該次 commit）。日報之外的即時 LINE 推送還有 NS-CMIC 與公務船異常動態兩條。陣列（光學 R/G/B/NIR/SCL、雷達 VV/VH）與兩船 AIS 標籤存本機 `shipcls/data/`，供之後的船舶分類器
- `docs/cmic/alert.json` — **OFAC NS-CMIC（中國軍工企業）關聯船**的即時警示：`src/cmic_monitor.py` 只在集團關聯船進入台灣 24 浬、在海纜 5km 內低速，或名單本身異動時改寫，push 後 `cmic-line-notify.yml` 推 LINE（第二條即時推送）。船隊連結規則在 `data/cmic_fleet_rules.json`（可人工加 MMSI／IMO），詳見 `src/CLAUDE.md`
- `docs/gov_ops/alert.json` — **中國公務船異常動態**的即時警示：`src/gov_ops_alert.py`（update-ais 每輪）只在移動中的公務船編隊、公務船進入台灣東部／巴士海峽或台灣 24 浬時改寫，push 後 `gov-ops-line-notify.yml` 推 LINE（第三條即時推送）。詳見 `src/CLAUDE.md`
- `docs/dossiers/` — **船舶卷宗**資料（`vessel.html?mmsi=` 讀）：`analyze_suspicious.py` 每輪結束時呼叫 `src/build_dossiers.py`，把可疑（≥8）＋中國公務船的評分旗標、海纜徘徊事件、身分變更、制裁、旁靠、SAR／光學重比對、旁靠切片、公務船編隊併成一列；`int(MMSI) % 13` 分 13 片＋`index.json`（共 ~1.5MB，每片每輪都寫）。曾收錄的船從最後一次收錄起保留 30 天（掉下門檻仍活躍 → 用本輪評估、`listed=false`；離開 14 天活躍窗 → 凍結、`active=false`），引用卷宗的人才不會隔天 404。輸出失敗只警告，不影響評分
- `docs/optical_chips/` — Sentinel-2 光學殘餘暗船切片（900px JPEG + 白名單 `results.json`），由本機管線 darkship job 的 `localpipe/optical_batch.py --publish-dir` 寫入並 commit（`optical: … (local)`），`sar-ais-match.html` 讀取。原始 PNG 與 Markdown 報告留在本機

## Tech Stack
- **Frontend:** Vanilla HTML/CSS/JS, Leaflet 1.9.4 (maps), Chart.js 4.4.0 (charts)
- **Backend:** Python 3.11 (pandas, requests, scipy, matplotlib)
- **Hosting:** GitHub Pages (zero-build, static)
- **APIs:** Taiwan Port Bureau (AIS), Global Fishing Watch (SAR), Threads Graph API

## Data Flow
```
GitHub Actions → src/fetch_ais_data.py (AIS via SOCKS5 proxy)
              → src/fetch_gfw_data.py (SAR dark vessels)
              → src/match_sar_ais.py (re-match GFW dark detections vs local AIS)
              → src/detect_ship_transfers.py (STS rendezvous detection)
              → src/detect_gov_formation.py (公務船編隊／護航科考偵測)
              → src/analyze_suspicious.py (threat scoring)
              → src/cable_warning.py (海纜接近預警 6/12/24h + 意外入區；shadow，update-ais.yml)
              → src/aggregate_highrisk.py (高風險船累積 → 週/月報 CSV+JSON)
              → src/exercise_prediction.py (PLA sortie correlation)
              → src/extract_all_routes.py (per-vessel route JSONs → Supabase vessel_routes)
              → src/fetch_cloudflare_radar.py (網路流量異常 × 海纜旁滯留船隻)
              → src/fetch_radar_counties.py (Radar ADM1 分區網速／流量指數；台灣只有 4 分區)
              → src/fetch_ioda.py (全台 22 縣市可達性，三來源互相印證；三離島留完整序列)
              → src/generate_dashboard.py (consolidate → docs/data.json)
              → GitHub Pages deploy
```

---

## analyze_suspicious.py — Threat Scoring Engine

### Architecture
The engine loads multiple data sources, iterates all known vessels (profile ∪ track), and produces a per-vessel risk classification.

**Active-vessel window**: only vessels seen within `ANALYSIS_ACTIVE_DAYS` (14) — has track
points or profile `last_seen_timestamps[-1]` within the window — are analyzed
(`is_recently_active()`). Profiles are retained 90 days, but scoring long-gone vessels on
stale data inflated the stats (55k analyzed → dashboard "Top 10%" showed fleet÷10 ≈ 2.5-3.4k).
Summary carries `stale_skipped` + `active_window_days`; the dashboard stat tile now shows
`suspicious_count` (score ≥8) instead of the quota-based `top_10pct_count`.

**Data sources loaded:**
1. `vessel_profiles.json` — AIS-observed vessel metadata (names, types, timestamps).
   **Actions-cache backed, so it can be empty on a cold start** — `load_track_history()`
   therefore also carries `type_name`/`gov`/`name` on every track point and
   `classify_vessel()` falls back to them. Without that fallback every vessel scores as
   `unknown` and the name-based fishing exclusion silently disappears (measured: survey
   false positives 13 → 1702, starburst 13 → 145).
2. `ais_track_history.json` (tier-1) — CN fishing + suspicious vessel tracks (14 days)
3. `ais_track_commercial.json` (tier-2) — cargo/tanker/LNG + identity-changed vessel tracks
4. `cable-geo.json` — Submarine cable route GeoJSON
5. `identity_events.json` — AIS identity change events (7-day window, but capped at 5,000
   records — `fetch_ais_data.is_beacon_identity_event` drops net-beacon events before the cap;
   before 2026-12 96.6% of the cap was buoy battery-% renames and the file covered 4.75h)
6. `un_sanctions_vessels.json` — UN 1718 sanctions vessel list (IMO **and** name match)
6b. `sanctions_blacklist.json` — multi-agency shadow-fleet tanker blacklist (1400+ vessels: OFAC/UK-FCDO/UANI/EU/SECO/MFAT…), built from `sanctions_blacklist.csv` by `build_sanctions_blacklist.py`. **IMO-match only** (name matching disabled — 1400+ common names collide); merged into the sanction IMO set by `load_sanctions_list()`. On an IMO hit whose AIS-broadcast name ≠ the sanctions-registered name, an identity-concealment flag is raised (`sanction_identity_concealment`)
7. `itu_mars_cache.json` — ITU MARS ship station registry cache (30-day expiry)
8. `ship_transfers.json` — STS rendezvous detection results
9. `gov_formations.json` — 公務船編隊事件（`detect_gov_formation.py`；`vessel_index` 供計分查表）＋伴航船（`companion_index`，非公務船跟著公務船移動）

### Two-Tier Track Storage
- **Tier-1** (`ais_track_history.json`): CN fishing vessels + suspicious → used for animation + analysis
- **Tier-2** (`ais_track_commercial.json`): cargo, tanker, LNG, identity-changed vessels → analysis + route extraction only
- Both files: append-and-trim, 14-day / 168-entry max retention per tier

### Exclusion Rules (early return, skips expensive analysis)
Defined in `EXCLUSION_RULES` list. Each rule is a dict with `id`, `label`, `check(mmsi, names) -> bool`.
Current rules:
- MMSI starts with `9` (AtoN/diving buoys)
- MMSI starts with `898` (fishing net markers)
- Name contains `%` (fishing net beacons)
- Name contains `BUOY`
- Name ends with voltage pattern like `12.5V` (fishing net beacons)
- Name ends with `digits%` pattern
- **MMSI is not 9 digits** (`mmsi_malformed`) — leading-zero-stripped coast stations/AtoN
  and mis-configured net beacons (`2680005`, `66750010`, …)
- **MMSI's MID is not an ITU-assigned MID** (`mmsi_unassigned_mid`) — the valid set is the
  key set of `data/mid_flags.json` (`load_valid_mids()`, cached; **empty table → rule
  disabled**, so a broken file can never exclude the whole fleet). These garbage identities
  (`KKK` 106000000 → 36 pts, `HOSM AIS TEST SHIP` 100900000 → 33, `00000000000000`
  400000000 → 30) sat at the top of the high-risk ranking purely on "non-top-10 flag +
  identity anomaly" combos. Measured on tier-1: 2,917 of 10,981 vessels have an invalid
  MID, 2,412 were already caught by the buoy/net rules, so these two rules newly exclude
  **505**.
- **Name ends with a digit-voltage reading like `12V3`** (`name_voltage_digit_suffix`,
  `(?:^|[^A-Z0-9])\d{1,2}V\d$`) — `CT3-5650        12V3`, `61566-1          7V6`: the
  voltage written without a decimal point, which `name_voltage_suffix` misses. 21 analyzed
  vessels on 2026-12-26, 11 of them suspicious, every one a net beacon
- **Padded name whose trailing token rotates** (`name_rotating_suffix`): ≥3 names sharing
  the same stem before ≥2 spaces, differing only in a digit-bearing tail —
  `SHENG FENG        9/8/7/5`, `CT2-5253-9      (61)/(60)/(59)`. Battery readings; a ship's
  name does not do this
- **Shared placeholder MMSI** (`mmsi_placeholder`): `413000000`-style (MID + six repeated
  digits), `111111111`, `123456789`/`987654321`/`012345678` **and** ≥3 distinct vessel
  names (`distinct_vessel_names`). A dozen boats broadcast the same number, so the track is
  several boats stitched together and every teleport/zigzag/identity change on it is an
  artefact. A single-name placeholder (one boat's lucky number) is still scored. **Not**
  in `ALIAS_OVERRIDABLE_RULES`: `123456789` named "COAST GUARD" is not rescued
  (`gov_ops_alert.credible_identity` reached the same verdict)

Both new beacon rules are in `ALIAS_BEACON_RULES`, and every consumer of
`check_exclusion_rules` (`fetch_ais_data.is_beacon_identity_event`, `detect_ship_transfers`,
`cable_warning.make_excluder`) picks them up.

**To add a new exclusion rule:** Append a dict to `EXCLUSION_RULES` list. No other code changes needed.

**Invalid-MMSI safety valve** (`ALIAS_OVERRIDABLE_RULES`): a vessel excluded *only* by
`mmsi_malformed` / `mmsi_unassigned_mid` is still analyzed when it (a) shares a normalized
ship name with a valid-MMSI vessel (`build_name_alias_index`: upper-case, punctuation
stripped, ≥6 chars with both letters and digits; net-beacon MMSIs skipped since beacons
reuse the mother ship's name), or (b) is a gov companion. Motivating case: 閩福鼎漁07902 is
412450186 in the Port Bureau feed but surfaced elsewhere as **400449914** (MID 400
unassigned) — the rule would have dropped the fake identity outright. The output carries
`exclusion_overridden`; summary adds `exclusion_overridden` / `identity_alias` counts.
A classified **gov vessel itself** (track `gov` flag or formation hit) takes the same valve — CHINACOASTGUARD14517/14528 broadcast MID 400 around Matsu and 14513 MID 766 off Kinmen and were silently excluded from scoring and cable warnings (`cable_warning.make_excluder` applies the same valve). Measured on the 2026-10-11 data: 363 vessels share a name with another MMSI, 42 of them
invalid-MMSI → rescued; net effect +1 suspicious (`123456789` "MINDONGYU61284": identity
changes + teleports + 18 zigzag turns — since 2026-12-26 that MMSI is excluded by
`mmsi_placeholder`, 20 names on one number).

**Taiwan-vessel exclusion** (in `classify_vessel`, not `EXCLUSION_RULES` — needs track/event
data): vessels are also excluded when (a) the MMSI MID is `416` (Taiwan flag,
`flag_taiwan`), or (b) the **last position** is inside a Taiwan port from `geofence.PORTS`
(`moored_taiwan_port`; CN ports do NOT trigger this). **Anti-spoofing safety valve**: a
vessel matching either rule is still fully analyzed if it has a **substantive**
identity change (7-day window, `substantive_identity_events`, see below), a UN sanctions hit, or is a gov companion — a CN vessel broadcasting a
fake `416` MMSI must not escape detection. Both ids appear in the output's `exclusion_rules` list and
`summary.exclusion_breakdown`. Until 2026-12-26 any identity event opened the valve: 208
MID-416 vessels were analyzed and 49 scored suspicious, on events like `KAO NO.308` →
`KAO NO 308`, `TA FA NO.26` ↔ `DA FA 26` or a garbled `TONG_EAA NO <8\` — Taiwanese boat
names are spelled inconsistently. With the substantive test 36 stay analyzed (8 suspicious),
mostly two Taiwanese boats sharing one MMSI (`FUH YU NO.2` ↔ `HE WORID`).

**Substantive identity change** (`same_vessel_name` / `substantive_identity_changes`):
`identity_events.json` name changes are mostly not new identities — of 5,000 events on
2026-12-26, 1,450 differ only in spacing/punctuation, 408 are truncations
(`66855` → `MINLONGYU66855`), 172 are reception garble. Two names denote the same vessel
when either is uninformative (garble characters, or a default/placeholder such as
`MMSI-416005864`, `TAIWAN5049`, `TEST`, 1–2 letters), the padded trailing token is the only
difference, the cores (upper-case, punctuation and a standalone `NO`/`N0` removed) are
equal or one contains the other (≥5 chars), or the hull numbers are equal and the letters
are ≥0.75 similar (≥0.85 without a number) — `TA FA`/`DA FA`, `DA YI FA`/`DAH YIH FA`. A
change is substantive when the names denote different vessels, or the IMO changes from one
checksum-valid IMO to another. **Call-sign changes never count on their own** — the field
is full of `0000000`, `SSD`, `TEST`, `BZUMS` ↔ `BZUM5`. The same test drives criterion 4.

### Scoring Criteria (8 criteria)

| # | Criterion | Detection Method | Raw Score |
|---|-----------|-----------------|-----------|
| 1a | Cable Proximity | Track points within 5km of submarine cable (bbox pre-filtered, **in-port points excluded**) | +2 |
| 1b | Cable Loitering | Low speed (<5kn) near cable for >3hr **continuous** (slow-timestamp runs split when gap >4h; in-port excluded) | +3 |
| 2 | Zigzag Pattern | ≥3 turns of ≥45° heading change (calc_bearing from positions; anchored `anc` / <1kn points filtered — anchor swing is not zigzag) | +1 |
| 3 | 200m Depth Contour | ≥30% of track time near continental shelf edge | +1 |
| 4 | AIS Anomalies | ≥2 distinct vessel names (`distinct_vessel_names` — spelling variants of one name count once), going dark >18hr gaps, type changes, **substantive** identity events only (high: ≥3 events or one event changing both name and IMO) | +1 (medium) / +3 (high) |
| 5 | Non-Top-10 Flag | MMSI MID not in top-10 flag state set | +1 |
| 6 | Sanctions (UN 1718 + multi-agency shadow-fleet blacklist) | IMO match +8 (high confidence); UN name-only match +4 (Chinese ship names collide often). Blacklist is **IMO-only**; on IMO hit with AIS name ≠ registered name → extra identity-concealment flag | +4/+8 |
| 7 | AIS Spoofing | Impossible physics / box pattern / circle pattern (see false-positive suppression below) | +4 each |
| 8 | ITU MARS Mismatch | Ship name, IMO, or call sign differs from ITU registry. **Dormant**: nothing in CI or the local pipeline fills `data/itu_mars_cache.json`, so it scores 0. Decided 2026-12-26 to keep it that way — `lookup_itu_mars.py` scrapes ITU's web app with a browser User-Agent, so it stays a manual spot-check tool; a cache built by hand is still used | +3 |
| 9 | STS Transfer | Involved in ship-to-ship rendezvous (suspicious: +5, any: +2) | +2/+5 |
| 10 | Offshore Loitering | Commercial vessel (tanker/cargo/lng) milling offshore ≥5 days (`check_offshore_loitering`: >50% points <3kn, median radius from centre ≤20km, low-speed run spans ≥5 days, in-port excluded) — **cable-independent** shadow-fleet standby pattern. Scored **only when also non-top-10 flag** (FoC); plain loitering may be legitimate berth-waiting. | +4 |
| 11 | Survey Pattern (割草式測線) | Parallel + reversing + low-speed legs in one survey box: `grid` (≥3 distinct equidistant lines, spacing CV ≤0.6) or `repeat_transect` (same line re-run, offset MAD ≤5km, mean leg ≥10km). ≥60% of leg **mileage** must be on-axis (count-based would approach 0.5 — a real grid has N-1 short cross legs). Signal gaps >6h split legs; in-port points excluded. Legs separated by >6h are judged as separate campaigns (`SURVEY_CAMPAIGN_GAP_HOURS`); median speed ≥4kn except for gov/research vessels (`SURVEY_MIN_MEDIAN_KNOTS`). | +3 |
| 12 | Gov Vessel Formation | `gov_formations.json` hit: escorted research (研究船 + 海警/海巡) +6, plain gov formation +4 | +4/+6 |
| 13 | Gov Companion 伴航船 | `gov_formations.json` `companion_index` hit — a **non-gov** vessel ≤10km from a moving gov/research vessel in ≥6 snapshots over ≥6h, having itself travelled ≥20km (`detect_gov_formation.track_companions`). Following a research ship +6, other gov ship +5; **+2 more** if it went dark >18h mid-episode. Not multiplied (most companions are fishing boats; ×0.2 would erase it) | +5/+6 (+2) |
| 14 | Identity Alias 同名分身 | Invalid-MMSI vessel (`mmsi_malformed`/`mmsi_unassigned_mid`) broadcasting the same normalized name as a valid-MMSI vessel (`build_name_alias_index`). The valid side is only flagged (`name_aliases`), not scored | +2 |

**Survey-pattern false positives** — AIS ship-type codes are unreliable for CN vessels:
Fujian trawlers (MINDONGYU63179 etc.) broadcast as `other`/`unknown`/`cargo`/`tanker`, and
their 2-4kn trawling is geometrically near-identical to a survey line. Excluding by AIS type
alone gave a **3.08% fleet-wide hit rate with the top 25 all fishing boats**; adding
`is_cn_fishing_vessel()` name matching (shared with `fetch_ais_data.py`) plus the on-axis
mileage test brought it to **0.10%**. Gov/research classification takes priority over the
name rule — `is_cn_fishing_vessel()`'s `^XIANG` (湘) prefix matches 向陽紅.
The second wave (2026-12-26) was merchants: 318 of 334 hits were cargo/tanker. Two causes.
(1) The survey box is clustered in space only, so legs from separate visits to the same
waiting area days apart were stitched into one fake grid. On those hits the median gap
between legs was 18h (max 91h), and line time was 14% of the span. Real survey lines are
run in one go, so the legs are now split into campaigns at gaps >6h.
(2) A waiting merchant drifting on the tide (2.5–4kn, ~6h legs, half a tidal cycle) is
geometrically a repeat transect, so a 4kn median-speed floor was added. Gov/research
vessels are exempt: 海警2504 ran an 8-line grid at 3.0kn.
Result: 334 → 53 hits (merchants 318 → 41; among suspicious vessels 200 → 21). The five-month gov/research
archive still hits: 向陽紅22's grid, 東方紅2's repeat line, CCG patrol lines. No confirmed
merchant survey exists in that archive.

**Gov intent multiplier floor** (`GOV_INTENT_MULTIPLIER_FLOOR = 1.0`): a gov/research vessel
in a confirmed formation — or a gov vessel running survey lines — stops taking the ×0.5
"routine public-service voyage" discount on its *behavioral* score. Deliberately **not**
applied to fishing vessels: the survey detector still has residual false positives on
numeric-named low-speed trawlers, and lifting ×0.2 → ×1.0 would push a single false hit
past the suspicious threshold.

**In-port suppression:** cable landings sit next to ports, so a ship legally moored in
Kaohsiung would otherwise score ~9 (proximity + loiter + combos + buffers) and cross the
suspicious threshold. `annotate_port_points()` marks every track point via
`geofence.is_in_port_cached()` (Taiwan ports 2km / **Taiwan port basins & anchorages with
per-entry radii, `TW_ANCHORAGES`** / CN coastal ports 8km+, shared with STS detection — the
port list lives in `geofence.py`); those points are skipped for criteria 1a/1b and the
geofence buffer bonuses. `TW_ANCHORAGES` exists because `PORTS` is one point + a flat 2km
radius, which doesn't cover a large commercial basin: W35's #3 loitering hotspot
(23.0/120.2, 81.8h) was three foreign-flag cargo ships (HAI BAO / FA ZHAN / OCEAN ANGELA)
berthed at 0.0-0.3kn for 300-447h at 22.967-22.979N/120.171-120.175E — 2.5-3.5km from the
"安平漁港" point, but landward of the Natural Earth coastline, i.e. inside 安平商港, right
next to the TPKM3 landing. Anchorage entries are deliberately **not** added to `PORTS`, so
they suppress the track points without triggering the `moored_taiwan_port` whole-vessel
exclusion — a foreign ship berthed in a Taiwan basin still gets scored on everything else.
Kinmen's 料羅灣外錨地 (W35's #1 hotspot) is deliberately left in: that is signal, not
berthing. Track points also carry the `anc` flag
(nav_status 1=at anchor / 5=moored, written by `fetch_ais_data.py`).

### Vessel Type Multiplier
Applied to **behavioral scores only** (criteria 1-3, 5). High-threat indicators (4, 6-9) are NOT multiplied.

| Type | Multiplier | Rationale |
|------|-----------|-----------|
| cargo, tanker, lng | ×1.0 | Long anchor chains, high tonnage → real cable damage risk |
| fishing | ×0.2 | Small, routine operations, low cable threat |
| coastguard, msa, rescue, research | ×0.5 | China public-service / special-interest state vessels |
| other, unknown | ×0.5 | Uncertain |

**China gov / special-interest vessel detection:** `classify_gov_vessel(name)` in `fetch_ais_data.py` flags Chinese state vessels by name keyword and returns a sub-category:
| Category | Keywords | Frontend color / badge |
|----------|----------|------------------------|
| `coastguard` 海警 | `COAST GUARD`, `CCG\d*`, `HAIJING`, `海警`, `CHINA COAST` | white / 🛡️ |
| `msa` 海巡 (海事局) | `HAIXUN`, `海巡` | blue `#4d9fff` / ⚓ |
| `rescue` 海救 (救助局) | `(DONG\|NAN\|BEI)HAIJIU`, `海救` | orange `#ff9500` / 🛟 |
| `research` 科研/情報 | `XIANGYANGHONG`, `DONGFANGHONG`, `\bTONGJI\b`, `\bKEXUE\b`, `SHIYAN`, `TANSUO`, 向陽紅/東方紅/同濟/實驗/探索… | purple `#c77dff` / 🔬 |

On match `type_name` is overridden to the category and a `gov_type` field (+ `is_coast_guard` for the coastguard sub-type) is set; tier-1 tracks gain a `gov:<category>` flag and these vessels are always retained in tier-1 (so routes accumulate). MMSI-prefix matching is deliberately **not** used (block `413875xxx` is shared with civilian vessels). Two supplementary paths exist beyond name keywords: (1) `KNOWN_GOV_MMSI` — an **exact-MMSI** (not prefix) table of individually-evidenced gov vessels (e.g. `413875010` = 海警1401, observed broadcasting CHINACOASTGUARD1401 on 2026-07-11), consulted when the name doesn't match, so a known cutter that switches to a numeric/meaningless name is still classified; (2) `is_gov_candidate()` — a **pure-digit ship name** (3–5 digits, e.g. "1401") + China MID (412/413/414) sets a `gov_candidate` flag and forces tier-1 retention (compact `cand:1` track flag) for manual review, without auto-classifying. Since 2026-10 it also flags China-MID **local law-enforcement** vessels — 漁政 `YU ZHENG` / 海監 `HAI JIAN` (not `HAI JIANG`) / `CMS\d` / 交通執法 `ZHI FA` / 公安 `GONG AN` — and AIS ship types **35 (military) / 55 (law enforcement)**: before this, 中国海监8027 (off Kinmen), CMS8001 (off Matsu) and several 中国渔政 were in every snapshot but never accumulated a track (tier-1 keeps CN-fishing-name/gov/candidate vessels, tier-2 only cargo/tanker/LNG/identity-changed). ~9 extra tier-1 vessels per snapshot. A **Taiwan-MID (416) name matching only `HAI JING`** is not coastguard — that is also the common Taiwanese boat name 海景; MID 416 needs an explicit `COAST GUARD`/`CCG`/`海警`/`CHINA COAST`. "Name contains 4 digits" is NOT usable as a signal — CN fishing fleets use digit suffixes (MINXIAYU01401 is a fishing boat). Research keywords use word boundaries (`\b`) to avoid false hits (e.g. `AN TONG JING TANG` must not match `TONG JI`). Taiwan CGA (海巡署) is intentionally excluded. `plot_gov_vessel_tracks.py` renders combined historical tracks (colored by category) to `docs/cn_gov_vessel_tracks.png`.

### Combo Bonuses (also multiplied by vessel type)
- Cable proximity + zigzag: +3 (possible anchor dragging) — **only if ≥3 turns happened
  at ≤7kn within 5km of a cable** (`turns_near_cable_below_drag_speed`; `ANCHOR_DRAG_MAX_KNOTS`;
  a ship doing >7kn almost certainly has no anchor down — high-speed zigzag is
  fishing/maneuvering, not anchor dragging). The cable condition was added 2026-12-26.
  Before that, any vessel that passed a cable once in 14 days and made three slow turns
  anywhere got the +3. That was 234 of the suspicious vessels, 105 after the fix.
  `check_cable_proximity` marks near-cable points `near_cable` for this
- Cable proximity + loitering: +2

### Geofence Buffer Bonuses (behavioral, multiplied by vessel type)
Refine the coarse 5km cable net using the per-vessel `geofence` annotation
(`src/geofence.py`, from the **last** position). Bounded, additive:
- Last position ≤1km from a cable (`cable_band == within_1km`): **+1**
- …and inside Taiwan's jurisdiction (zone ∈ internal_waters / territorial_sea /
  contiguous_zone): **+1** more — the precise gray-zone cable-threat scenario.
Constants: `CABLE_BUFFER_1KM_SCORE`, `CABLE_BUFFER_JURISDICTION_SCORE`,
`JURISDICTION_ZONES`. Each scored vessel carries `cable_buffer_1km` /
`cable_buffer_jurisdiction` booleans; summary adds the two trigger counts.
**Not awarded when the last position is in port** — a berthed ship is always in
internal waters near a cable landing; that is routine, not the gray-zone scenario.

### Scoring calibration 2026-12-26 (`claude/scoring-calibration`)
Measured by re-running `analyze_suspicious.py` on the same 2026-12-26 pipeline inputs:
- **Suspicious: 731 → 411.**
- **Critical: 191 → 106.**
- Analyzed vessels: 18,668 → 18,473.

Changes behind the drop:
- Survey campaign split + speed floor (above).
- Substantive identity changes (criterion 4 and the Taiwan valve).
- The three new exclusion rules.
- Anchor-drag turns must be near a cable.
- STS coastal berths and gov pairs (`detect_ship_transfers.py`; 29 → 6 suspicious events).

Only one vessel newly crossed the threshold (JINSHUN 312513000, a survey box exposed by the campaign split). Gov/research suspicious went 15 → 11:
- `123456789` placeholder.
- The two 海巡 boats moored side by side.
- CCG14524, whose slow turns were not near a cable.

**Weekly/monthly report counts after this change lands are not comparable with earlier weeks.**

Known remaining inflator, not fixed:
- `going_dark` (227 of the 411) also fires when a vessel simply sails out of Port Bureau AIS coverage (~40–45nm offshore) and back.
- Telling the two apart needs a coverage model.

### Final Score & Risk Levels
```
final_score = round(raw_behavioral_score × type_multiplier) + high_threat_indicators
```

| Level | Score | Meaning |
|-------|-------|---------|
| critical | ≥12 | Multiple strong indicators |
| high | ≥8 | Suspicious — flagged in output |
| medium | ≥5 | Elevated but not suspicious |
| normal | <5 | No action |

**Suspicious threshold: score ≥ 8**

### Spoofing Detection Details

**Impossible Physics** (`check_impossible_physics`):
- Teleportation: calculated speed > 100 km/h between consecutive points. If the two
  points carry **different vessel names**, it's counted as `mmsi_collision` (shared MMSI,
  common among CN fishing fleets) instead of a teleport — not spoofing.
- Speed mismatch (calc_speed / reported_SOG ratio > 3× or < 0.33×) and bearing mismatch
  (calc_bearing vs reported COG > 60°) are **only evaluated when dt ≤ 1h**
  (`PHYSICS_MISMATCH_MAX_DT_HOURS`) — at the normal 2h snapshot cadence, comparing an
  instantaneous SOG against a 2h average speed only produces false positives.
- **Decision is count AND rate** (`PHYSICS_MISMATCH_MIN_COUNT`=2, `PHYSICS_MISMATCH_MIN_RATE`=0.2
  of the pairs actually checked), and a bearing pair is only checked when **both** fixes are
  under way (SOG ≥ `PHYSICS_BEARING_MIN_SOG_KN` 5kn — a drifting boat's heading is not its drift
  direction) **and** report the same heading (≤ `PHYSICS_BEARING_STEADY_DEG` 30° — the ship didn't
  turn); the displacement must disagree with *both* headings. Heading 0 / >360 (unset / 511) is
  never compared. Why: once the local pipeline went hourly (2026-12-11) almost every pair fell
  under the 1h gate, and "≥2 mismatches anywhere in 14 days" fired on any ship that turned twice
  within an hour — impossible-physics went 9 → 870 vessels, critical 121 → 349, and the W51
  weekly report doubled its critical count. On the 12-07→12-21 archive: old rule 1,213 hits
  hourly vs 3 on the same tracks downsampled to 3h; new rule 31 (24 of them teleports)
- Skips going-dark gaps (>18h) to avoid false positives

**Box Pattern** (`check_box_pattern`):
- ≥3 near-90° turns (65°-115° tolerance)
- Bounding box < 5km, or path closed (start-end < 5km) **with** bounding box <
  `SPOOF_BOX_MAX_BBOX_KM` (10km) — a round-trip voyage also ends where it started
  (bboxes of 220km / 459km were being flagged). Archive 12-07→12-21: 175 → 17 hits
- Filters stationary points (speed < 0.5kn)
- Suppressed when the pattern centroid is **in port** (berthing/anchorage maneuvering
  is right-angle turns in a small closed area by nature)

**Circle Pattern** (`check_circle_pattern`):
- Centroid-based radius CV < 0.25 (low variation = symmetric)
- Arc coverage > 270° (near-complete circle)
- Radius range: 0.1-5.0 km (excludes GPS drift and normal sailing)
- **Anchor-swing suppression**: radius ≤0.6km and (≥half points flagged `anc` or median
  speed <2kn) → a ship swinging on its anchor, not spoofing
- Suppressed when the centroid is **in port** (port-area GPS interference "crop circles"
  are environmental, not vessel-intent spoofing)

### Output
- `data/suspicious_vessels.json` — Top 50 suspicious vessels + top 200 classifications + full summary stats
- `docs/dossiers/{0-12,index}.json` — 船舶卷宗（`build_dossiers.build_and_write`，見 Directory Structure）
- `data/highrisk_snapshot.json`（**gitignored** — update-ais.yml 一天寫 ~17 次）— 全部 suspicious 的 compact 列（`compact_highrisk_row`），供 `aggregate_highrisk.py` 累積成週/月報；`cable_details` 另帶 `loiter_events`（每段 ≥3h 徘徊的起訖/中心/均速，cap 5）與 `loiter_avg_speed_kn`
- Summary includes per-criterion trigger counts, risk distribution, exclusion breakdown
- Every classification carries `flags` (Chinese — LINE/Threads/weekly reports use these) **and an index-aligned `flags_en`** for the English UI. Always add a flag with `add_flag(classification, zh, en)`, never by appending to `flags` directly — `tests/test_analyze_suspicious.py::test_flags_en_aligned_and_english_only` checks alignment and that no CJK leaks into `flags_en`. The frontend reads them through `i18n.flagsOf(v)`, which falls back to `flags` if the lists ever disagree in length. English cable names come from `cable_display_name(slug)` (`docs/taiwan_cables.json` `name`).

### Performance Optimization
- **Exclusion early return**: Buoys/beacons skip all expensive analysis
- **Cable bbox pre-filter**: Only cables whose bounding box overlaps vessel track are checked
- Cable proximity: O(track_points × nearby_cable_segments) instead of all cables

---

## Trajectory Prediction（航跡預測；第 0、1、2 階段已完成）

目標用途（依優先序）：**SAR 暗船比對**（把 AIS 推到衛星過境時刻）與**海纜接近預警**（預測未來 N 小時進入海纜緩衝區）。
訓練一律**離線、在本機**跑，CI 只做推論；可以用 pandas / pyarrow / onnxruntime（本機與 CI 推論皆可），
但 `trajectory_core.py` 維持 stdlib-only（update-ais.yml 只裝 requests + pysocks，tests.yml 只裝 requests + pytest）。

| 檔案 | 角色 |
|---|---|
| `src/trajectory_core.py` | `rt` 定位時刻工具 + P0 基準預測器（`hold` / `cv_reported` / `cv_track`，同一介面 `predict(history, dt_s) -> (lat, lon)`） |
| `src/build_trajectory_dataset.py` | `ais-archive` → 逐 (mmsi, 船名) 航跡 → 切段 → `data/trajectory/points.parquet`（無 pyarrow 時 csv.gz）+ `meta.json` |
| `src/trajectory_model.py` | **P1（CI 推論，stdlib only）**：速度衰減推算 + 經驗 r90 不確定度查表 + 依 r90 收件。`match_sar_ais` 讀 `data/trajectory_params.json` 時用它 |
| `src/fit_trajectory_params.py` | 離線在 train 切分擬合 P1 → `data/trajectory_params.json`（**提交**，16KB） |
| `src/cable_warning.py` | **第 2 階段：海纜接近預警（CI，stdlib only，shadow）**——歷史行為表預測 6/12/24h 內低速進入海纜 5km 的船 + 「意外入區」異常分數 → `docs/cable_warnings.json`。`update-ais.yml` 在威脅評分後執行 |
| `src/fit_cable_warning.py` | 離線擬合預警表 → `data/cable_warning_model.json`（**提交**，~0.8MB）；預測／表鍵／事件定義全部 import 自 `cable_warning.py`，回測量的就是 CI 跑的 |
| `src/eval_trajectory.py` | 回測：`forecast`（1/2/6/12/24h，分船種／動靜／海纜 10km 內）、`sar`（抽點推回的誤差與門檻涵蓋率）、**`sim`（完整 SAR 比對模擬，P1 上線的決策依據）**，p0／p1 並排 → `data/trajectory/baseline_eval.json` |

**`rt` 欄位**：航跡 entry 的 `timestamp` 是抓取時刻，不是定位時刻。航港局 `Record_Time` 是**台灣時間**（`YYYY/MM/DD HH:MM:SS`），
實測落後抓取 2.5–15 分（中位數 3.7 分；超過 ~15 分的船不會出現在回應裡）。tier-1/tier-2 點在「≥1kn 且落後 ≥60s」時寫 `rt`（秒），
`match_sar_ais.load_ais_tracks()` 用 `entry − rt` 還原，快照則直接用 `record_time`。舊資料沒有 `rt` 視為 0。tier-1 檔約 +3%。
`Destination` 欄位航港局整批回空字串，所以沒有歸檔目的港。

**資料現實（2026-10-19 量測，全部歸檔 07-24 → 10-19）**：
- 實際快照間隔遠比 cron 稀疏：歸檔中位數 **2.2h**（p90 4.9h），線上 tier-1 中位數 **3.0h**（p90 5.4h）——GitHub cron 延遲／丟棄 + `data-pipeline` 併發排隊。另有 09-07 起 244h 斷檔（代理事件）。**1h 以下的預測沒有意義**，回測從 1h 起跳但 1h 樣本少
- 切段：39,700 條 (mmsi, 船名) 航跡 → 117,955 段、113 萬點（商船 70 萬、漁船 41 萬、公務船 7.7k）；25% 的點在港內
- 切分依「點的時間分位數」70/15/15（不是時間跨度：08 月密、09 月斷十天，按跨度切 train 會吃 84%）；`crc32(mmsi) % 10 == 0` 的船整條留給 test

**P0 基準（stride 3，全部歸檔，港內發布點不計；median / p90 km）**——之後每個模型都要在同一回測贏過它：

| 群組 | 2h | 6h | 12h | 24h |
|---|---|---|---|---|
| 商船 cv_reported | 2.1 / 12 | 10 / 60 | 27 / 156 | 68 / 376 |
| 漁船 **hold** | 4.9 / 26 | **6.7** / 45 | **7.9** / 56 | **8.3** / 66 |
| 漁船 cv_track | 4.4 / 20 | 18 / 61 | 35 / 122 | 62 / 247 |
| 海纜 10km 內商船 cv_reported | 2.6 / 13 | 14 / 66 | 41 / 175 | 122 / 428 |

- 漁船 6h 以上「原地不動」比等速外插好 3–7 倍：漁船在漁場繞，等速模型把它推出去。這就是第 2 階段「歷史行為模型」要吃的訊號
- 商船回報 COG 可信（`cv_reported` 優於 `cv_track`），漁船則相反（`cv_track` 優於 `cv_reported`）

**SAR 門檻涵蓋率**（`sar` 回測，`within_gate` = 誤差 ≤ `match_sar_ais.gate_km(unc)`）：商船內插 86–96%、單側推算 72–98%；
**漁船單側推算 dt 1–2h 只有 46–52%、2–3h 只有 36–38%**——`UNC_FRAC_DEAD_RECKON=0.5` 對漁船太小，真漁船被門檻擋在外面 → 誤判為暗船。
另外 dt > `MAX_DT_HOURS`（3h）推不出位置的佔比很高（商船 ~38k / 漁船 ~22k 個抽點），與 3h 的實際快照間隔直接相關。這兩點是第 1 階段的第一批改動目標。

### 第 1 階段：P1 運動模型（已接進 `match_sar_ais`）

**為什麼不是 Kalman/IMM**：快照間隔 2–3h、每段平均約 10 點，在這種資料上濾波器的預測平均值退化成「速度衰減推算」；
SAR 比對真正缺的是**校準過的不確定度**。所以 P1 = 兩個由資料擬合的部件（`fit_trajectory_params.py`，train 切分、排除 holdout MMSI）：
- **位置**：位移 = v·τ(1−e^{−dt/τ})（integrated OU 的平均值）。每個 (群組, 動/靜) 在 τ × 速度來源（回報 SOG/COG 或最後兩點實際位移）網格上取
  「各時距分箱中位誤差平均」最小者，**只看 ≤4h**（SAR 用途；海纜預警的長時距是另一組參數）。結果：商船移動中 τ=∞ + 回報值（等速），
  漁船移動中 **τ=1h**（幾小時後趨近原地不動），公務船 τ=12h，靜止船一律 τ≈0.1h
- **不確定度**：r90(群組, 單側/內插, 航速分箱 <1/1–5/5–10/10–15/≥15kn, 時距節點 0.25…8h) = 誤差 0.9 分位。樣本 <30 的格子退回全群組合併表，
  沿時距單調不減，開頭空格以下一節點回填，尾端沒資料就維持空（=不收件，不外插）。`match_sar_ais` 把 r90 當 `unc_extra_km`
- **收件**：r90 ≤ `admit_max_r90_km`（**6.5km**）才給估計，取代 `MAX_DT_HOURS`。靜止船 8h 外照樣可比，高速船 1–2h 就不收

**決策依據是比對模擬，不是涵蓋率**（`eval_trajectory.py --only sim`）：拿真實快照當 SAR 偵測（+σ0.5km 雜訊），隨機 20% 船設為暗船（刪掉全部 AIS），
其餘船從抽掉該點的航跡推算，走 `candidates_for_detection` + `solve_assignment`，量「真船配對正確／配錯船／誤判暗船」與「暗船被認領」。
- 第一版（r90 ≤ 25km）涵蓋率漂亮（val 單側 12%→49%），模擬卻顯示**暗船被認領率 10% → 52%**：門檻放寬後，密集漁船群裡任何不確定的船都能
  「解釋」附近的偵測。`dist/gate` 成本讓越不確定的船成本越低，但換成負對數似然成本（`d²/2σ² + ln σ²`）實測幾乎沒差 —— 認領由門檻範圍決定，不是成本排序，所以沒採用
- 現行 P0 調 `MAX_DT_HOURS` 也是一條取捨曲線（3h→4h：正確 12%→27%，暗船被認領 11%→34%）。P1 的曲線在 val、test **都高於** P0：同樣的認領率下配對正確率高 1.5–5 個百分點
- 選 r90 ≤ 6.5km：test（60 個快照）P0 → P1 = 配對正確 11.9% → **12.9%**、配錯船 8.1% → **6.4%**、暗船被認領 11.1% → **9.7%**、誤判暗船 80.0% → 80.7%
- 真實資料（2026-10-19 的 SAR 窗）：`rematched_local` 176 → **186**。同一份回測的 `sar` 涵蓋率表上 P1 反而較低（收件較嚴）—— 那個指標看不到誤認領，別拿它做決策
- **真正的瓶頸是快照間隔**（3h → 密集船群裡無法分辨誰是誰）。把 `update-ais.yml` 的實際間隔拉回 1–2h，比任何模型改良都更能提升 SAR 比對（2026-12-11 起本機管線逐時，瓶頸隨之換成船群裡的模稜兩可，見下方「逐時資料重新擬合 P1」）

### 快照間隔的根因與修正（2026-10-19）
Actions 執行紀錄（10-05 → 10-19）：`update-ais.yml` 舊排程 243 個 cron 時段只觸發 **76 次（31%）**，全部成功、**沒有任何取消／失敗紀錄**，
排隊等待中位數 **0 分**、執行 6 分鐘 —— 不是 `data-pipeline` 併發卡住，是 **GitHub 直接丟掉 schedule 事件**（官方文件：高負載時可能延遲或丟棄，
整點／半點最嚴重；舊排程全在 :00／:30）。觸發的那 31% 也延遲中位數 39 分（p90 95 分）。03:30／07:30／08:30 UTC 十四天一次都沒跑；
`cloudflare-radar.yml` 同病（168 → 59，35%）；`update-data.yml` 沒被丟（29/28）但延遲 3–8h。
修正（**注意 Actions 負荷**）：`update-ais.yml` 與 `cloudflare-radar.yml` 拿掉自己的 schedule，改由一條共用的 **`pipeline-heartbeat.yml`**
（`src/pipeline_heartbeat.py`，每 20 分鐘 `7,27,47`）查 Actions 執行紀錄，逾期才用 `workflow_dispatch` 派發 —— dispatch 不會被丟。
- 逾期 = 距上次「真的有跑」的 run（排除 cancelled/skipped）：AIS 白天（UTC 00–09）50 分／夜間 110 分，網路掃描 110 分。用「上次執行」而不是快照新鮮度計時，代理斷線時不會每 20 分鐘重試
- **絕不擠掉別人**：`data-pipeline` 群組只保留一個等待中的 run 且會跨 workflow 取消舊的。群組裡已有 queued/waiting → 不派發；閒置 → 最多派 2 條（一跑一等）；正在跑 → 最多派 1 條。心跳自己用 `pipeline-heartbeat` 群組，不進 `data-pipeline`
- **負荷**：心跳 job 只 sparse checkout 一個檔、用 runner 內建的 `gh`、跑幾秒；因為心跳本身也會被丟，實際約 **23 個/天**。比較過的方案：每條 workflow 各自加 20 分鐘閘門 = 兩倍的檢查 job；心跳改 30 分鐘 = ~16 個/天但 AIS 間隔中位數 2.5h、p90 4.75h
- 以實測各時段觸發率模擬：AIS **~10 次/天、間隔中位數 2.25h（p90 ~3.9h）**，網路掃描 ~8 次/天、2.65h；舊排程是 AIS 5.4 次/天、4.4h（p90 7.1h），網路掃描 4.2 次/天。GitHub 正常時資料 run 次數等於原排程（AIS ~17、掃描 ~12/天）
- 心跳停擺的保險：`update-data.yml`（仍自己排程）的 `validate_outputs` 在 AIS 快照 >24h 時判失敗。`gh` 查詢失敗時心跳不派發、job 變紅
- **心跳自己的排程也被丟**（上線後實測約 6 次/天，AIS 間隔仍 ~4h：10-14 → 10-28 中位數 3.97h、p90 5.6h）。解法：`cloudflare/heartbeat-poke/`（Cloudflare Worker Cron，每 20 分鐘 `2,22,42` 呼叫心跳的 `workflow_dispatch`）。Worker 不含排程邏輯，派不派發仍由 `pipeline_heartbeat.py` 決定；GitHub 自己的 schedule 留作備援。需要一把只授權本 repo、只開 Actions: Read and write 的 fine-grained PAT（部署步驟見該目錄 README）。`tests/test_heartbeat_poke.py` 守住 Worker 指向的 workflow 存在且可 dispatch、分鐘與心跳排程錯開
**本機管線為主、Actions 為備援（2026-12）**：代理反覆失效（12-01、12-06、12-10 起），改由一台台灣境內常開主機直連港務局（不設 `USE_PROXY`）跑與 `update-ais.yml`／`update-data.yml` 相同的步驟並 push（commit 訊息帶 `(local)`）。兩道新鮮度閘門讓 Actions 只在本機停擺時接手：
- 心跳 `DATA_FRESHNESS`：`data/ais_snapshot.json` 的 `updated_at` 比該時段間隔新 → 不派發 `update-ais.yml`（心跳 sparse checkout 多取這個 2.7MB 檔）。資料變舊後仍依「上次執行」計時，代理斷線時不會每 20 分鐘重試
- `update-data.yml` 的 `gate` job（`src/freshness_gate.py`，stdlib）：`data/sar_ais_matches.json` 10h 內已更新 → 跳過整個 job；`workflow_dispatch` 一律執行
- 本機持有 `vessel_profiles.json`／`ais_track_commercial.json` 的實體檔，不受 Actions 快取冷啟動影響；冷啟動時從 `ais-archive` 與 git 歷史裡每一版 `ais_snapshot.json` 重建（Actions 快取裡的 tier-2 也包含 update-data 那幾輪，那些沒進歸檔）
Tests: `tests/test_pipeline_heartbeat.py`（資料新鮮度）、`tests/test_freshness_gate.py`。

### 逐時資料重新擬合 P1（2026-12-26）
**實際間隔**（`ais-archive` 每輪一檔的時間戳）：W45–W49 中位數 6–15h（代理斷線、Actions 接手），**W50 起本機管線逐時**：W51 中位數 1.00h、p90 1.47h、22 輪/天。所以現行參數改用 `--start 2026-12-11` 擬合（train 12-11 → 12-22，單側 131 萬／內插 45 萬樣本）。τ 結構不變（商船移動 τ=∞ 回報值、漁船 τ=1h、公務船 12h）；變的是短時距的 r90 —— 舊表在 ≤0.5h 沒有樣本、用下一節點回填，現在有實測：漁船 1–5kn 內插 0.25/0.5h 1.5/2.3km（舊 3.0）、商船 10–15kn 2.0km（舊 3.8）→ 門檻變窄。收件門檻維持 6.5km。

比對模擬（逐時窗，匈牙利＋`MAX_MATCH_COST` 0.5；正確／配錯／誤判暗船／暗船被認領 %）：

| | val（25 快照） | test（34 快照） |
|---|---|---|
| P0 | 49.4 / 34.2 / 16.3 / 54.0 | 52.9 / 31.2 / 15.9 / 49.0 |
| 舊 P1（3h 資料擬合） | 49.3 / 38.9 / 11.8 / 60.7 | 53.2 / 34.5 / 12.4 / 56.0 |
| **新 P1** | **50.4 / 35.5 / 14.1 / 55.8** | **53.4 / 32.3 / 14.2 / 52.1** |

- 新 P1 在兩個切分都優於舊 P1：配錯 −3.4／−2.2、暗船被認領 −4.9／−3.9 個百分點，正確持平，代價是誤判暗船 +2 個百分點
- **逐時資料上模型已經不是瓶頸**：幾乎每艘船都推得出位置，正確率對所有模型、門檻（3–10km）、`MAX_MATCH_COST`（0.25–0.7）都落在同一條曲線上 —— 放寬只換來更多配錯與認領。新 P1 與 P0 的曲線幾乎重疊，舊 P1 較低。瓶頸變成密集船群裡的模稜兩可（配錯 ~32%、認領 ~50%；3h 資料時是 6%／10%，因為那時八成真船推不出位置）
- **模稜兩可邊際**是下一個槓桿：最佳與次佳候選成本差 <0.1 就標「未定」→ test 配錯 32 → 8%、暗船被認領 52 → 18%，但約 40% 偵測變成未定 —— 需要地圖上的第三種狀態，是產品決策
- 模擬偏差：每個快照約 590 個偵測但 ~2,800 個候選，其中 ~2,300 個在 T 沒有點（靜止去重、港內）——佔認領的 40–55%。這部分不全是假象：真實偵測只有 GFW 沒配上的那些，候選卻是全部 AIS 船
- 真實資料（2026-12-26 本機管線資料，AIS 覆蓋內 3,519 筆）：重比對 P0 289／舊 P1 275／新 P1 242；新的幾乎是舊的子集（239 筆共有、230 筆同一艘）。少掉的 36 筆中位距離 2.1km、內插 21 分鐘、多為貨輪油輪 —— GFW 自己的 AIS 對 Class A 商船涵蓋很好卻沒配上，較可能是配錯

退回舊行為：刪掉 `data/trajectory_params.json`，或設 `TRAJECTORY_ESTIMATOR=p0`。`sar_ais_matches.json` 的 `params.estimator` 記錄本輪用哪一個。
重新擬合：`python3 src/fit_trajectory_params.py --archive <ais-archive> --start 2026-12-11`（只用逐時資料，~30 秒），再跑 `eval_trajectory.py --archive <ais-archive> --start 2026-12-11 --split test --only sim` 驗收。間隔若再變（本機管線停擺、Actions 接手）要重量再決定窗口。

### 第 2 階段：海纜接近預警（shadow，`cable_warning.py`）

**問題定義**：在海上、海纜 5km 外、不在港內的船，未來 H（6/12/24）小時內會不會出現「海纜 5km 內、<5kn、不在港內」的點 ——
與威脅評分的海纜鄰近（`CABLE_PROXIMITY_KM`=5）與低速（`CABLE_LOITER_MAX_KNOTS`=5）同一組門檻（`is_entry_event`）。事件發生後評分才看得到，預警要提前。
基準率（全部歸檔）：商船 6h 0.7%／12h 1.3%／24h 2.0%，漁船 4.8／6.8／7.8%。商船入區前的距離中位數 16km、p90 78km（從遠處來）。

**模型 = 歷史行為表**（pattern of life）：P(入區 | 群組, 0.1° 格, 航速分箱 <1/1–5/5–12/≥12kn, 航向 8 扇區, 距海纜分帶 5–10/10–20/20–40/≥40km)，
階層收縮 群組 → 群組×距離帶×航速 → ×格 → ×格×航速 → ×格×航速×航向，每層 `p = (k + 10·p_上層)/(n + 10)`（資料少的格自動退回上層，1/1 不會變 100%）。
格層樣本 <5 不存。表格與威脅評分用同一套排除規則（`analyze_suspicious.check_exclusion_rules`）—— 只用 `is_nonvessel_ais` 時 `321 12V2`、`7V7`、
`NETFISHING 7V7` 這類漁網信標（MID 106/200、MMSI 長度錯）佔滿 'other' 群組的預警。台灣船（MID 416）比照 `flag_taiwan` 不列入預警。

**選模（test 切分，12h）**——運動學外插反而不行：船在海纜旁是減速、轉向進港或錨泊，直線外插抓不到：

| 商船 | AUC | 前 1% 警示精確度／召回 |
|---|---|---|
| B0 只看現在距離 | 0.74 | 2.8% / 3.1% |
| B1 P1 外插路徑最近距離 | 0.71 | 2.5% / 2.7% |
| **M1 歷史行為表** | **0.84** | **22.8% / 24.7%**（基準率 0.92%） |

正式模型（排除信標後）test：非漁船 12h AUC 0.84、前 1% 精確度 23.5%；6h AUC 0.89；24h 0.81。漁船 AUC 0.91 但基準率高、量大。
警示門檻 `alert_p` 在 val 上取「非漁船精確度 ≥20% 的最低門檻」= **p12 ≥ 0.12**，test 實測精確度 18.4%、召回 33.9%（約 19 倍基準率）。
漁船只有已被評為 high/critical 才列入預警（否則一輪上百艘）。2026-10-24 現況資料試跑：評估 1,092 艘 → 預警 17 艘，集中在澎湖外待命的權宜船籍油輪、
金門／馬祖外低速貨船 —— 正是 2023 台馬、2025 澎湖斷纜的海域。

**高分區不是雜訊**：商船低速入區最密的格是淡水／台北港外（2,445 次）、布袋外、馬祖福澳（1,337）、澎湖馬公（990）、金門料羅灣、基隆外海 50km ——
全是海纜登陸點旁的候泊水域。所以預警本身會含大量例行候泊船；用 `risk_score`／`risk_level`（併自 `suspicious_vessels.json` 的 `all_classifications`）
與下面的異常分數區分。

**意外入區（異常分數，shadow）** `unexpected_entries`：已在區內低速、且 3–12h 前還在區外（不在港內）的船，回看當時的入區機率 `prior_p` ——
越低 = 越不是常態候泊的接近。test 期間 171 件非漁船新入區，prior_p 中位數 0.105、p10 ≈ 0；最低的幾件是 5–6h 前還在 20–130km 外高速、
突然在金門／廈門間海纜 5km 內減速的陸籍貨船，以及**在馬祖海纜 4.8km 內減速的 CHINACOASTGUARD14516**。一直待在區內的船不算「剛進來」。

**輸出**：只提交 `docs/cable_warnings.json`（每輪 AIS 更新重寫，比照 `cf_radar.json` 不放 `data/` 雙份）；`alerts` 上限 100、`unexpected_entries` 50；
最新定位比快照舊 >3h 的船不評。CI 成本：讀 tier-1/2 + 快照 ~數秒、海纜距離以 0.01° 快取。**尚未進評分、不推 LINE**；首頁海纜面板（`#cableWarnSection`）與行動版底部面板只列**商船／公務船**的 alerts（`docs/js/cable-warnings.js`，≥40% 醒目、其餘收合），船舶卷宗顯示該船自己的預警。意外入區的 `prior_p` 未驗證，前端不顯示這個分數。

**線上驗證（出題 → 24h 後對答案）**：離線 test 指標是歸檔上的數字，前端要寫「預警有幾成真的進去」就得用上線後的結果。每輪把每筆預警記成一個樣本（船、定位時刻、當時的 p6/p12/p24；同一定位時刻只算一次），之後每輪從航跡補上它之後的定位，滿 24h 依**群組（商船 c／其他 o／漁船 f）× p12 分檔（<20／20–30／30–40／≥40%）**結算進 daily 計數 → `cable_warnings.json` 的 `validation`。24h 內完全沒有後續定位的樣本是「無法判定」，不進精確度分母。狀態檔 `data/cable_warning_log.json` **gitignore**（本機管線持有），遺失時由上一輪輸出的 `validation.daily` 重建已結算的歷史。`--replay-days N` 用現有航跡逐時回放補上上線前的日子（只補還沒有的日子；`validation.replay_days` 揭露，前端照寫）。
回放 2026-12-12 → 12-24（逐 2 小時，同一模型與門檻）：商船 p12 <20／20–30／30–40／≥40% 檔，12h 內真的低速入區 20／33／43／**47%**（模型平均 16／24／34／52%）；≥40% 檔裡距海纜 ≥7km 且 ≥1 節（不是錨泊船在 5km 線上晃）仍有 56%。'other' 群組 ≥40% 檔是 70%，但以 `00C`、純數字船名、亂碼、`CT3-5650 11V9` 這類漁網信標（電壓寫法 `11V9` 沒被排除規則抓到）為主，所以分開計、首頁不列。
重新擬合：`python3 src/fit_cable_warning.py --archive <ais-archive>`（~80s，同時印出 test 指標並寫進模型檔的 `metrics`）。

**後續階段**：意外入區先驗證再顯示；觀察線上驗證一段時間後再決定是否進評分／推 LINE；
(3) 深度模型（本機訓練 → ONNX → CI 推論）+ 前端預測錐形。
Tests: `tests/test_trajectory.py`、`tests/test_trajectory_model.py`、`tests/test_cable_warning.py`（含線上驗證與回放）、`tests/cable-warnings-smoke.js`（前端）。

---

## match_sar_ais.py — SAR × Local-AIS Re-matching (dark-vessel de-noising)

GFW's matched/unmatched flag uses GFW's own AIS feed; the Port Bureau AIS feed is
denser near Taiwan. This module re-matches every GFW-**unmatched** SAR detection
against local AIS to remove false dark ships. Runs in `update-data.yml` right after
`fetch_gfw_data.py` (which now also writes `data/sar_detections.json` — the full,
full-precision unmatched detection list; `dark_vessels.json`'s 400 rounded samples
are only a fallback).

Pipeline (per detection):
1. **Fixed-infrastructure filter** — wind turbines/aquaculture platforms detected as
   ships. Two mechanisms:
   - **Cross-run recurrence** (`data/sar_detection_history.json`): within a single
     30-day GFW window fixed infrastructure does **not** recur — the aggregated
     detections are full-precision and every one lands in a unique 0.01° cell (a wind
     farm shows up instead as many *same-date* regularly-spaced array detections,
     imaged once per window). The recurrence signal only emerges across cron runs, so
     detections are accumulated per **0.03° cell** (`INFRA_CELL_DEG`; S1 geolocation
     ~0.5km ≪ 3km, so a fixed target's centroid falls back in the same cell across
     passes) over `HISTORY_RETENTION_DAYS` (90); a cell seen on ≥ `INFRA_MIN_DATES`
     (3) distinct overpass dates → infrastructure (`update_detection_history` +
     `recurring_cells_from_history`, both pure). History is committed via
     `update-data.yml`'s `git add data/`, mirroring `dark_vessel_history.json`.
     `detect_infrastructure_cells` (single-window) is kept only as the fallback when no
     history is passed (synthetic tests).
   - **Static mask** `data/fixed_infrastructure.json` (`{"points":[{lat, lon,
     radius_km}]}`, `load_fixed_infra_mask()`) — committed hand-authored seed of known
     offshore wind farm zones (Taiwan Changhua/Miaoli, Fujian, Jiangsu Rudong; grounded
     in the observed same-date array signature), the immediate deterministic backstop
     before history accumulates. Extend with a GFW fixed-infrastructure export when
     available.
   Summary carries `infrastructure_filtered` (recs removed), `infrastructure_cells_detected`
   (recurring cells), and `infra_source` (`history`/`window`).
2. **Time interpolation / dead reckoning** — SAR imaging is instantaneous; AIS is a 2h
   snapshot cadence. AIS tracks (tier-1 + tier-2 + snapshot; AtoN/buoy/net-beacon
   transmitters excluded) are interpolated to the SAR overpass instant. Overpass time
   priority: per-detection timestamp (from the report endpoint's **`entryTimestamp`** —
   `fetch_gfw_data.extract_detection_timestamp()`; accepted only when `entryTimestamp ==
   exitTimestamp` and its date matches the row's own date, so a long `date-range` that
   flattens both fields into the whole query window can't poison Δt) > **real Sentinel-1
   pass times from NASA CMR**
   (`fetch_s1_passes.py` → `data/s1_pass_times.json`, per-date/per-platform IW-GRD
   acquisition times + asc/desc, optional `EARTHDATA_TOKEN` Bearer; frames ≤30min
   apart cluster into one pass) > fixed pass windows at Taiwan longitude (ascending
   ≈09:50 UTC, descending ≈21:55 UTC; both tried, best kept). Summary carries
   `s1_real_pass_dates`.
3. **Dynamic gating radius** — gate = base error (SAR geolocation 0.5km + 4wings HIGH
   grid quantization 0.8km + AIS 0.1km) + maneuver uncertainty, clamped to [1.5, 10] km.
   Never a fixed radius. Maneuver uncertainty comes from the **P1 motion model** when
   `data/trajectory_params.json` is present (`trajectory_model.estimate_position`: fitted
   velocity decay + empirical r90 table, admission r90 ≤ 6.5km instead of `MAX_DT_HOURS`;
   see **Trajectory Prediction**), else from the original speed × Δt × method factor
   (`estimate_position`, `MAX_DT_HOURS`=3h). `TRAJECTORY_ESTIMATOR=p0` forces the latter.
4. **One-to-one assignment** — per (date × pass) group: Hungarian algorithm
   (`scipy.optimize.linear_sum_assignment`) when scipy is available, else globally
   cost-sorted greedy NN with gating. Prevents one vessel "absorbing" several
   detections in dense areas. **`MAX_MATCH_COST` = 0.5** (cost = dist/gate): pairs beyond
   half the gate are dropped, and the Hungarian solver gets a per-detection "dark" column
   at that cost — without it Hungarian forces as many pairings as possible, wrong ones
   included. Decided on the sim (2026-10-28, val/test): wrong-vessel 7.4→5.5% / 12.0→9.0%,
   dark claimed by another ship 10.9→7.9% / 18.4→13.3%, correct flat; cost: +2–3 pts of
   real ships labelled dark. Tested and rejected: course-aligned elliptical gate (no
   change). Recorded as `params.max_match_cost`.
   **Near-ties are annotated, not re-judged** (`AMBIGUITY_MARGIN` = 0.1, 2026-12-26): when
   another vessel's cost is within 0.1 of the chosen one (`runner_up_gap`), the match is
   flagged `rematched[].ambiguous`. `summary.rematched_ambiguous` counts them, and
   `params.ambiguity_margin` records the margin. `rematched_local` / `residual_dark` are
   unchanged.

   Leaving near-ties undecided would cut errors a lot in the sim:

   | Sim run | Wrong vessel | Dark claimed by another ship | Undecided |
   |---|---|---|---|
   | 3h data (2026-10-28) | 3.4% | 6.4% | 19% |
   | Hourly data, test split | 32 → 8% | 52 → 18% | ~40% |

   That needs a third map state the frontend doesn't have yet. On real detections
   (2026-12-26) only **20 of 276** local re-matches are near-ties (7%). The sim treats
   every dense-fleet AIS fix as a detection, so it overstates this. Decide on a third
   state after a few weeks of `rematched_ambiguous`.
5. **Length cross-validation** — when a detection carries a SAR length estimate and the
   AIS side has a registered length: relative diff >35% AND >30m → `length_mismatch`
   (identity-spoofing lead). Dormant until a detection-level SAR source is wired (the
   daily sar-presence dataset carries no lengths).

Output `data/sar_ais_matches.json` (copied to `docs/`, summary embedded in
`data.json` as `sar_ais_matching`):
- `summary` — dark_total / infrastructure_filtered / in_ais_coverage /
  rematched_local / residual_dark / false_dark_removed_pct (SAR window is 30 days but
  local AIS retention is 14–28 days, so out-of-coverage detections are reported
  separately, not counted as verified)
- `rematched` / `residual_dark` / `infrastructure_cells` (recurring-cell centers) detail lists
- `infrastructure` — **per-detection** fixed-infrastructure list (`{lat, lon, date,
  detections, reason}`, `reason` ∈ `recurrence`/`mask`), so every dark-vessel card can
  show a definitive verdict instead of going blank on a filtered point
- `density_grid` — residual-dark 0.1° heatmap cells
- `zone_series` — daily time series by maritime zone (12nm / 24nm contiguous / EEZ,
  via `geofence.classify_maritime_zone`) and by compass sub-zone, both `raw_*` and
  `screened_*` variants — ready for changepoint detection.

Tests: `tests/test_match_sar_ais.py` (pure-function synthetic tests; CI has no scipy,
so the greedy fallback path is exercised there and the Hungarian path when scipy is
installed).

---

## Common Commands
```bash
python3 src/fetch_ais_data.py          # Fetch AIS data + update profiles + save tracks
POOL="$(cat pool.txt)" python3 src/diagnose_proxy.py  # 代理連線診斷（分辨代理商擋 vs 目的端擋）
python3 src/fetch_gfw_data.py          # Fetch GFW SAR data
python3 src/fetch_cloudflare_radar.py  # 網路流量異常偵測 + 海纜旁滯留船隻關聯
python3 src/fetch_radar_counties.py    # Radar ADM1 分區（4 個）網速／流量指數
python3 src/probe_radar_regions.py     # Radar 縣市粒度能力實測（哪些端點吃 geoId）
python3 src/build_tw_counties.py       # 產生 docs/tw_counties.geojson（22 縣市界，一次性）
python3 src/match_sar_ais.py           # Re-match GFW dark detections vs local AIS（TRAJECTORY_ESTIMATOR=p0 退回舊推算）
python3 src/fit_trajectory_params.py --archive <ais-archive>           # 離線擬合 P1 → data/trajectory_params.json
python3 src/eval_trajectory.py --archive <ais-archive> --split test   # 回測（forecast + sar + sim 比對模擬）
python3 src/cable_warning.py           # 海纜接近預警（shadow）→ docs/cable_warnings.json
python3 src/fit_cable_warning.py --archive <ais-archive>               # 離線擬合預警表 → data/cable_warning_model.json
python3 src/detect_ship_transfers.py   # Detect STS rendezvous events
python3 src/detect_gov_formation.py    # 公務船編隊偵測（≥2 艘公務/科研船 ≤10km 持續 ≥6h）
python3 src/analyze_suspicious.py      # Run threat scoring engine
python3 src/aggregate_highrisk.py --mode accumulate       # 高風險船每日累積（讀 highrisk_snapshot）
python3 src/aggregate_highrisk.py --mode weekly --force   # 產上一 ISO 週報 docs/reports/weekly/
python3 src/aggregate_highrisk.py --mode monthly --force  # 產上一日曆月報 docs/reports/monthly/
python3 src/generate_dashboard.py      # Consolidate → docs/data.json
python3 src/extract_all_routes.py      # Batch extract vessel routes (tier-1 + tier-2) + upsert 到 Supabase
python3 src/extract_all_routes.py --no-supabase   # 同上，但只寫本地檔案
python3 src/lookup_itu_mars.py <MMSI>  # Single/batch ITU MARS lookup
python3 src/generate_summary.py --mode daily   # Generate report
python3 src/publish_threads.py --dry-run       # Test Threads post
python3 src/publish_threads.py --post-file data/threads/<id>.json --dry-run  # 已確認的單則貼文（Actions：publish-threads.yml 的 post_file 輸入；圖片網址釘在該次 commit，超過字數直接失敗不截斷）
python3 src/gov_ops_alert.py           # 中國公務船異常動態警示 → docs/gov_ops/alert.json
python3 src/SendMessage.py --dry-run           # Test LINE daily push (text + 2 maps)
python3 src/SendMessage.py --mode weekly --dry-run   # 週報推送（熱區圖 + 船種/船籍統計圖）
python3 src/SendMessage.py --mode monthly --dry-run  # 月報推送
python3 src/gov_daily_activity.py -o out.png   # 昨日海警／公務船動態摘要 + 動態圖
```

## Required Secrets (GitHub Actions)
- `GFW_API_TOKEN` — Global Fishing Watch API (required)
- `EARTHDATA_TOKEN` — NASA Earthdata Login user token (optional): passed as Bearer to CMR by `fetch_s1_passes.py` when querying real Sentinel-1 pass times. CMR metadata search also works anonymously, so the pipeline degrades gracefully if unset/expired (EDL tokens expire — regenerate at urs.earthdata.nasa.gov). When CMR fails entirely, `fetch_s1_passes.py` falls back to the CDSE OData catalogue (anonymous)
- `CDSE_ACCESS_KEY` / `CDSE_SECRET_KEY` — Copernicus Data Space (CDSE) S3 keys (optional, **not used by CI**): for the local evidence tool `src/fetch_sar_chip.py`, which pulls a Sentinel-1 GRD image chip around a residual-dark detection via S3 range reads (a few MB, not the 1GB scene) for manual confirmation + rough target-length estimate. Generate at eodata-s3keysmanager.dataspace.copernicus.eu
- `THREADS_USER_ID`, `THREADS_ACCESS_TOKEN`, `THREADS_APP_SECRET` — Threads posting (optional)
- `LINE_CHANNEL_ACCESS_TOKEN`, `LINE_USER_ID` — LINE Bot daily push (`LINEBot.yml` / `SendMessage.py`; optional). Images need the workflow's `GITHUB_TOKEN` (uploaded to `data/charts/` via the Contents API to get public raw URLs)
- `GEMINI_API_KEY` — Google Gemini LLM captions for Threads + LINE daily report (optional; both fall back to fixed templates)
- `SUPABASE_URL` + `SUPABASE_SERVICE_KEY` — Supabase 逐船航跡儲存（`vessel_routes` 表）。**service_role key 會繞過 RLS，只能放 Actions secret**。設定後 `update-ais.yml` / `update-data.yml` 會把航跡 upsert 到 Supabase 並自動跳過 `vessel-data` 分支的 force push；未設定時整條路徑退回舊行為。`SUPABASE_ANON_KEY`（唯讀，可公開）給 `LINEBot.yml` / `publish-threads.yml` 在分支缺檔時點查航跡用；前端的同一把 key 寫在 `docs/js/vessel-routes-source.js`
- `CLAUDEFARETOKEN` / `CLAUDEFLAREACCOUNTID` — Cloudflare Radar API（optional，`fetch_cloudflare_radar.py` + `fetch_radar_counties.py` + `probe_radar_regions.py`）。Token 需具備 **Radar Read** 權限；Radar 端點不需要 account ID（只作記錄）。未設定時 `update-data.yml` 的偵測步驟自動跳過。程式亦接受標準名稱 `CLOUDFLARE_API_TOKEN`（注意 secret 名稱是 Cloud**flare**，目前的 `CLAUDEFARE`/`CLAUDEFLARE` 拼法已在別名清單中支援）

## Architecture Notes
- No build step. Frontend is plain static files.
- AIS data fetched via SOCKS5 proxy (pool in `secrets.POOL`, `host:port:user:pass` per line).
  Both schemes are tried, **interleaved per proxy** (`PROXY_SCHEMES` in
  `fetch_ais_data.py`, `PROXY_SCHEME` env overrides) — see the 2026-09-17 note below for
  why neither one can be trusted as *the* answer. `socks5://` makes
  requests resolve DNS **locally** and hand the proxy a bare IP; the provider's allow/blacklist
  matches on hostname, so the AIS endpoint got blocked — 2026-09 Byteful support: "you are
  accessing it via the IP address rather than the hostname". `socks5h` lets the proxy resolve,
  so `mpbais.motcmpb.gov.tw` is what it sees — which matters only when their resolver
  can resolve it. Symptom to recognise: `ais_snapshot.updated_at`
  frozen (09-07 → 09-17) while every run stays green, because `save_all()` keeps the old
  snapshot on a 0-vessel fetch — `validate_outputs.py` now fails on a snapshot older than
  `AIS_SNAPSHOT_MAX_AGE_HOURS` (24h).
- Reading SOCKS5 failures: the REP code says *who* refused, but **read it against a
  control probe, never on its own**. `0x02 Connection not allowed by ruleset` is the
  provider's own rule. `0x05` nominally means "connection refused", but on Byteful's
  proxies a **DNS failure also comes back as 0x05** (measured: resolving a
  deliberately non-existent domain returns 0x05, not the expected `0x04`), so 0x05
  here means "the proxy could not resolve it", not "the far end refused".
- **0x04 means different things per scheme** (matched against Byteful's dashboard
  Status Code): over `socks5h` (hostname sent) it is the provider failing to resolve
  the name (dashboard 3172 for `mpbais…`, 8213 for the nonexistent-domain probe); over
  `socks5` (IP sent — nothing to resolve) it is dashboard **8213 "No node found for
  given parameters"**: no exit node matches the POOL username's parameters
  (country/city/ISP/session). Confirmed 2026-12-08 (request `2662221b…`, target
  `61.57.43.122`, from a GitHub runner). Both outages (12-01→12-02, 12-06→12-08) were
  this: every exit, every target incl. `example.com`, at once. The fix is on
  Byteful's side or in the POOL username parameters, not in client ordering.
  `diagnose_proxy.describe(exc, scheme)` labels it per scheme and `verdict()` now
  derives the 判讀 from the actual results (it used to print a fixed legend,
  including a "控制組-主機名 ✅" line that never happened that run).
- `src/diagnose_proxy.py` is what settles it, and it exists because a bare failure
  code is ambiguous. Run it from the **`proxy-diagnose.yml`** workflow
  (`workflow_dispatch` only, commits nothing) — POOL lives only in secrets, so there
  is no local copy of the pool. The repo and its Actions logs are public, so the
  script prints the proxy's port but not its host and masks the exit IP to two
  octets; do not pass `--show-host` there. It is slow (~29 min for 3 proxies × 7
  probes): the per-probe `timeout` does not bound the proxy-side DNS stage.
- **2026-09-17, how it actually resolved — and why the scheme order is now
  interleaved.** The day ran through three different failure states in a few hours,
  which is the real lesson: *which* scheme works is a property of the provider's
  current rules and resolver, not something to hard-code an order around.
  1. Both schemes blocked. `socks5` (IP form) → 0x02; `socks5h` → 0x05.
     `proxy-diagnose` at 13:42 showed `mpbais.motcmpb.gov.tw` over `socks5h` → 0x02
     and port 80 → 0x02 as well (not bound to 443), while `example.com` over the
     same proxy and scheme returned HTTP 200, and every exit was **Taiwan / Taipei
     City** on a HiNet residential IP. So: the hostname was on the provider's
     ruleset blacklist; not geo-blocking, and not MPB refusing foreign exits.
     Support's "accessing it via the IP address rather than the hostname" did not
     hold up on its own either — `example.com` over plain `socks5` was also 0x02,
     i.e. refusing IP-form CONNECT is a blanket rule of theirs, independent of MPB.
  2. The provider lifted the blacklist. `socks5` (IP form) started working —
     HTTP 200, 6840 features — which is the **opposite** of what support said.
  3. `socks5h` still fails, with 0x05 = their resolver cannot resolve
     `mpbais.motcmpb.gov.tw`. So the hostname path is still dead, for a different
     reason than before.
  The near-miss worth remembering: the sequential design (sweep `socks5h`, then a
  short `socks5` fallback) put the only working path at attempt #31 behind 30
  useless ones, and a reverted fallback budget of 1 would have failed the run
  outright. `build_proxy_attempts` now **interleaves** — each proxy tries every
  scheme before moving on — so both schemes are covered by attempt #2 whichever one
  the provider happens to allow that day.
- Raising `MAX_PROXY_ATTEMPTS` is **not** a workaround for a rule-layer block: 30
  random exits out of the 100-proxy pool behaved identically, which is what a rule
  looks like, not per-exit-IP luck. It is now 16.
- **2026-11-30 — the opposite case: per-exit variance + a dead resolver.** AIS
  fetches returned 0 vessels from 11-26 23:55 UTC. `proxy-diagnose` showed
  `socks5h` 0x04 on every exit (same code as the nonexistent-domain probe → the
  provider's resolver cannot resolve `mpbais.motcmpb.gov.tw`), while `socks5`
  (IP form, `61.57.43.122`) was 0x02 on port 8386 but **HTTP 200, 3.4MB on
  8502 and 8769** in the same run — so this time the IP-form block *is*
  per-exit. The 11-29 13:16 run spent 6 of its 12 attempts on the dead
  `socks5h` and its 6 IP-form attempts all drew blocked exits.
  `fetch_via_proxies` now drops `socks5h` for the rest of a run the first time
  it returns 0x04/0x05 (`is_proxy_resolver_failure` — resolver state is
  provider-wide, not per-exit; only when another scheme remains), so every
  remaining attempt goes to a fresh exit over IP form. 0x02 never disables a
  scheme. Byteful's dashboard is in Taiwan time (UTC+8) and logs these
  hostname-form failures as status 3172.
- **Last-successful exit goes first** (`data/proxy_preference.json`, port + scheme
  only — the repo is public, so no host/credentials): on success the fetch records
  which port/scheme worked, and the next run tries it first before rotating. Not
  pinned: which exits reach MPB changes over time (8502 worked 11-30, failed 12-02).
  `PROXY_PREFER_PORT` overrides. On 12-02 the whole Byteful account was down for
  ~1.5 days (even `example.com` 0x02/0x04) — no client-side ordering helps there.
- CSIS methodology from "Signals in the Swarm" report: cable proximity, zigzag detection, going-dark, identity manipulation.
- Monitoring area (`TAIWAN_BBOX` in `fetch_ais_data.py`): 19-30°N, 116-130°E (Taiwan Strait, East Taiwan, South/East China Sea).
- Timestamps in ISO 8601 (UTC). Track points deduplicated by consecutive identical lat/lon.
- Static matplotlib maps (gov-vessel tracks, LINE daily 海警 map, suspicious-vessel track map) share their basemap via `src/map_basemap.py`: real coastlines from the committed `data/land_basemap.geojson` (Natural Earth 1:10m clipped to the monitoring area by `build_land_basemap.py`) + submarine cables from `cable-geo.json`. Frontend Leaflet maps are unaffected — they use tile layers.
- Any workflow that renders a matplotlib map with Chinese text must `apt-get install fonts-wqy-zenhei` — GitHub runners ship no CJK font and the labels silently become tofu boxes (`update-data.yml`, `LINEBot.yml` both do).
- Mobile-first design with `@media (max-width: 900px)` breakpoint; safe-area-inset for notched devices.
- z-index stack: bottom-nav 1500, bottom-sheet 1400, map overlays 1000, onboarding 9999.
- MIT License.
