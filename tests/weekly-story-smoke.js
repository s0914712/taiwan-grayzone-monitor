/**
 * 週報頁首新聞式結論（docs/js/weekly-story.js）smoke test。
 * 驗證：資料涵蓋差／方法變更時「先看資料」段落排在最前；海纜曝險、
 * 常客段落由報表數字組成；欄位缺漏時整段省略；英文模式不漏中文。
 * 不需 jsdom：weekly-story.js 只用 getElementById 與 window 事件。
 */
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const src = fs.readFileSync(path.join(__dirname, '..', 'docs', 'js', 'weekly-story.js'), 'utf8');

function run(report, lang) {
    const el = {};
    const get = (id) => el[id] || (el[id] = { id, textContent: '', innerHTML: '' });
    let handler = null;
    const ctx = {
        Number, String, Math, Object,
        window: { addEventListener: (n, fn) => { if (n === 'weeklyreport') handler = fn; } },
        document: { getElementById: get },
        i18n: { getLang: () => lang || 'zh' },
    };
    vm.createContext(ctx);
    vm.runInContext(src, ctx);
    handler({ detail: { report, kind: 'weekly', label: '2026-W49', manifest: { weekly: [] } } });
    return el;
}

const BASE = {
    start: '2026-11-30', end: '2026-12-06',
    summary: { unique_highrisk: 738, critical: 285, cable_loiter_vessels: 144, by_flag: {} },
    hotspots: [], vessels: [],
};
const PLUS = Object.assign({}, BASE, {
    coverage: { known: true, quality: 'poor', fill_rate: 0.19, max_gap_h: 35.2 },
    method_notes: [{ date: '2026-12-11', scope: 'in_period' }, { date: '2026-12-21', scope: 'after_period' }],
    cable_exposure: [
        { name: 'TPKM3', loiter_hours: 765.8, vessels: 43, max_event_hours: 37.9,
          top_vessels: [{ name: 'MIN CHANG YU 23038', mmsi: '1' }] },
        { name: 'EAC-C2C', loiter_hours: 452.2, vessels: 23, max_event_hours: 37.9 },
    ],
    recurrence: { persistent_vessels: 239, history_sufficient: true, new_vessels: 260,
                  persistent: [{ name: 'X', mmsi: '2', flag_zh: '中國', flag_en: 'China', vessel_type: 'fishing' }] },
});

const zh = run(PLUS).stBody.innerHTML;
assert(zh.indexOf('先看資料') !== -1 && zh.indexOf('先看資料') < zh.indexOf('海纜旁'),
    'data caveat comes first');
assert(zh.includes('19%') && zh.includes('35.2'), 'caveat carries fill rate and gap');
assert(zh.includes('2026-12-11') && !zh.includes('2026-12-21'),
    'only in-period method changes are called out in the story');
assert(zh.includes('TPKM3') && zh.includes('766') && zh.includes('EAC-C2C'), 'cable paragraph');
assert(zh.includes('239') && zh.includes('260'), 'regulars paragraph');

const legacy = run(BASE).stBody.innerHTML;
['先看資料', '哪一條海纜', '老面孔'].forEach((s) =>
    assert(!legacy.includes(s), `legacy report omits "${s}" rather than inventing it`));

const good = run(Object.assign({}, PLUS, {
    coverage: { known: true, quality: 'good', fill_rate: 1, max_gap_h: 2 }, method_notes: [],
})).stBody.innerHTML;
assert(!good.includes('先看資料'), 'no caveat when coverage is good and no method change');

const en = run(PLUS, 'en').stBody.innerHTML.replace(/<[^>]+>/g, '');
assert(en.includes('Read this first') && en.includes('Which cable') && en.includes('Regulars'),
    'English paragraphs rendered');
assert(!/[\u4e00-\u9fff]/.test(en), 'no CJK leaks into the English story');

console.log('✅ weekly story smoke test passed — caveat first, cable + regulars paragraphs, legacy omission, English');
