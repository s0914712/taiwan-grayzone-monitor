/**
 * Smoke test — 海纜接近預警的呈現（docs/js/cable-warnings.js）
 * 只列商船／公務船、≥40% 醒目、實測句只在樣本足夠時出現（含回放的揭露）、AIS 字串跳脫、
 * 群組前綴與後端 cable_warning.TALLY_GROUPS／TIER_EDGES 一致；首頁與卷宗頁都載入且順序正確。
 *
 * Usage: node tests/cable-warnings-smoke.js  (run from repo root)
 */
const vm = require('vm');
const fs = require('fs');
const path = require('path');
const assert = require('assert');

const ROOT = path.join(__dirname, '..');
const read = (p) => fs.readFileSync(path.join(ROOT, p), 'utf8');

let lang = 'zh';
const ctx = {
    console, Math, Date, JSON, Object, Array, String, Number, isNaN, encodeURIComponent,
    i18n: { getLang: () => lang, t: (k) => ({ 'vessel.cargo': lang === 'zh' ? '貨船' : 'Cargo', 'vessel.tanker': lang === 'zh' ? '油輪' : 'Tanker' })[k] || k },
    MapData: { getMidFlag: (m) => ({ '351': lang === 'zh' ? '巴拿馬' : 'Panama' })[String(m).slice(0, 3)] || null },
};
vm.createContext(ctx);
vm.runInContext(read('docs/js/cable-warnings.js') + '\nthis.CW = CableWarnings;', ctx);
const CW = ctx.CW;
assert(CW, 'CableWarnings exported');

const tiers = (rows) => ({
    tiers: rows.map((r, i) => ({ tier: i, lo: [null, 0.2, 0.3, 0.4][i], hi: [0.2, 0.3, 0.4, null][i],
                                 n: r[0], observed: r[0], hit12: r[1],
                                 precision_12h: r[0] ? Math.round(r[1] / r[0] * 1000) / 1000 : null })),
    total: {},
});
const validation = {
    window_days: 30, days: 13, replay_days: 13, pending: 20,
    commercial: tiers([[1036, 205], [511, 169], [179, 77], [221, 103]]),
    other: tiers([[182, 53], [248, 120], [64, 31], [5, 4]]),
    fishing: tiers([[0, 0], [0, 0], [0, 0], [0, 0]]),
};
const data = {
    generated_at: '2026-12-25T11:15:43+00:00',
    model: { alert_p: 0.12 },
    validation,
    alerts: [
        { mmsi: '412446144', name: 'YUE CHAO YANGYU7', group: 'fishing', type_name: 'fishing', p12h: 0.55, lat: 22.9, lon: 117.3, dist_km: 6, sog: 3 },
        { mmsi: '412702050', name: '00C', group: 'other', type_name: 'other', p12h: 0.6, lat: 24, lon: 119, dist_km: 6, sog: 1 },
        { mmsi: '351733000', name: 'CHESAPEAKE <b>HIGHWAY</b>', group: 'commercial', type_name: 'cargo', p12h: 0.147, lat: 25.2, lon: 121.3, dist_km: 9.4, sog: 2.1 },
        { mmsi: '351000001', name: 'HIGH ONE', group: 'commercial', type_name: 'tanker', p12h: 0.52, lat: 23.5, lon: 119.5, dist_km: 7.25, sog: 4.04 },
        { mmsi: '351000002', name: 'MID TWO', group: 'commercial', type_name: 'cargo', p12h: 0.31, lat: 24.1, lon: 118.4, dist_km: 12, sog: 8 },
    ],
};

// ── 篩選與分檔 ──
const list = CW.listable(data);
assert.deepStrictEqual(Array.from(list, (a) => a.mmsi), ['351000001', '351000002', '351733000'], 'commercial only, p12 desc');
const parts = CW.split(list);
assert.strictEqual(parts.high.length, 1);
assert.strictEqual(parts.rest.length, 2);
assert.strictEqual(CW.tierFor(validation, 'commercial', 0.52).lo, 0.4);
assert.strictEqual(CW.tierFor(validation, 'commercial', 0.12).hi, 0.2);
assert.strictEqual(CW.tierFor(validation, 'gov', 0.3).lo, 0.3, 'gov counted with other');

// ── 實測句 ──
let s = CW.measuredSentence(validation, 'commercial', 0.52);
assert(s.includes('47%') && s.includes('機率 40% 以上的商船預警') && s.includes('221'), s);
assert(s.includes('回放過去 13 天'), 'all-replay window is disclosed: ' + s);
assert.strictEqual(CW.measuredSentence(validation, 'other', 0.5), null, '5 observed < MIN_OBSERVED → no percentage');
assert.strictEqual(CW.measuredSentence(validation, 'fishing', 0.25), null, 'no data → null, never 0%');
const mixed = Object.assign({}, validation, { days: 20, replay_days: 13 });
assert(CW.measuredSentence(mixed, 'commercial', 0.52).includes('過去 20 天（含上線前回放 13 天）'));
const live = Object.assign({}, validation, { replay_days: 0 });
assert(/^過去 13 天，/.test(CW.measuredSentence(live, 'commercial', 0.52)));
assert(CW.headline(null).includes('累積中'), 'no validation yet → accumulating');
lang = 'en';
s = CW.measuredSentence(live, 'commercial', 0.52);
assert(s.startsWith('Over the past 13 days, 47% of merchant-ship warnings at 40% or higher'), s);
assert(!/[\u4e00-\u9fff]/.test(s), 'no CJK in English');
lang = 'zh';

// ── 整塊 HTML ──
let html = CW.render(data, { focus: 'App.focusSuspicious' });
assert(html.includes('HIGH ONE') && html.includes('is-high'), 'high-probability row highlighted');
assert(html.includes('<details class="cw-rest">') && html.includes('其他 2 艘（12%–40%）'), 'rest collapsed');
assert(!html.includes('00C') && !html.includes('YUE CHAO'), 'other/fishing not listed');
assert(html.includes('CHESAPEAKE &lt;b&gt;HIGHWAY&lt;/b&gt;') && !html.includes('<b>HIGHWAY'), 'AIS name escaped');
assert(html.includes('vessel.html?mmsi=351000001'), 'dossier link');
assert(html.includes('App.focusSuspicious(23.5, 119.5)'), 'row focuses the map');
assert(/title="12 小時內進入的機率 — 回放過去 13 天的航跡，機率 30–40% 的商船預警，有 43%/.test(html), 'per-row tier rate in tooltip');
assert(html.includes('距海纜 7.3 公里 · 4.0 節'));
assert(html.includes('油輪 · 巴拿馬'));
assert(html.includes('12/25 19:15 (UTC+8)'), 'UTC+8 timestamp');
const compact = CW.render(data, { compact: true });
assert(compact.includes('cw-more') && !compact.includes('<details'), 'compact: count only');
const none = CW.render(Object.assign({}, data, { alerts: data.alerts.filter((a) => a.p12h < 0.4) }), {});
assert(none.includes('目前沒有機率 40% 以上的商船預警'));
assert.strictEqual(CW.render(null), '');
lang = 'en';
html = CW.render(data, {});
assert(html.includes('7.3 km from a cable · 4.0 kn') && html.includes('Dossier'));
lang = 'zh';

// ── 與後端一致 ──
const py = read('src/cable_warning.py');
assert(py.includes("TIER_EDGES = (0.2, 0.3, 0.4)"), 'tier edges match the frontend tiers');
assert(py.includes("TALLY_GROUPS = (('commercial', 'c'), ('other', 'o'), ('fishing', 'f'))"), 'validation group names');
assert.strictEqual(CW.HIGH_P, 0.4);

// ── 頁面載入 ──
const index = read('docs/index.html');
const iCw = index.indexOf('js/cable-warnings.js'), iApp = index.indexOf('js/app.js');
assert(iCw > 0 && iCw < iApp, 'index loads cable-warnings.js before app.js');
assert(index.includes('id="cableWarnSection"') && index.includes('id="cableWarnList"'));
const vessel = read('docs/vessel.html');
const vCw = vessel.indexOf('js/cable-warnings.js'), vD = vessel.indexOf('js/vessel-dossier.js');
assert(vCw > 0 && vCw < vD, 'vessel.html loads cable-warnings.js before vessel-dossier.js');
assert(read('docs/js/i18n.js').includes("'cw.title'"));
const app = read('docs/js/app.js');
assert(app.includes("loadCableWarnings()") && app.includes('bsCableWarnList'), 'app.js wires panel + bottom sheet');

console.log('cable-warnings smoke: OK');
