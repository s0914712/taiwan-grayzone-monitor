/**
 * Smoke test — 統計分析頁（docs/statistics.html + js/statistics.js）
 * 新聞式長文頁：資料組成的斗大標題 → 熱區地圖與排行 → 船種／船籍長條圖 → 逐週折線。
 * 舊的暗船趨勢／軍演預測／SCFI 圖表全部移除。驗證：期別 chips（預設結束日最新的一期）→
 * 標題與熱區地名 → 熱區圖層 → 長條圖 → 逐週折線 → 無熱區與空狀態，
 * 並守住「舊內容不得回歸」與「熱區色階走共用模組」。
 */
const vm = require('vm');
const fs = require('fs');
const path = require('path');
const assert = require('assert');

const DOCS = path.join(__dirname, '..', 'docs');
const html = fs.readFileSync(path.join(DOCS, 'statistics.html'), 'utf8');
const source = fs.readFileSync(path.join(DOCS, 'js', 'statistics.js'), 'utf8');
const hotspotLayer = fs.readFileSync(path.join(DOCS, 'js', 'hotspot-layer.js'), 'utf8');

const MANIFEST = {
    weekly: [{ week: '2026-W36', start: '2026-08-31', end: '2026-09-06',
               days_covered: 7, unique_highrisk: 757, critical: 757, cable_loiter_vessels: 568 },
             { week: '2026-W35', start: '2026-08-24', end: '2026-08-30',
               days_covered: 1, unique_highrisk: 400 }],
    monthly: [{ month: '2026-08', start: '2026-08-01', end: '2026-08-31',
                days_covered: 2, unique_highrisk: 510 }],
};
const REPORT = {
    week: '2026-W35', start: '2026-08-24', end: '2026-08-30',
    days_covered: 1, generated_at: '2026-08-31T00:05:00+00:00',
    summary: {
        unique_highrisk: 400, critical: 120, cable_loiter_vessels: 303,
        sanctioned_vessels: 10, non_top10_flag_vessels: 40,
        by_type: { cargo: 179, fishing: 134, wing_in_ground: 1 },
        // 整數樣式鍵：JS 物件按數值升冪列舉，前端必須自己按 count 排序
        by_flag: {
            '100': { en: 'Unknown', zh: '未知', count: 3 },
            '412': { en: 'China', zh: '中國', count: 145 },
            '538': { en: 'Marshall Islands', zh: '馬紹爾群島', count: 15 },
        },
    },
    hotspots: [
        { lat: 24.4, lon: 118.4, events: 17, vessels: 16, loiter_hours: 258.2, avg_speed_kn: 0.5 },
        { lat: 23.0, lon: 120.2, events: 3, vessels: 4, loiter_hours: 81.8, avg_speed_kn: null },
    ],
};
const CABLES = { type: 'FeatureCollection', features: [] };

function makeEnv(manifest, opts) {
    opts = opts || {};
    const elements = {};
    const listeners = {};
    const domReady = [];
    const state = { rects: [], charts: [] };

    function element(id) {
        if (!elements[id]) {
            elements[id] = {
                id, textContent: '', innerHTML: '', style: {}, dataset: {},
                checked: true,
                getContext: () => ({}),
                addEventListener: (n, fn) => { (listeners[id] = listeners[id] || {})[n] = fn; },
            };
        }
        return elements[id];
    }
    function querySelectorAll(sel) {
        const out = [];
        if (sel === '.period-chip') {
            ['periodListWeekly', 'periodListMonthly'].forEach((id) => {
                const re = /data-kind="([^"]+)" data-label="([^"]+)"/g;
                let m;
                while ((m = re.exec(element(id).innerHTML))) {
                    out.push({ dataset: { kind: m[1], label: m[2] }, addEventListener: () => {} });
                }
            });
        }
        return out;
    }
    const layerGroup = () => ({
        _items: [], addTo() { return this; },
        clearLayers() { this._items.length = 0; },
    });
    const map = {
        fitBounds() { return this; }, addLayer() { return this; },
        removeLayer() { return this; },
    };
    const L = {
        map: () => map,
        tileLayer: () => ({ addTo: () => ({}) }),
        layerGroup: () => layerGroup(),
        latLngBounds: (pts) => ({ pts, pad: () => ({ pts }) }),
        rectangle: (bounds, style) => ({
            bounds, style, popup: '',
            bindPopup(c) { this.popup = c; return this; },
            addTo(g) { g._items.push(this); state.rects.push(this); return this; },
        }),
        geoJSON: () => ({ addTo: () => ({}) }),
    };
    function Chart(ctx, cfg) { this.cfg = cfg; state.charts.push(cfg); }
    Chart.prototype.destroy = function () {};

    const ctx = {
        console, Math, Date, Set, JSON, Promise, setTimeout, Array, Object, String,
        L, Chart,
        window: { addEventListener: (n, fn) => { (listeners.__win = listeners.__win || {})[n] = fn; } },
        i18n: { getLang: () => opts.lang || 'zh' },
        document: {
            getElementById: element, querySelectorAll,
            addEventListener: (n, fn) => { if (n === 'DOMContentLoaded') domReady.push(fn); },
        },
        fetch: async (url) => {
            if (url.startsWith('reports/weekly/index.json')) return { ok: true, json: async () => manifest };
            if (url.startsWith('taiwan_cables.json')) return { ok: true, json: async () => CABLES };
            if (/^reports\/(weekly|monthly)\//.test(url)) return { ok: true, json: async () => (opts.report || REPORT) };
            return { ok: false, status: 404, json: async () => ({}) };
        },
    };
    vm.createContext(ctx);
    vm.runInContext(hotspotLayer, ctx);
    vm.runInContext(source, ctx);
    return { ctx, elements, listeners, domReady, state };
}

const tick = () => new Promise((r) => setTimeout(r, 0));

(async () => {
    // ── 頁面契約 ────────────────────────────────────────────────────────
    ['id="map"', 'id="periodListWeekly"', 'id="periodListMonthly"',
     'id="typeChart"', 'id="flagChart"', 'id="weeksChart"', 'id="pendingNotice"',
     'id="heroTitle"', 'id="heroDek"', 'id="kpis"', 'id="hotList"',
     'id="reportBody"', 'id="coverageNote"', 'id="lyrHotspots"',
     'id="lyrCables"'].forEach((id) => {
        assert(html.includes(id), `page must carry ${id}`);
    });
    assert(html.includes('js/hotspot-layer.js'), 'shared hotspot module loaded');
    assert(html.indexOf('js/hotspot-layer.js') < html.indexOf('js/statistics.js'),
        'hotspot-layer.js must load before statistics.js');
    assert(html.includes('leaflet@1.9.4') && html.includes('chart.umd'),
        'Leaflet + Chart.js runtimes loaded');
    assert(!html.includes('cartocdn'), 'CARTO tiles need an API key — must not be used');

    // 舊內容不得回歸
    ['trendChart', 'aisHistoryChart', 'aisSuspiciousChart', 'aisTypeChart',
     'scfiVesselChart', 'scfiLagChart', 'dailyTableBody', 'predictionLevel',
     'js/charts.js'].forEach((gone) => {
        assert(!html.includes(gone), `old statistics content must stay removed: ${gone}`);
    });

    // ── 正常路徑 ────────────────────────────────────────────────────────
    const env = makeEnv(MANIFEST);
    env.domReady.forEach((fn) => fn());
    await tick(); await tick(); await tick();
    const el = env.elements;

    assert(el.periodListWeekly.innerHTML.includes('2026-W35'), 'weekly chip rendered');
    assert(el.periodListMonthly.innerHTML.includes('2026-08'), 'monthly chip rendered');
    // 預設＝結束日最新的一期：滿 7 天的 W36（09-06 結束）比 8 月月報新
    assert(el.periodListWeekly.innerHTML.includes('aria-pressed="true" data-kind="weekly" data-label="2026-W36"'),
        'newest full week auto-selected');
    assert(!el.periodListMonthly.innerHTML.includes('active'), 'only one period active');

    // 月報結束日不早於最新完整週 → 月報優先；不滿 7 天的週不搶預設
    const monthEnv = makeEnv({
        weekly: [{ week: '2026-W36', start: '2026-08-31', end: '2026-09-06', days_covered: 2 },
                 { week: '2026-W35', start: '2026-08-24', end: '2026-08-30', days_covered: 7 }],
        monthly: [{ month: '2026-08', start: '2026-08-01', end: '2026-08-31', days_covered: 31 }],
    });
    monthEnv.domReady.forEach((fn) => fn());
    await tick(); await tick(); await tick();
    assert(monthEnv.elements.periodListMonthly.innerHTML.includes('active'),
        'monthly report wins when it ends no earlier than the newest full week');
    assert(!monthEnv.elements.periodListWeekly.innerHTML.includes('active'),
        'partial week does not take the default');

    // 斗大標題由數字與熱區地名組成
    assert(el.heroTitle.textContent.includes('303'), 'headline carries cable-loiter vessel count');
    assert(el.heroTitle.textContent.includes('金門料羅灣'),
        'headline names the longest-stay hotspot by place, not coordinates');
    assert(el.heroDek.textContent.includes('258.2'), 'dek carries the top cell hours');
    assert(el.kpis.innerHTML.includes('>400<') && el.kpis.innerHTML.includes('>10<'),
        'KPIs come from the selected report');
    assert(el.hotList.innerHTML.includes('金門料羅灣') && el.hotList.innerHTML.includes('data-lat="24.4"'),
        'hotspot ranking lists places with map targets');
    // 23.0,120.2 在安平外；均速 null 的排行也不能寫 0 kn
    assert(el.hotList.innerHTML.includes('台南安平外'), 'second hotspot gets its place name');

    assert.strictEqual(env.state.rects.length, 2, 'both hotspot cells drawn');
    assert(env.state.rects[0].popup.includes('258.2'), 'hotspot popup carries loiter hours');
    // 均速 null 顯示破折號，不能顯示 0（顯示 0 是謊報靜止）
    assert(env.state.rects[1].popup.includes('—'), 'null avg speed renders as a dash');
    assert(!env.state.rects[1].popup.includes('0 kn'), 'null avg speed must not render as 0');
    assert(env.state.rects[0].style.fillColor !== env.state.rects[1].style.fillColor,
        'colour scale separates high and low loiter hours');

    assert.strictEqual(env.state.charts.length, 3, 'type + flag + weekly trend charts built');
    const weeks = env.state.charts[2];
    assert.strictEqual(weeks.type, 'line', 'weekly trend is a line chart');
    assert.deepStrictEqual(weeks.data.labels, ['第 36 週'],
        'weekly trend only plots weeks with a full 7 days of data');
    assert(el.flagText.innerHTML.includes('中國船籍 145') && el.flagText.innerHTML.includes('40 艘掛權宜'),
        'flag sentence names the leading country and the flag-of-convenience count');
    const typeLabels = env.state.charts[0].data.labels;
    assert.strictEqual(typeLabels[0], '貨輪', 'vessel types sorted by count desc');
    assert(typeLabels.includes('wing_in_ground'),
        'unmapped vessel type keeps its raw name instead of a duplicate 不明');
    const flagLabels = env.state.charts[1].data.labels;
    assert(flagLabels[0].includes('412'),
        'flag chart sorted by vessel count, not by numeric MID key order');

    assert(el.coverageNote.textContent.includes('1'), 'partial-coverage warning shown');
    assert.notStrictEqual(el.coverageNote.style.display, 'none', 'partial-coverage warning visible');
    assert(el.updateInfo.textContent.includes('2026-08-24'), 'period range shown');
    assert.strictEqual(el.pendingNotice.style.display, 'none', 'pending hidden when data exists');

    // 語言切換重繪
    env.listeners.__win.langchange();
    assert(el.periodListWeekly.innerHTML.includes('2026-W35'), 'chips survive langchange');

    // ── 本期無熱區：標題改用制裁數，排行顯示空狀態 ─────────────────────
    const noHot = makeEnv(MANIFEST, { report: Object.assign({}, REPORT, { hotspots: [] }) });
    noHot.domReady.forEach((fn) => fn());
    await tick(); await tick(); await tick();
    assert(noHot.elements.heroTitle.textContent.includes('制裁'),
        'without hotspots the headline falls back to the sanctions count');
    assert(noHot.elements.heroDek.textContent.includes('沒有形成'),
        'dek says no hotspot formed instead of inventing one');
    assert.strictEqual(noHot.state.rects.length, 0, 'no cells drawn');

    // ── 空 manifest ─────────────────────────────────────────────────────
    const empty = makeEnv({ weekly: [], monthly: [] });
    empty.domReady.forEach((fn) => fn());
    await tick(); await tick();
    assert.strictEqual(empty.elements.reportBody.style.display, 'none',
        'report body hidden when nothing generated yet');
    assert.strictEqual(empty.elements.pendingNotice.style.display, '',
        'pending notice shown when nothing generated yet');

    // ── 英文模式 ────────────────────────────────────────────────────────
    const en = makeEnv(MANIFEST, { lang: 'en' });
    en.domReady.forEach((fn) => fn());
    await tick(); await tick(); await tick();
    assert(en.state.charts[0].data.labels[0] === 'Cargo', 'types render in English');
    assert(en.state.charts[1].data.labels[0].includes('China'), 'flags render in English');
    assert(en.elements.heroTitle.textContent.includes('Liaoluo Bay'), 'headline place renders in English');
    assert(!/[\u4e00-\u9fff]/.test(en.elements.heroTitle.textContent + en.elements.heroDek.textContent),
        'no Chinese leaks into the English headline or dek');

    console.log('✅ statistics page smoke test passed — headline, hotspots, type/flag/weekly charts, empty states');
})().catch((err) => { console.error(err); process.exitCode = 1; });
