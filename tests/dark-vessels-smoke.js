/**
 * Dark-vessel page smoke test — charts.js daily ratio chart, and the
 * gray-zone dashboard helpers inlined in docs/dark-vessels.html (data comes
 * from docs/gz_dashboard.json, exported by the local pipeline).
 *
 * Usage: node tests/dark-vessels-smoke.js  (run from repo root)
 */
const vm = require('vm');
const fs = require('fs');
const path = require('path');
const assert = require('assert');

const ROOT = path.join(__dirname, '..');

// ── 1. ChartsModule.renderDailyChart ─────────────────────────────────────
let lastChart = null;
function makeCtx(lang) {
    const ctx = {
        console, Math, Date, Set, Map, JSON, RegExp, Promise, Number, Array, Object, String,
        setTimeout, clearTimeout, setInterval, clearInterval,
        window: { addEventListener: () => {} },
        navigator: {},
        document: {
            getElementById: (id) => ({
                id, style: {}, innerHTML: '', textContent: '',
                getContext: () => ({}), removeAttribute: () => {},
            }),
            addEventListener: () => {},
            createElement: () => ({ style: {} }),
        },
        fetch: () => new Promise(() => {}),
        i18n: { t: (k) => k, getLang: () => (lang || 'zh') },
        Chart: function (c, cfg) { lastChart = cfg; this.destroy = () => {}; },
    };
    ctx.globalThis = ctx;
    return vm.createContext(ctx);
}

const chartsCtx = makeCtx('zh');
vm.runInContext(
    fs.readFileSync(path.join(ROOT, 'docs/js/charts.js'), 'utf8')
    + '\n;globalThis.__cap = ChartsModule;', chartsCtx, { filename: 'charts.js' });
const ChartsModule = chartsCtx.__cap;

// 有分母 → 總偵測數長條 + 暗船長條 + 比例折線（右軸）
ChartsModule.renderDailyChart('dailyChart',
    { '2026-09-08': 25, '2026-09-09': 50 },
    { '2026-09-08': 100, '2026-09-09': 100, '2026-09-10': 40 });
assert.strictEqual(lastChart.data.datasets.length, 3, 'three datasets with totals');
const ratioSet = lastChart.data.datasets.find(d => d.type === 'line');
assert.deepStrictEqual(ratioSet.data, [25, 50, 0], 'ratio in percent, zero-dark day kept');
assert.deepStrictEqual(lastChart.data.labels, ['09-08', '09-09', '09-10'],
    'labels union both series — a day with detections but no dark vessels still shows');
assert.strictEqual(lastChart.options.scales.y1.display, true, 'ratio axis shown');
assert.strictEqual(ratioSet.spanGaps, true, 'no-pass days must not be drawn as a fake drop');

// 無分母 → 退回單一長條圖，不得畫出無意義的比例軸
lastChart = null;
ChartsModule.renderDailyChart('dailyChart', { '2026-09-08': 25 });
assert.strictEqual(lastChart.data.datasets.length, 1, 'single dataset without totals');
assert.strictEqual(lastChart.options.scales.y1.display, false, 'ratio axis hidden');

// ── 2. 頁面內嵌的灰色地帶儀表板純函式 ─────────────────────────────────
const html = fs.readFileSync(path.join(ROOT, 'docs/dark-vessels.html'), 'utf8');
const inline = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)]
    .map(m => m[1]).find(src => src.includes('function matrixHtml'));
assert(inline, 'inline dashboard helpers found');
assert(/href="sar-ais-match\.html"[^>]*>[\s\S]{0,80}完整報告 →/.test(html), '完整報告 → link to sar-ais-match.html');
assert(html.includes("j('gz_dashboard.json'"), 'reads the static export, not the local API');
assert(!html.includes('/api/'), 'no calls to the local-only FastAPI endpoints');

function pageFns(lang) {
    const c = makeCtx(lang);
    vm.runInContext(inline + '\n;globalThis.__f = { aisFeatures, opticalFeatures, matrixHtml, calendarHtml, evHtml, esc };', c,
        { filename: 'dark-vessels.html' });
    return c.__f;
}
const F = pageFns('zh');

// AIS 分類：中國公務船／其他公務船／critical／一般船型；缺座標略過
const ais = F.aisFeatures([
    { mmsi: 413000001, lat: 24, lon: 120, gov_type: 'coastguard', type_name: 'other' },
    { mmsi: 416000001, lat: 24, lon: 120, is_coast_guard: true },
    { mmsi: 412999999, lat: 24, lon: 120, type_name: 'fishing' },
    { mmsi: 563000000, lat: 24, lon: 120, type_name: 'cargo' },
    { mmsi: 1, lat: null, lon: 120 },
], ['412999999']);
assert.strictEqual(JSON.stringify(ais.features.map(f => f.properties.kind)), '["prc_gov","gov","critical","cargo"]');
assert.strictEqual(JSON.stringify(ais.features[0].geometry.coordinates), '[120,24]', 'GeoJSON is [lon, lat]');

// P/I 矩陣：impact 5 在最上列、計數落在正確格
const m = [[0, 0, 0, 0, 0], [0, 0, 0, 0, 0], [0, 0, 0, 0, 0], [0, 0, 0, 0, 0], [0, 0, 7, 0, 0]];
const mh = F.matrixHtml(m);
const cells = [...mh.matchAll(/<div style="[^"]*">(\d*)<\/div>/g)].map(x => x[1]);
assert.strictEqual(cells.length, 25);
assert.strictEqual(cells[2], '7', 'I=5, P=3 lands in the top row, third column');

// 日曆：空資料給提示、有資料依中英切換事件名稱
assert(F.calendarHtml({ dates: [], rows: {} }).includes('近 28 天無事件'));
const cal = { dates: ['2026-12-11', '2026-12-12'], rows: { gov_presence: [0, 2] } };
assert(F.calendarHtml(cal).includes('公務船進入24浬'));
assert(pageFns('en').calendarHtml(cal).includes('Gov. vessel inside 24 nm'));

// 事件 popup 會跳脫 HTML（actor 來自 AIS 船名）
const pop = F.evHtml({ event_type: 'suspicious_vessel', evidence_tier: 3, actor: '<img src=x onerror=1>',
    occurred_at: '2026-12-12T12:05:00', probability: 3, impact: 4, source: 'x' });
assert(!pop.includes('<img'), 'actor is escaped');
assert(pop.includes('高風險船'));

// 光學層：只取最新成像日往回 14 天、缺檔（null）給空集合
assert.strictEqual(F.opticalFeatures(null).features.length, 0);
const opt = F.opticalFeatures({ residual_dark: [
    { lat: 23.1, lon: 121.5, date: '2026-12-09', detections: 2 },
    { lat: 23.2, lon: 121.6, date: '2026-11-26' },     // 恰好第 14 天 → 保留
    { lat: 23.3, lon: 121.7, date: '2026-11-25' },     // 第 15 天 → 丟
    { lat: null, lon: 121.7, date: '2026-12-09' }] });
assert.strictEqual(opt.features.map(f => f.properties.date).join(), '2026-12-09,2026-11-26');
assert.strictEqual(opt.features[0].geometry.coordinates.join(), '121.5,23.1', 'GeoJSON is [lon, lat]');

console.log('✅ dark-vessels smoke test passed');
