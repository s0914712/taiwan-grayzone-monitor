/**
 * Smoke test — 船舶卷宗（docs/vessel.html + js/vessel-dossier.js）
 * 純函式：?mmsi= 解析、分片、逐點距海纜、斷點、資料組成的導言（中英）、引用文字、目錄篩選、UTC+8；
 * 另守住頁面 script 順序、所有共用 nav 頁都有「船舶卷宗」連結、mobile 工具表與 i18n key。
 *
 * Usage: node tests/vessel-dossier-smoke.js  (run from repo root)
 */
const vm = require('vm');
const fs = require('fs');
const path = require('path');
const assert = require('assert');

const DOCS = path.join(__dirname, '..', 'docs');
const read = (p) => fs.readFileSync(path.join(DOCS, p), 'utf8');

let lang = 'zh';
const ctx = {
    console, Math, Date, JSON, RegExp, Object, Array, String, Number, isNaN, Promise,
    encodeURIComponent, decodeURIComponent,
    window: {}, document: {},           // 沒有 addEventListener → 不會自動 init
    i18n: { getLang: () => lang, flagsOf: (v) => v.flags },
    MapData: { getMidFlag: (m) => ({ '351': lang === 'zh' ? '巴拿馬' : 'Panama', '412': lang === 'zh' ? '中國' : 'China' })[String(m).slice(0, 3)] || null },
};
ctx.globalThis = ctx;
vm.createContext(ctx);
vm.runInContext(read('js/vessel-dossier.js') + '\nthis.VesselDossier = VesselDossier;', ctx);
const D = ctx.VesselDossier;
assert(D, 'VesselDossier exported');

// ── ?mmsi= ──
assert.strictEqual(D.parseMmsi('?mmsi=413000000'), '413000000');
assert.strictEqual(D.parseMmsi('?lang=en&mmsi=351234000#x'), '351234000');
assert.strictEqual(D.parseMmsi('?mmsi=%20412345678%20'), '412345678');
assert.strictEqual(D.parseMmsi('?mmsi=<script>'), null, 'non-digit MMSI rejected');
assert.strictEqual(D.parseMmsi('?mmsi=12'), null, 'too short');
assert.strictEqual(D.parseMmsi(''), null);
assert.strictEqual(D.shardOf('413000007'), String(413000007 % 13), 'same formula as build_dossiers.shard_of');
assert.strictEqual(D.shardOf('412000000'), String(412000000 % 13));
assert.strictEqual(D.shardOf(''), '0');
assert(read('../src/build_dossiers.py').includes('SHARD_MOD = 13'), 'Python side uses the same modulus');

// ── 海纜幾何：經線 lon=120（23°N→25°N）──
const cables = D.cableLines({ features: [
    { properties: { slug: 'meridian', name: 'Meridian Cable', color: 'ff0000' },
      geometry: { type: 'MultiLineString', coordinates: [[[120, 23], [120, 24], [120, 25]]] } },
    { properties: { slug: 'empty' }, geometry: { type: 'MultiLineString', coordinates: [[[121, 23]]] } },
] });
assert.strictEqual(cables.length, 1, 'single-point lines dropped');
assert.deepStrictEqual(Array.from(cables[0].lines[0][0]), [23, 120], 'GeoJSON lon/lat swapped to lat/lon');
const n = D.nearestCable(24, 120.1, cables);
assert(n && Math.abs(n.km - 10.17) < 0.1, `0.1° east of the cable at 24°N ≈ 10.2 km (got ${n && n.km})`);
assert.strictEqual(n.slug, 'meridian');
assert(Math.abs(D.nearestCable(25.5, 120, cables).km - 55.3) < 0.5, 'beyond the end → distance to the endpoint');
assert.strictEqual(D.nearestCable(10, 140, cables), null, 'far away → bbox pre-filter → null');

const track = [
    { t: '2026-12-20T00:00:00Z', lat: 24, lon: 120.02, speed: 1.0 },   // ~2 km, slow → slow
    { t: '2026-12-20T01:00:00Z', lat: 24, lon: 120.02, speed: 9.0 },   // near but fast
    { t: '2026-12-20T12:00:00Z', lat: 24, lon: 120.5, speed: 1.0 },    // far
];
const series = D.distanceSeries(track, cables);
assert.deepStrictEqual(series.map((r) => [r.near, r.slow]), [[true, true], [true, false], [false, false]]);
const gapped = D.withGaps(series, 'km');
assert.strictEqual(gapped.length, 4, '11h gap → one null inserted');
assert.strictEqual(gapped[2].y, null);

// ── 導言 ──
const row = {
    mmsi: '351234000', name: 'OCEAN TEST', type: 'tanker', score: 14, level: 'critical',
    assessed_at: '2026-12-24T16:30:00+00:00',
    cable: { min_km: 0.42, loiter_h: 16.8, cables: ['meridian'] },
    identity: [{ type: 'identity_change', count: 11 }],
    names: ['A', 'B', 'C'],
    sts: [{ partner: { mmsi: '1' } }, { partner: { mmsi: '1' } }, { partner: { mmsi: '2' } }],
    sanction: null, gov: null,
};
const names = { meridian: 'Meridian Cable' };
lang = 'zh';
let s = D.leadSentence(row, names);
assert(s.startsWith('這艘懸掛巴拿馬旗的油輪，近 14 天'), s);
assert(s.includes('Meridian Cable 海纜 0.4 公里內低速停留 16.8 小時'), s);
assert(s.includes('11 次變更身分') && s.includes('並與 2 艘船旁靠 3 次。'), s);
lang = 'en';
s = D.leadSentence(row, names);
assert(s.startsWith('A Panama-flagged tanker that, in the past 14 days, loitered at low speed for 16.8 hours within 0.4 km of the Meridian Cable,'), s);
assert(s.endsWith('changed its identity 11 times and came alongside 2 vessels 3 times.'), s);

// 制裁併進主詞（身分屬性，不是近 14 天的行為），不佔子句名額
lang = 'zh';
const sanc = Object.assign({}, row, { sanction: { programs: ['OFAC', 'UN'] } });
s = D.leadSentence(sanc, names);
assert(s.startsWith('這艘懸掛巴拿馬旗、列在 OFAC、UN 制裁名單上的油輪，近 14 天') && s.includes('旁靠'), s);
lang = 'en';
s = D.leadSentence(Object.assign({}, sanc, { cable: {}, identity: [], names: ['A'], sts: [] }), { x: 'Trans-Pacific Express (TPE) Cable System' });
assert.strictEqual(s, 'A Panama-flagged tanker on the OFAC, UN sanctions lists, with no other notable anomalies in the past 14 days.');
s = D.leadSentence(Object.assign({}, row, { cable: { min_km: 0.1, cables: ['x'] }, identity: [], names: ['A'], sts: [] }), { x: 'Trans-Pacific Express (TPE) Cable System' });
assert(s.endsWith('came within 0.1 km of the Trans-Pacific Express (TPE) Cable System.'), 'no "Cable System cable": ' + s);

// 公務船、沒有子句
const gov = { mmsi: '412000001', type: 'coastguard', cable: {}, identity: [], names: ['X'], sts: [] };
lang = 'zh';
assert.strictEqual(D.leadSentence(gov, names), '這艘中國海警船，近 14 天沒有顯著的異常行為紀錄。');
lang = 'en';
assert.strictEqual(D.leadSentence(gov, names), 'A China Coast Guard vessel with no notable anomalies in the past 14 days.');
assert.strictEqual(D.identityCount({ names: ['A', 'B', 'C'] }), 2, 'no identity_change → names − 1');

// ── 引用、時間 ──
assert.strictEqual(D.fmtTime('2026-12-24T16:30:00Z'), '2026-12-25 00:30', 'UTC+8');
assert.strictEqual(D.fmtTime('2026-12-24T16:30:00Z', true), '2026-12-25');
assert.strictEqual(D.fmtTime('nope'), '—');
lang = 'zh';
const cite = D.citation(row, 'https://x/vessel.html?mmsi=351234000');
assert(cite.includes('〈OCEAN TEST（MMSI 351234000）船舶卷宗〉') && cite.includes('2026-12-25 00:30（UTC+8）') && cite.endsWith('https://x/vessel.html?mmsi=351234000'), cite);
lang = 'en';
assert(D.citation(row, 'u').startsWith('Taiwan Gray Zone & Submarine Cable Monitor (2026). "OCEAN TEST (MMSI 351234000) vessel dossier."'));
assert.strictEqual(D.esc('<b a="1">&\''), '&lt;b a=&quot;1&quot;&gt;&amp;&#39;');

// ── 海纜名稱、IMO、導言點名的海纜 ──
assert.strictEqual(D.prettifyFlag('海纜鄰近活動：tpkm2, tpkm2-ext', { tpkm2: 'TPKM2', 'tpkm2-ext': 'TPKM2 Ext' }),
    '海纜鄰近活動：TPKM2, TPKM2 Ext', 'longest slug replaced first');
assert(D.imoValid('9212929') && D.imoValid('9074729'), 'valid IMO check digits');
assert(!D.imoValid('9212928') && !D.imoValid('3') && !D.imoValid('') && !D.imoValid('12345678'), 'invalid IMO');
const two = D.cableLines({ features: [
    { properties: { slug: 'west' }, geometry: { type: 'LineString', coordinates: [[120, 23], [120, 25]] } },
    { properties: { slug: 'east' }, geometry: { type: 'LineString', coordinates: [[120.2, 23], [120.2, 25]] } },
    { properties: { slug: 'unlisted' }, geometry: { type: 'LineString', coordinates: [[120.11, 23], [120.11, 25]] } },
] });
const both = { cable: { cables: ['west', 'east'] } };
const trk = [{ lat: 24, lon: 120.19, speed: 12 },    // 1 km from east, but fast
             { lat: 24, lon: 120.03, speed: 1 }];    // 3 km from west, slow
assert.strictEqual(D.primaryCable(trk, both, two), 'west', 'slow approach outranks a closer fast pass');
assert.strictEqual(D.primaryCable([trk[0]], both, two), 'east', 'no slow point → closest');
assert.strictEqual(D.primaryCable([{ lat: 24, lon: 120.11, speed: 1 }], both, two) !== 'unlisted', true,
    'never names a cable the scoring engine did not list');
assert.strictEqual(D.primaryCable([], both, two), 'west', 'no track → backend list');
lang = 'zh';
assert(D.leadSentence(row, { meridian: 'Meridian Cable', other: 'Other' }, 'other').includes('在 Other 海纜'), 'explicit cable wins');

// ── 目錄篩選 ──
const idx = [
    { mmsi: '351234000', name: 'OCEAN TEST', type: 'tanker', listed: true, peak: 14 },
    { mmsi: '412000001', name: 'CHINACOASTGUARD 1', type: 'coastguard', listed: false, peak: null },
    { mmsi: '412000002', name: 'MINFU 9', type: 'fishing', listed: false, peak: 9 },
];
const ids = (r) => r.map((v) => v.mmsi).join(',');
assert.strictEqual(ids(D.filterIndex(idx, 'listed', '')), '351234000');
assert.strictEqual(ids(D.filterIndex(idx, 'gov', '')), '412000001');
assert.strictEqual(ids(D.filterIndex(idx, 'past', '')), '412000002', 'past = not listed now but has a peak');
assert.strictEqual(ids(D.filterIndex(idx, 'all', 'coast')), '412000001', 'name search, case-insensitive');
assert.strictEqual(ids(D.filterIndex(idx, 'all', '4120')), '412000001,412000002', 'MMSI prefix search');

// ── 頁面接線 ──
const html = read('vessel.html');
const order = ['js/i18n.js', 'js/map-data.js', 'js/vessel-routes-source.js', 'js/vessel-dossier.js'].map((f) => html.indexOf(f));
assert(order.every((i) => i > 0) && order.every((i, k) => !k || i > order[k - 1]), 'script order: i18n → map-data → routes source → dossier');
['map', 'distChart', 'dirBody', 'dirSearch', 'dirFilters', 'citeText', 'citeCopy', 'jsonDownload', 'statusNote', 'badges', 'kpis']
    .forEach((id) => assert(html.includes(`id="${id}"`), `vessel.html has #${id}`));
assert(/href="vessel\.html" class="active"/.test(html), 'own nav link active');
assert(html.includes('data-placement="footnote"'), 'ai-summary is a footnote');

const NAV_PAGES = ['index', 'dark-vessels', 'sar-ais-match', 'ship-transfers', 'identity-history', 'statistics',
                   'weekly-report', 'ais-animation', 'network-traffic', 'blog'];
NAV_PAGES.forEach((p) => {
    const h = read(p + '.html');
    const nav = (h.match(/<nav class="header-nav"[\s\S]*?<\/nav>/) || [''])[0];
    const iId = nav.indexOf('identity-history.html'), iV = nav.indexOf('vessel.html'), iS = nav.indexOf('statistics.html');
    assert(iV > iId && iV < iS, `${p}.html nav: 船舶卷宗 between 身分追蹤 and 統計分析`);
});
assert(read('js/mobile-nav.js').includes("href: 'vessel.html'"), 'mobile tools sheet links the dossier page');
assert(read('js/i18n.js').includes("'nav.dossier'"), 'i18n nav.dossier key');

console.log('✅ vessel dossier smoke test passed');
