# docs/ — Frontend (GitHub Pages)

## Architecture
Zero-build static site. All HTML/CSS/JS served directly by GitHub Pages. No framework, no bundler.

## Pages

| File | Purpose | Data Source |
|------|---------|-------------|
| `index.html` | Main monitoring dashboard — live map, vessel markers, suspicious list, onboarding tour. **Desktop shell (≥901px) is a vertical flow, not a 100vh grid**: header (brand / `.header-nav` / lang+status) → `.main-grid` = map pane (left) + `.metrics-rail` (right: `.today-brief` 今日態勢 card on top — moved off its full-width band above the map to declutter — then the 4 key-metric tiles + their slide-out panels) → `.about-teaser` / footer. The `.ai-summary` GEO abstract and the 🩺 資料健康 freshness table were **removed to cut information load** — the map is the homepage's subject. GEO abstracts stay on the sub-pages; `data.json` still carries `data_sources` (built by `generate_dashboard.build_data_sources()`) but nothing renders it, so it is a machine-readable pipeline-health signal only. **There is no right-hand sidebar any more** — 海纜狀態 / 可疑船隻 / 公務科研船 were merged into the tiles: each tile is a `<button data-panel=…>` whose panel (`#panel-cable|suspicious|gov|dark`) slides out below the row on hover (click pins, Esc / outside-click closes; `grid-template-rows: 0fr→1fr` animates the height). The old sidebar ids are unchanged (`#cableStatusSummary` `#cableFaultList` `#suspiciousList` `#suspiciousCount` `#govVesselList` `#govVesselSection`), so the fill logic in app.js didn't move; `#panel-dark` is new (SAR×AIS funnel + link to dark-vessels.html); `#panel-cable` also carries 🧲 海纜接近預警 (`#cableWarnSection`, and `#bsCableWarnSection` in the mobile sheet — `app.js` `loadCableWarnings()` fetches `cable_warnings.json`, `js/cable-warnings.js` renders it) and `#updateInfo` now sits under the map. **The top half runs at 2× the typography floor** — `.today-brief`/`.metrics-row`/`.metric-panels` override `--fs-label/caption/body/title` to 20/22/24/26px (plus `.metric-value` 52px, `.brief-summary` 28px), which cascades into everything that already referenced those tokens. Map chrome (legend, layer panel, Leaflet popups) deliberately keeps the compact defaults so it doesn't swallow the map. The map viewport is height-bounded (`clamp(480px, 100vh-240px, 1200px)` — the tiles moved to `.metrics-rail` on the right so the map gets the vertical space) and the legend renders as a horizontal `.legend-bar` **below** the map instead of the floating overlay other map pages use. Mobile (≤900px) is untouched: brief / tiles / panels / pane heading are `display:none` and the old map-first shell + bottom sheet remain (the unreachable sidebar drawer and its dead CSS were dropped). The AIS 即時統計 / GFW 衛星監測 / AIS 身分變更 / 近期船隻 blocks and the 深度文章 link were **removed to cut information load** — the same numbers live on `statistics.html`, `dark-vessels.html`, `identity-history.html` and the nav "更多" dropdown, and the mobile bottom sheet keeps its own compact 即時統計 tiles. The 12-card bilingual About block moved to `intro.html`; index keeps a one-line `.about-teaser` pointer. | `data.json` |
| `dark-vessels.html` | **灰色地帶儀表板（危機預警資料庫 2.0 灰色地帶切片）** — 本機 FastAPI 儀表板（`localpipe/dashboard`，只綁 127.0.0.1）的靜態版。左＝MapLibre 地圖（Natural Earth 陸地 `data/land_basemap.geojson`、海纜 `taiwan_cables.json`、AIS 船位取自 `data.json` 的 `ais_snapshot.vessels`，依 `critical_mmsi` 與 gov_type 分出中國公務船／critical；SAR 殘餘暗船 14 天；**光學（Sentinel-2）殘餘暗船 14 天**（粉紅點，`opticalFeatures()` 取 `optical_ais_matches.json` 的 `residual_dark`、最新成像日往回 14 天；該檔缺失時此層為空、不影響其他圖層）；事件 Tier 1/2 實線圈、Tier 3 預設關），右＝`.gz-side`：標題列右上「完整報告 →」連到 `sar-ais-match.html`、GZI_T 燈號與走勢、各指標燈號＋90 天走勢、28 天事件日曆、5×5 P/I 矩陣（Tier 1/2／全部）、最新 40 筆事件（點擊飛到位置）、`.ai-summary` footnote。雙語用 `lang-zh-only`/`lang-en-only`＋`isZh()`，`langchange` 重繪右欄。≤900px 疊成單欄。舊版的每日趨勢圖與 `#darkCaveat` 已移除（`ChartsModule.renderDailyChart` 仍保留在 charts.js）。**`gz_dashboard.json` 不是 src/ 產生的**：由本機管線 `localpipe/export_dashboard.py` 讀 Supabase gz_* 表後寫入，ais／data job commit 前執行；Actions 不會更新它。Smoke test: `tests/dark-vessels-smoke.js`。 | `gz_dashboard.json`, `data.json` (ais_snapshot), `optical_ais_matches.json`, `taiwan_cables.json`, `data/land_basemap.geojson` |
| `sar-ais-match.html` | **暗船衛星取證（雷達＋光學）** — 2026-12 改版，取代舊的「SAR 切片依日期」版面；樣式自成一套（`.fx` 範圍內的淡藍底 `--sea #eef5fb`、白卡、粉紅 `--pink #c8306f` 標確認、青 `--teal #0a7f8c` 為主色，標題 Noto Serif TC；與 `css/fx-light.css` 同一組色），站內 header／nav／mobile-nav／i18n 不變。上方感測器切換 **光學 Sentinel-2／雷達 Sentinel-1**（`#optical`／`#sar` hash，預設光學）→ 主視覺：最新成像日的結論標題（N 個無 AIS 偵測點、M 個確認）＋該日峰值最高的確認切片＋KPI（最新日確認、累計確認率、船長範圍）→ 兩感測器並排的漏斗（GFW 未配到 AIS → 扣除固定設施 → 航港局 AIS 重比對後殘餘，讀 `sar_ais_matches.json`／`optical_ais_matches.json` 的 `summary`）→ 取證流程四步（依感測器）→ 依成像日期的 `<details class="day">` 切片卡片（最近 `OPEN_LATEST_DATES`=2 天展開，收合區圖片不下載；判定篩選 全部／有目標／確認／無目標；點卡片開 `<dialog id="zoom">` 放大）→ 光學限定的「雲和尾流」三張示範（固定引用 `optical_chips/2026-12-08_*.jpg`，那三張不可刪）→ 判讀限制、資料來源、`.ai-summary` footnote。兩種紀錄先 `normSar()`／`normOpt()` 統一成同一形狀。SAR 判定 `sarVerdict()` 鏡像 `src/darkship_batch.py` 的 `verdict_key()`（峰值 ≥10×）；光學判定由本機 `localpipe/optical_batch.py` 算好寫在 `verdict` 欄（峰值 ≥5×，另有 `cloud` 雲遮蔽）。**SAR 切片**：`chips/results.json`（repo 根目錄，Pages 外 → github.io 上經 `raw.githubusercontent.com`，本機 `../chips/`）。**光學切片**：`docs/optical_chips/`（900px JPEG ~55KB ＋ 白名單欄位 `results.json`），只由本機管線 darkship job（`optical_batch.py --publish-dir`）寫入並 commit，Actions 不產生。 | `chips/results.json`, `optical_chips/results.json`, `sar_ais_matches.json`, `optical_ais_matches.json` |
| `statistics.html` | **海纜旁的高風險船（新聞式長文頁）** — 2026-12 改版，版面與色彩比照 `sar-ais-match.html`／`identity-history.html` 的 `.fx`（頁內 `<style>`）。斗大標題由資料組成（「11 月，N 艘高風險船曾在海底電纜旁低速停留，停最久的地方在淡水河口外（台北港）」；本期無熱區時退回「N 艘高風險船…M 艘在制裁名單上」）→ 導言（最熱一格的時數／船數／均速、前 5 格佔比）→ 4 個數字（與前一期差異取自 manifest）→ 期別 chips（**預設結束日最新的一期**：月中時是最新的完整週報，同一天結束則月報優先；不滿 7 天的週不算。週報另有 `weekly-report.html`）→ 停在哪裡（0.1° 熱區 Leaflet 地圖 + 前 6 名排行，點擊飛到該格）→ 是什麼船（船種／船籍 Chart.js 長條＋一句話摘要，船籍句以國名合計 412/413/414）→ 這幾週（manifest 裡滿 7 天的週，高風險／critical／海纜旁停留三條折線）→ 怎麼算（四張靜態卡）→ 判讀限制、`.ai-summary` footnote。熱區地名由 `statistics.js` 的 `PLACES` 參考點表（30 km 內最近者，否則顯示座標）產生；英文地名一律寫成介系詞片語（`off …`／`in …`），標題才讀得通。原本的歷史趨勢圖（暗船趨勢與軍演預測／AIS 船隊歷史／SCFI 相關性／每日數據表）已整頁捨棄，不可回歸（`tests/statistics-smoke.js` 守住）。熱區色階與格線幾何走共用的 `js/hotspot-layer.js`，不可自行複製一份。 | `reports/weekly/index.json`、`reports/{weekly,monthly}/<期別>.json` |
| `network-traffic.html` | **網路流量異常監控** — Cloudflare Radar 流量／延遲序列（觀測值 vs 季節基線的 Chart.js 折線圖，異常區間以 severity 色帶標示）＋ 異常事件卡（幅度／時數／穩健 z ＋ 異常前 12h 在海纜旁滯留的船隻表）＋ Cloudflare 已知中斷標註 ＋ 4 步驟偵測方法說明。序列以 `.series-tab` 切換。異常卡的線索行有三種狀態：有商船／公務船（橘色 ⚑）、只有漁船（常態背景）、以及 `correlation_coverage === 'outside_ais_window'` 時顯示「此事件早於 AIS 軌跡保留範圍（14 天），無法比對」——**查不到不等於沒有**，不能都講成「無候選」。**示範模式**：`cf_radar.json` 不存在／無 `timestamps`（token 未設定或管線還沒跑過）時，`buildDemo()` 產生合成序列（含一次注入的模擬海纜中斷）並顯示醒目的 DEMO 橫幅——絕不能讓示範資料被誤認為真實觀測。**縣市色塊地圖**：區域地圖上疊 `tw_counties.geojson` 的 22 縣市多邊形。⚠️ Radar 的台灣 ADM1 只有 4 個分區，所以網速／流量模式下最多只有 4 種顏色（同分區的縣市界會淡化、tooltip 與 popup 標明分區名與「非本縣市單獨量測」）；只有 IODA 的可達性是真正的逐縣市訊號。填色＝所選指標（`countyModes` 切換：網速／流量指數／可達性，**只列出真的有資料的模式**），外框＝該縣市異常狀態（alert 紅／watch 黃），兩者互不干擾。色階用**分位數**切 5 級（六都與離島量級差太大，等距會讓 21 個縣市擠在同一色）；沒有資料一律灰色並在 popup 寫明「資料不足不代表已確認斷網」。popup 可切換趨勢圖到該縣市序列（`series-tab` 會多一個縣市分頁）。**過期資料**：`cf_radar.json` 的 `generated_at` 超過 6 小時（`STALE_HOURS`）時，標題改成「資料已停止更新 N 天，無法判斷目前狀態」、header 顯示「⚠ 已停更」——掃描 workflow 2026-11-29 停用後，頁面拿舊資料寫了三週「目前未見持續性異常」。JS 在 `js/network-traffic.js`；Chart.js 4.4.0 + Leaflet 1.9.4。 | `cf_radar.json`（fallback: 內建示範資料）、`cf_radar_counties.json`、`ioda.json`、`tw_counties.geojson` |
| `identity-history.html` | **AIS 身分偽冒（新聞式長文頁）** — 2026-12 改版，版面與色彩比照 `sar-ais-match.html` 的 `.fx`（頁內 `<style>`）。斗大標題由資料組成（「台灣周邊每 N 艘船，就有 1 艘用的是不存在的身分」，N＝扣掉漁網信標後的船數 ÷ MMSI 不可能存在的船數）→ 導言 → 4 個數字 → 什麼是偽冒（四種手法，靜態）→ 有多少（兩組長條：快照 發射器→漁網信標→船→MMSI 不可能存在；身分變更紀錄 全部→扣信標→實質變更→船號跳動＋佔位值；下排 14 天行為數字取 `suspicious_analysis.summary`）→ 為什麼（四張動機卡，制裁船例子取自 flags 的「身分掩蓋」）→ 現況（Leaflet Dark Gray 地圖三圖層可切換、案例卡、實質變更表）。判讀全在前端純函式：`isBeacon()`（EXCLUSION_RULES 信標規則的展示用超集）、`invalidMmsi()`（非 9 位數或 MID 不在 `MapData.getMidFlag` 表）、`readEvent()` 把每筆變更分成 null（信標）／cosmetic（空白標點、拼音寫法、`MMSI-xxx` 缺名佔位）／`hop`（船號數字不同，疑似一號多船）／`placeholder`（0000000、1234567、IMO 檢查碼錯）／`rename`。**`identity_events.json` 上限 5,000 筆**（2026-12 起漁網信標事件在寫入前就濾掉；之前 96.6% 是信標，只涵蓋最近幾小時）——頁面以紀錄首尾時間寫出實際時數，不可寫成 7 天。所有 AIS 字串一律 `esc()`。 | `data.json`（`ais_snapshot`、`suspicious_analysis`）、`identity_events.json` |
| `ais-animation.html` | AIS track playback animation + gray-zone events, focus narrative, AOI/tripwire, going-dark, export. Nav label "軌跡動畫" points here. | `ais_track_history.json`, `data.json`, `ship_transfers.json`, `identity_events.json` |
| `ship-transfers.html` | STS rendezvous detection results table + map. The `.ai-summary` abstract and the 4 stat tiles (active / suspicious / pair trawling / vessels) were removed to cut information load — the map is the page's subject; `summary` counts still exist in the JSON. | `ship_transfers.json` |
| `vessel.html` | **船舶卷宗（一船一頁）** — `?mmsi=<數字>` 開某艘船的卷宗，沒給 MMSI 是目錄（搜尋船名／MMSI，篩 目前高風險／中國公務船／曾列入／全部，最多列 300 列）。卷宗：資料組成的導言（`leadSentence()`：船籍＋船種當主詞、制裁併進主詞，再取最多三個有數字支撐的子句——海纜低速停留／駛近、身分變更、旁靠、編隊、伴航、離岸徘徊）＋6 個數字 → Leaflet 航跡（斷訊 >6h 不連線）、海纜、海纜 5km 內 <5kn 的點、≥3h 徘徊事件、旁靠、衛星重比對位置 → **逐點距最近海纜**的 Chart.js 折線（距離軸只到 30km；整段都在 30km 外就不畫）→ 評分旗標（中文旗標裡的海纜 slug 以 `prettifyFlag()` 換成名稱）→ 身分（IMO 驗檢查碼，無效的標出）、用過的船名、身分異常明細、同名分身、制裁比對 → 旁靠表與公務船編隊／伴航（對方船名連到它的卷宗）→ SAR／光學重比對與旁靠切片 → `cable_warnings.json` 的預警（＋同機率檔的實測命中率，`CableWarnings.measuredSentence`）／意外入區（只寫事實，`prior_p` 未驗證不顯示） → 引用文字（複製）＋JSON 下載。**時間一律 UTC+8**（兩種語言同一時區，引用才對得起來）。導言點名的海纜只從後端 `cable.cables` 裡挑（`primaryCable()`：低速且最近者）——前端 `taiwan_cables.json` 與評分引擎的 `cable-geo.json` 不是同一份，不限制的話導言會點名一條評分旗標裡沒有的海纜。沒有卷宗的 MMSI 仍顯示 Supabase 航跡與距海纜圖並說明為何沒有卷宗。AIS 字串一律 `esc()`。入口：header nav（身分追蹤與統計分析之間）、mobile 工具表、首頁地圖的可疑船 popup 與船舶資訊卡（`vic.dossier`）、週報逐船表船名、旁靠表船名。Smoke test: `tests/vessel-dossier-smoke.js`。 | `dossiers/<int(MMSI)%13>.json`、`dossiers/index.json`、Supabase `vessel_routes`、`taiwan_cables.json`、`cable_warnings.json` |
| `intro.html` | Project introduction / about page. Hosts the bilingual 12-card About/Methodology sections (`#aboutSection` / `#aboutSectionEn`, moved from index.html) between FAQ and the article grid. | Static |

### Desktop header nav (all data pages + index + blog)
Every app page's header (index, dark-vessels, sar-ais-match, ship-transfers, identity-history, statistics, weekly-report, ais-animation, network-traffic, blog) has the **same flat nav in the same order — no "更多" dropdown**: 灰色地帶監測 / 暗船偵測 / SAR×AIS 比對 / 旁靠偵測 / 身分追蹤 / 船舶卷宗 / 統計分析 / 週報 / 軌跡動畫 / 網路流量 / 深度文章 / 研究報告 / 關於本站, with `class="active"` on the current page. Markup is uniform: `<h1>` → `<nav class="header-nav">` (links only) → `<div class="header-info">` (`#langToggle` + `#dataStatus`). CSS in main.css: ≥1801px one row (nav centered between title and info); 901–1800px two rows (title + info on top, `.header-nav` with `order:3; flex-basis:100%` on its own row); ≤900px `.header-nav` is hidden and the bottom nav (`js/mobile-nav.js`) takes over. The blog reading theme styles the pills via `body.theme-reading .header-nav a` (reading.css). `research-…` and `intro.html` keep their minimal 2-link headers. When adding a page, add its link to the nav on all ten pages in the same position.

## JavaScript Modules (`docs/js/`)

| File | LOC | Responsibility |
|------|-----|----------------|
| `app.js` | ~1,010 | Main controller: init, data loading, freshness indicator, metric panels, suspicious list, gov-vessel list (48h roster — see 公務／科研船 below), cable status. `setupMetricPanels()` wires the tile↔panel hover/pin/Esc interaction (120ms open / 250ms close delays, touch pointers skip hover, one panel open at a time); `renderDarkFunnel()` fills `#panel-dark` from `sar_ais_matching.summary`; `setCardEnabled()` disables a tile whose panel has nothing to show. `updateBriefAndMetrics()` fills the desktop 今日態勢 badge/summary + the 4 metric tiles (海纜 / 可疑 / 公務科研 / SAR 暗船) straight from the loaded payloads — **no "vs. 7-day average" deltas**, the homepage data carries no comparable baseline for those numbers. Situation level: ≥2 unrepaired MODA cable faults → 警戒, exactly 1 (or 0 faults but suspicious vessels present) → 注意, otherwise 一般; the rule is spelled out on the badge's `title`. Re-runs on cable-status arrival, gov-list refresh (FOC filter), the 60s freshness tick and `langchange`; no-ops when `#briefBadge` is absent (mobile/other pages). `updateVesselList()` / `updateIdentitySection()` / `timeAgo()` were removed with the index sections they fed, as were `renderDataSources()` / `sourceStatus()` / `intervalLabel()` with the 資料健康 table. The freshness helpers they shared — `parseTs()`, `formatFreshness()`, `refreshFreshness()` — stay: they still feed `#updateInfo`, the bottom sheet's `#bsUpdateInfo`, 今日態勢's `#briefUpdated` and the header `#dataStatus` stale warning. `setupMobileNavigation()` no longer builds the mobile shell — it **injects index-specific bottom-sheet sections** (route search, layer toggles, `bs*` stats/gov/suspicious) via `window.MobileNav.addSheetSection()` (no-op on desktop where the shell doesn't exist). Entry: `document.addEventListener('DOMContentLoaded', App.init)` |
| `map-data.js` | ~480 | Static lookup tables (MID flag table, vessel colors, fishing hotspots, gov regex, FOC MIDs, region colors, territorial basepoints) + pure helpers (`getMidFlag`, `getGovType`, `govLabel`, `createVesselIcon`, `debounce`, `offsetPolygonNm`, `_decodeNavStatus`). Exports `MapData`. **`MID_FLAG_TABLE` 與 `data/mid_flags.json`（Python 端船籍欄位的正典）由 `tests/test_mid_flags.py` 逐筆同步** — 改任一份必須同步另一份。 |
| `hotspot-layer.js` | ~90 | **徘徊熱區的單一來源**：`HEAT_COLORS` 色階、`quantileScale` 分位切檔、`cellBounds`（0.1° 格以中心展開）、`speedLabel`（均速 null → 「—」，絕不顯示 0）、`plotCells`。`weekly-report.js` 與 `statistics.js` 都用它；Python 端 `src/report_charts.py` 是同一組值（LINE 推送的 PNG），由 `tests/test_report_charts.py::test_heat_palette_matches_frontend` 守住。**分位而非等距**：離島與本島的滯留時數量級差極大（實測單格 258h vs 中位數個位數），等距會把絕大多數格擠進同一色。須在使用它的頁面 script 之前載入。 |
| `statistics.js` | ~600 | `statistics.html` 的全部邏輯：manifest → 期別 chips（`pickDefaultPeriod` 預設結束日最新的一期，事件委派）→ 載入報表 → 資料組成的標題／導言／數字 → 熱區圖層（委派 `HotspotLayer`）與排行（`PLACES` 地名）→ 船種／船籍 Chart.js 長條圖 → 逐週折線。`by_flag` 的鍵是整數樣式字串，**必須自行按 count 排序**（JS 物件會按數值升冪列舉，把後端排序推翻）。 |
| `map-baseline.js` | ~180 | Territorial baseline / 12nm / 24nm rendering. Exports `MapBaselineFactory(map, layers)`. |
| `map-vessels.js` | ~920 | Vessel rendering (cluster + detail), dark/suspicious/gov layers, vessel list panel, info cards, FOC filter, sanctions matching. Dark-vessel popups are enriched with a **definitive SAR×AIS verdict** (`sar_ais_matches.json`), resolved in priority order so no card is ever blank: false-dark AIS identity → **fixed infrastructure** (`infrastructure` per-detection list, wind farm / platform, with `reason` recurrence/mask) → residual dark + maritime zone / outside coverage → an `⏳ updating` fallback when the match file is loaded but the point doesn't key-match. Plus darkship chip forensics verdicts + PNG link (`chips/results.json`, fetched via raw.githubusercontent on Pages — same pattern as vessel routes); lookup keyed on date+lat+lon at 2-decimal precision, popup content bound as a function so late-loading data and language switches show on open. Exports `MapVesselsFactory(map, layers)`. |
| `vessel-dossier.js` | ~840 | `vessel.html` 的全部邏輯。純函式另外匯出供 smoke test：`parseMmsi`（只收 5–9 位數字）、`shardOf`（**與 `src/build_dossiers.shard_of` 同公式 `int(MMSI) % 13`**——MMSI 常以 000 結尾，以末碼分片會讓一片吃掉四成）、`cableLines`／`pointSegKm`／`nearestCable`（等距投影、bbox 外擴 0.5° 預篩）／`distanceSeries`／`withGaps`、`leadSentence`／`primaryCable`／`prettifyFlag`／`imoValid`／`citation`／`filterIndex`／`fmtTime`（UTC+8）。`langchange` 重繪文字區與圖表；地圖只畫一次。 |
| `cable-warnings.js` | ~200 | **海纜接近預警的呈現**（首頁 `#panel-cable` 的 `#cableWarnSection`、行動版 `#bsCableWarnSection`、卷宗頁共用；須在 `app.js`／`vessel-dossier.js` 之前載入）。只列 `commercial`／`gov` 群組（`other` 多是 `00C`、純數字、亂碼、漁網信標；漁船已在可疑船清單），p12 ≥ `HIGH_P`（0.4）醒目、其餘收合（行動版只顯示艘數）。「實測」句一律取自 `validation`（後端出題、24h 後對答案），樣本 < `MIN_OBSERVED`（20）不寫百分比；含回放的日子照實寫（「回放過去 N 天的航跡」）。分檔與群組名必須與 `src/cable_warning.py` 的 `TIER_EDGES`／`TALLY_GROUPS` 一致（smoke test 守住）。AIS 字串一律跳脫。Smoke test: `tests/cable-warnings-smoke.js` |
| `vessel-routes-source.js` | ~75 | **逐船航跡資料來源**，須在 `map-routes.js` 之前載入。`VesselRouteSource.load(mmsi)` 依序試 Supabase `vessel_routes` → 舊 `vessel-data` 分支 raw URL，永不 reject（回 null 讓呼叫端退回軌跡檔萃取）。Supabase URL 與 anon key 寫死在此檔——唯一需要改的地方就是這裡。 |
| `map-routes.js` | ~330 | Route loading（委派 `VesselRouteSource`，再 fallback 到 history）, polyline rendering, track info panel, map snapshot. Exports `MapRoutesFactory(map, layers)`. |
| `map-cables.js` | ~140 | Submarine cable GeoJSON layer + MODA fault status. Exports `MapCablesFactory(map, layers)`. |
| `map-bathymetry.js` | ~200 | Seascape seabed depth layer (openwatersio/seascape, tiles CC BY 4.0 © Open Water Software, LLC). Seascape serves **Terrarium-encoded raster DEM tiles** (depth per pixel, not pre-shaded imagery), so a custom `L.GridLayer` decodes each 512px tile on a canvas and applies a depth color-relief with a deliberate color break at **200 m** (shelf edge — same contour as scoring criterion 3). Tile URL template / zoom range / attribution are read from the TileJSON (`tiles.openwaters.io/seascape/raster.json`) at runtime, nothing hardcoded; renders in a dedicated `bathymetry` pane (z 250, between basemap and overlays); CC BY attribution control appears only while the layer is on. Off by default, lazy-loaded on first toggle. Vector contour tiles (MVT) exist upstream but would need a vector-tile plugin — not wired. Exports `MapBathymetryFactory(map, layers)`. |
| `map.js` | ~190 | Core: Leaflet init, layer groups, factory instantiation, public `MapModule` API (delegates to sub-modules). **HTML script order: map-data → map-baseline → map-vessels → map-routes → map-cables → map-bathymetry → map.js** (all `defer`). Regression gate: `node tests/map-integration.js` (jsdom + real Leaflet). |
| `charts.js` | ~250 | Chart.js: daily/trend/pie charts, overlay cards, zone counts. Exports `ChartsModule`. `displayGfwStats` / `updateAisStats` / `renderSparkline` were dropped when the index GFW + AIS-stats sidebar sections were removed (nothing else called them). |
| `i18n.js` | ~490 | Translation dict + auto-detect + toggle. Keys: `namespace.key` (e.g., `nav.grayzone`, `ob.t1`). `localStorage('lang')`. Fires `langchange` CustomEvent. |
| `network-traffic.js` | ~1180 | `network-traffic.html` 的全部邏輯：載入 `cf_radar.json`／退回示範資料、序列切換、Chart.js 折線圖 + `anomalyBands` 自訂 plugin（把異常區間畫成底色帶）、異常事件卡與候選船隻表、Cloudflare 中斷標註。縣市色塊：`countyViews()` 以 ISO 把 Cloudflare 縣市指標與 IODA 縣市可達性 join 到 `tw_counties.geojson` 的多邊形上，`buildCountyScale()` 算分位色階（各縣市單位不一致時改成只用異常狀態上色），`renderCountyLayer()` 在四個觀測點標記**之前**加入圖層——Leaflet 同一個 pane 按加入順序疊放，標記必須留在色塊之上才點得到。`seriesIndexForTime()` 讓逐時的異常 onset 對得上 3 小時一格的縣市縮圖序列（超出序列範圍仍回 -1，夾到 0 會畫出假的異常帶）。**異常與基線都是後端算好的，這裡只負責呈現**——唯一的例外是示範模式的合成序列（含 `buildDemoCounties()`，只在 Cloudflare 與 IODA 縣市資料都沒有時才用）。語言切換時重繪（示範資料的標籤是中英文字串，會整份重建）。 |
| `mobile-nav.js` | ~160 | **Single shared mobile shell for ALL pages incl. index**: bottom nav (5 tabs = 4 direct links 監測／暗船／統計／動畫 + the 工具 sheet), bottom sheet + overlay + drag-to-dismiss. Every remaining page lives in the sheet's `TOOL_PAGES` nav grid and appears in **exactly one** entry point — the old 動畫 popover both duplicated its own tab (動畫 → 軌跡動畫) and had swallowed the tool pages, so 工具 opened an empty sheet on every page but index. Under `/en/` only `blog`/`intro`/`research-…` are mirrored, so the other hrefs are prefixed `../` (`url()`) instead of 404ing. Bails out at `window.innerWidth > 900`. Exposes `window.MobileNav = { sheet, closeAll, addSheetSection(html) }`; injected sections land **above** the nav grid so a page's own controls stay on top. Must load **before** `app.js` on index. Regression gate: `node tests/mobile-nav-smoke.js` (jsdom). |

## CSS (`docs/css/main.css`)

### 淡藍「取證報告」主題（`css/fx-light.css`）
sar-ais-match / ship-transfers / identity-history / statistics / weekly-report / ais-animation 在 `</head>` 前載入 `css/fx-light.css`（**必須在頁內 `<style>` 之後**，才蓋得過頁面自訂的深色）並在 `<body class="fx-light">`。它在 body 上重新定義 main.css 的設計變數（`--bg-primary` 淡藍 `#eef5fb`、`--bg-card` 白、`--text-primary` `#10283a`、`--accent-cyan` 改深青 `#0a7f8c`、severity／behavior 色階加深以在白底可讀），元件不用逐一改；標題改 Noto Serif TC（各頁字型連結已加 `Noto+Serif+TC:wght@700;900`）。**Leaflet 底圖刻意維持 Dark Gray**：船舶圖示（白色海警、霓虹綠漁船）是為深底設計的，換淺色底圖會看不見。**新聞週刊式開頭** `.story`（同檔下半部的 Editorial story block）：週報與旁靠偵測頁在資料區之前先放大字結論 → 導言 → 4 個關鍵數字 → 說明段落。週報由 `js/weekly-story.js` 監聽 `weekly-report.js` 的 `weeklyreport` 事件（同一份報表 JSON、含 manifest 算與前一期差異）產生；旁靠由 `js/sts-story.js` 自行讀 `ship_transfers.json`，「為什麼／怎麼做／成果在哪」三欄是靜態雙語文字（判定門檻改了要同步改這裡）。所有句子由數字組成，欄位缺漏就省略整句。頁內寫死給深底用的 Chart.js 顏色（ship-transfers 每日統計、`statistics.js` 船種長條）已改成淺底色值。其他頁面（index、dark-vessels、network-traffic、blog）仍是原本的深色主題。

### Design System
```css
--bg-primary: #0a0f1c;   --accent-cyan: #00f5ff;
--bg-secondary: #141e32; --accent-orange: #ff6b35;
--bg-card: rgba(25,35,60,0.95); --accent-red: #ff3366;
--text-primary: #e8eef7; --accent-green: #00ff88;
--text-secondary: #8aa4c8; --accent-yellow: #ffd700;
```

### 本頁重點 (`.ai-summary`) on data pages
On the data pages (statistics, weekly-report, identity-history, sar-ais-match, dark-vessels, network-traffic) the GEO abstract sits **at the bottom of the content** and carries `data-placement="footnote"`, which main.css renders muted (no card/cyan border, secondary-colour text) — the interactive map / data is each page's subject, the abstract is for answer engines. Articles (`blog-*.html`) keep the default prominent abstract at the top. Use the attribute, not an extra class: `generate_i18n_pages.py` matches the literal `class="ai-summary"`.

### Typography floor (desktop)
`:root` carries `--fs-label: 10px` (micro labels) / `--fs-caption: 11px` / `--fs-body: 12px` (lists, table cells, popups) / `--fs-title: 13px` (section & panel titles). **Nothing may go below 10px** — the old 6–9px sidebar/legend/popup sizes were raised to these tokens; new UI text should reference the tokens, not raw px. The ≤900px mobile block keeps its own 12px+ sizes; the `@media (min-width: 901px)` "desktop readability" block now only bumps numeric *values* (stat numbers), not labels. Desktop sidebar rail is 320px (`.app-container` grid).

### Vessel Type Colors
`fishing: #00ff88` `cargo: #00f5ff` `tanker: #ff6b35` `lng: #f0e130` `coastguard: #ffffff` `msa: #4d9fff` `rescue: #ff9500` `research: #c77dff` `other: #ff3366` `unknown: #888`

China gov / special-interest vessels are marked with a **persistent white circle** (`displayGovVessels` → dedicated `layers.govVessels`, mirroring the high-risk `suspiciousVessels` layer so they survive zoom/pan/cluster — single ships stay visible). Category is shown via the colored triangle icon + popup badge + clickable legend entry: 海警 coastguard (white 🛡️), 海巡 msa (blue ⚓), 海救 rescue (orange 🛟), 科研/情報 research (purple 🔬). `map.js` resolves the category via `getGovType(v)` (exported; backend `gov_type` / `type_name`, falling back to `GOV_REGEX`); `locateVesselType` shows a per-category list panel. The gov layer follows the `vessels` layer toggle. Keep `GOV_REGEX` in sync with `classify_gov_vessel()` in `src/fetch_ais_data.py`.

The index homepage has a dedicated **公務／科研船追蹤** section (`#govVesselSection` sidebar + `#bsGovList` bottom sheet), filled by `updateGovVesselList()` (app.js). It renders a **48-hour roster**, not just the live snapshot: `buildGovRoster()` merges the gov vessels in `rawVesselList` (marked `live`) with `data.gov_vessels_recent.vessels` (built by `generate_dashboard.build_gov_recent()`), deduping by MMSI so the snapshot position wins. A vessel that has stopped broadcasting keeps its row with a dimmed `.is-stale` style and a `{age} 前` label, and clicks route to `focusSuspicious(lat, lon)` instead of `focusVessel(mmsi)` — it has no marker on the map. Metric tile 3 counts the roster and appends `N 艘已停播`. **Why**: the old snapshot-only list made a vessel vanish the moment it went dark — on 2026-08-21 23:14 UTC 向陽紅03 and its two escorting CCG cutters stopped broadcasting together and the homepage showed no trace of it the next morning. Above the list, `formationBannerHtml()` renders up to 3 in-progress `gov_formations.active_formations` (`.gov-formation`, `.sev-high` for escorted survey). Scanning the full snapshot rather than the rendered markers also keeps gov vessels listed when the map is zoomed out into cluster mode (single ships are otherwise invisible). The `lng`/LNG-Gas special marking (glow, badge, legend, list panel) was **removed**; the `VESSEL_COLORS.lng` constant remains but is unused.

### Responsive Breakpoints
- `@media (max-width: 900px)` — Main mobile threshold (sidebar → drawer, bottom sheet appears)
- `@media (max-width: 600px)` — Small screen adjustments
- `@media (max-width: 400px)` — Very small screens

### z-index Stack
```
9999  onboarding overlay
1500  mobile bottom nav
1400  bottom sheet
1000  route search, map overlays
```

### Mobile Design
- Bottom nav: 5 tabs (Monitor, Dark, Stats, Anim, Tools) — the first four are plain links, Tools opens the sheet
- Bottom sheet: drag-up panel with vessel stats + suspicious list (the desktop metric panels are hidden on mobile)
- `env(safe-area-inset-bottom)` for notched devices

## Key Patterns

### Vessel Marker
MarineTraffic-style triangle SVG with notch. Size/rotation from heading. Created by `createVesselIcon(color, isSuspicious, heading)` in `map.js`.

### Data Loading (app.js)
```
App.init() → MapModule.init('map') → setupMobileNavigation()
           → loadData() → fetch('data.json')
                        → MapModule.renderVesselsForZoom()
                        → displaySuspiciousVessels()
                        → updateIdentitySection()
```

### i18n Usage
```html
<span data-i18n="nav.grayzone">灰色地帶監測</span>
<input data-i18n-placeholder="bs.route_search">
```
```javascript
i18n.t('app.mmsi')        // simple
i18n.t('idx.ago_h', 24)   // {0} replacement
```

### English mode on app pages
- Language check: `i18n.getLang() === 'en'` — there is **no** `i18n.lang` property (that typo kept cable/baseline popups and all ship-transfer badges Chinese until 2026-10).
- Pipeline text with an English twin: vessel risk flags → `i18n.flagsOf(v)` (`flags_en`); cable faults → `description_en` / `alt_route_en` / `name_en` in `cable_status.json` (`fetch_cable_status.add_english_fields`, pattern + place-name table; an untranslatable fault leaves `description_en` empty and the UI falls back to Chinese).
- Known gaps (2026-10 review): the two animation pages, weekly-report port names, `document.title`, Chinese chips on root blog pages, `reports/index.html`, and lists rendered once on load that don't re-render on `langchange`.

### Bilingual evergreen articles + `/en/` mirror
`blog-*.html` explainer/pillar/glossary pages carry both languages inline
(`lang-zh-only` / `lang-en-only` + `data-i18n`) and toggle client-side. Their
English URLs under `docs/en/` are **generated** by `src/generate_i18n_pages.py`
(do not hand-edit `docs/en/*.html`). Each article has Article/Breadcrumb/FAQ
JSON-LD (+`mainEntityOfPage`/`speakable`), a visible `.ai-summary` abstract, and
a shared bilingual `.topic-cluster` footer (CSS in `main.css`) inserted before
`<footer>`. Adding an article → see `src/CLAUDE.md` (`generate_i18n_pages.py`).

### Onboarding Tour
- 5-card carousel, first visit only
- `localStorage('onboarding-seen')` tracks completion
- Inline IIFE in `index.html` after app.js
- CSS: `.onboarding-overlay`, `.onboarding-card`
- Responds to `langchange` event for live language switch

### Animation Pages
Animation page logic lives in the external script `js/ais-animation.js` (~2,100 lines), loaded with `defer` after `i18n.js`. The separate 大陸漁船 page (`cn-fishing-animation.html` + its JS) was **removed 2026-12** — ais-animation's own 大陸漁船 vessel filter covers it. It creates its own Leaflet map + playback controls and bootstraps on `DOMContentLoaded`. Regression gate: `node tests/animation-smoke.js` (jsdom + real Leaflet).

## Data Files in docs/

| File | Description | Updated By |
|------|-------------|------------|
| `data.json` | Main consolidated dataset (AIS snapshot + suspicious analysis + dark vessels + predictions) | `generate_dashboard.py` |
| `ais_history.json` | 90-day AIS snapshots (max 1,080 entries) | `fetch_ais_data.py` |
| `ais_track_history.json` | Tier-1: 14-day CN fishing + suspicious tracks (analysis + route lookups) | `fetch_ais_data.py` |
| `ais_track_animation.json` | 7-day subset of tier-1 for the animation pages (fetched first; tier-1 is the fallback). Animation range buttons: 1/3/7 days, default 7. | `fetch_ais_data.py` |
| `ais_track_commercial.json` | Tier-2: 28-day cargo/tanker/LNG tracks | `fetch_ais_data.py` |
| `identity_events.json` | AIS identity change events (max 5,000) | `fetch_ais_data.py` |
| `weekly_dark_vessels.json` | 90-day SAR detections for animation | `fetch_weekly_dark_vessels.py` |
| `ship_transfers.json` | STS rendezvous events | `detect_ship_transfers.py` |
| `sar_ais_matches.json` | SAR×AIS re-match results (summary, rematched/residual/infra lists, density grid, zone series) — copied from `data/` by `generate_dashboard.py` | `match_sar_ais.py` |
| `sar_chip_worklist.json` | Chip-retrieval worklist: east/southwest residual dark × Sentinel-1 coverage, with per-target acquisition time + ready-made `fetch_sar_chip.py` command — copied from `data/` by `generate_dashboard.py`; no longer rendered on any page (sar-ais-match.html became the chip report); still consumed by `darkship-cron.yml` | `build_chip_worklist.py` |
| `cf_radar_counties.json` | **Radar ADM1 分區級**指標：`adm1_groups`（4 個分區：臺北／高雄／福建＝金門馬祖／臺灣省）的 `metric_id`／單位／最新值／相對基線／異常事件 ＋ 3 小時一格、7 天的縮圖序列 ＋ `speed_test`（Speed Test 實測中位數；與 IQI 指數是兩種量測，只做顯示、不進色階），外加展開後的 `counties`（22 筆，每筆帶 `is_group_value` 與所屬分區標籤 —— **不是**該縣市單獨量測）。沒有資料的縣市也在裡面（`status: unavailable`、`level: unknown`）。**選配**——需要 Cloudflare token，且不保證每個縣市都有樣本；缺這個檔時地圖退回用 `ioda.json` 的 `counties` | `fetch_radar_counties.py` |
| `tw_counties.geojson` | 22 縣市界（geoBoundaries CC BY 4.0，81KB）。**committed static asset**，不由 CI 產生 | `build_tw_counties.py`（一次性）|
| `cf_radar.json` | Cloudflare Radar 流量／延遲時間序列（最近 14 天）+ 季節基線 + 異常事件（含關聯船隻）+ 中斷標註。`data.json` 內的 `network_anomalies` 已剝掉原始陣列，畫圖要用這個檔。**由 `cloudflare-radar.yml` 每 2 小時直接寫入並提交（唯一提交的一份，`data/cf_radar.json` 已 gitignore）** | `fetch_cloudflare_radar.py` |
| `cable_status.json` | Submarine cable status | Manual |
| `taiwan_cables.json` | Cable route GeoJSON. Feature `properties`: `slug` (fault-match key, must stay in sync with `fetch_cable_status.py` `CABLE_NAME_TO_SLUG`), `color` (hex, no `#`), plus optional metadata rendered in the map popup: `name`, `status`, `cable_type`, `length`, `rfs`, `owners`, `tw_landings`, `cn_landings`. Planned cables (`status` 規劃中) render dashed. | Manual |
| Supabase `vessel_routes`（PostgREST） | Per-vessel routes (30,000+)，一列一艘船，`track` 存 jsonb。**不在 docs/ 也不在 main** — 30k 檔曾讓 repo 膨脹到 200MB+、Pages 部署逾時。前端一律經 `js/vessel-routes-source.js` 以 MMSI 點查（單次 ~10-50KB），查不到才退回舊的 `vessel-data` 分支 raw URL，再退回從 `ais_track_history.json` 現場萃取。anon key 只讀（RLS select-only），可安全寫在靜態頁裡 | `extract_all_routes.py` → `supabase_store.py` |
| `cn_gov_vessel_tracks.png` | Combined 14-day track map of China gov / special-interest vessels (海警/海巡/海救/科研), colored by sub-category | `plot_gov_vessel_tracks.py` |
| `reports/<date>.{html,json}` + `reports/index.html` | Daily bilingual report page + machine-readable summary. Carries the SAR×AIS 比對成效 funnel and the SAR 取證影像 gallery (verdict badges from `darkship_batch.verdict_key()`); wide tables live in `.rp-table-wrap` (`overflow-x:auto`) so the page never scrolls sideways on mobile | `generate_report.py` |
| `reports/weekly/<YYYY-Www>.{json,csv}` + `reports/monthly/<YYYY-MM>.{json,csv}` | 高風險船週/月彙整（逐船：船種/船籍/出入港/海上時間/海纜滯留時數與均速 + 0.1° 徘徊熱區 + 摘要）。CSV 是 utf-8-sig（Excel 直開）。**子目錄刻意避開 `generate_report.py` 的日報 index glob（非遞迴 `*.json`）** — 別把週/月檔移到 `reports/` 根層 | `aggregate_highrisk.py` |
| `reports/chips/*.jpg` | 520px/q72 thumbnails of the featured SAR chips — the 1.5MB originals stay out of the Pages artifact, so `<img onerror>` falls back to `raw.githubusercontent.com/.../main/chips/*.png`. Rotated out after 14 days by mtime | `generate_report.py` |
