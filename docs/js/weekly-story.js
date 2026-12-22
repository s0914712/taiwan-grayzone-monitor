/* 週報頁首的新聞式結論：大字標題、導言、關鍵數字（與前一期比較）、本期重點三段。
   資料來自 weekly-report.js 在 renderReport() 發出的 'weeklyreport' 事件（同一份報表 JSON），
   這裡不另抓資料。所有句子由數字組成，數字缺漏時整句略過，不編造。 */
(function () {
    'use strict';
    var last = null;

    function zh() { return (typeof i18n !== 'undefined' ? i18n.getLang() : 'zh') !== 'en'; }
    function T(a, b) { return zh() ? a : b; }
    function $(id) { return document.getElementById(id); }
    function esc(v) {
        return String(v == null ? '' : v).replace(/[&<>"']/g, function (c) {
            return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
        });
    }
    function n(v) { return v == null ? null : Number(v); }
    function fmt(v) { return Number(v).toLocaleString(); }

    var TYPE = {
        cargo: ['貨船', 'cargo ship'], tanker: ['油輪', 'tanker'], fishing: ['漁船', 'fishing vessel'],
        lng: ['LNG 船', 'LNG carrier'], passenger: ['客船', 'passenger ship'], coastguard: ['海警船', 'coast guard vessel'],
        msa: ['海巡船', 'maritime safety vessel'], rescue: ['救助船', 'rescue vessel'], research: ['科研船', 'research vessel'],
        special: ['特種船', 'special craft'], high_speed: ['高速船', 'high-speed craft'], other: ['其他船', 'vessel'], unknown: ['船種不明的船', 'vessel of unknown type']
    };
    function typeName(t) { var p = TYPE[t] || TYPE.unknown; return T(p[0], p[1]); }

    // 前一期（manifest 依新→舊排列）
    function previous(d) {
        var list = d.manifest && d.manifest[d.kind];
        if (!list) return null;
        var key = d.kind === 'weekly' ? 'week' : 'month';
        for (var i = 0; i < list.length; i++) {
            if (list[i][key] === d.label) return list[i + 1] || null;
        }
        return null;
    }

    function issueName(d, r) {
        if (d.kind === 'weekly') {
            var m = /^(\d{4})-W(\d+)$/.exec(d.label || '');
            return m ? T(m[1] + ' 年第 ' + (+m[2]) + ' 週', 'Week ' + (+m[2]) + ', ' + m[1]) : d.label;
        }
        var mm = /^(\d{4})-(\d{2})$/.exec(d.label || '');
        return mm ? T(mm[1] + ' 年 ' + (+mm[2]) + ' 月', mm[1] + '-' + mm[2]) : d.label;
    }

    function delta(cur, prev, unitZh, unitEn, period) {
        if (cur == null || prev == null) return '';
        var dv = cur - prev;
        if (dv === 0) return '<span class="delta">' + esc(T('與上' + period[0] + '持平', 'Flat vs. last ' + period[1])) + '</span>';
        var pct = prev ? Math.round(Math.abs(dv) / prev * 100) : null;
        var txt = T('比上' + period[0] + (dv > 0 ? '多 ' : '少 ') + fmt(Math.abs(dv)) + unitZh + (pct != null ? '（' + pct + '%）' : ''),
                    (dv > 0 ? '+' : '−') + fmt(Math.abs(dv)) + unitEn + ' vs. last ' + period[1] + (pct != null ? ' (' + pct + '%)' : ''));
        return '<span class="delta ' + (dv > 0 ? 'up' : 'down') + '">' + esc(txt) + '</span>';
    }

    function render() {
        var d = last;
        if (!d) return;
        if (!d.report) {
            $('stHead').textContent = T('第一份週報尚未產生', 'The first weekly report is not out yet');
            $('stDeck').textContent = ''; $('stFigs').innerHTML = ''; $('stBody').innerHTML = ''; $('stMeta').textContent = '';
            return;
        }
        var r = d.report, s = r.summary || {}, p = previous(d);
        var weekly = d.kind === 'weekly';
        var period = weekly ? ['週', 'week'] : ['月', 'month'];
        var thisP = weekly ? T('這一週', 'This week') : T('這個月', 'This month');

        $('stKicker').textContent = T((weekly ? '高風險船舶週報' : '高風險船舶月報') + ' · ' + issueName(d, r),
                                      (weekly ? 'High-risk vessel weekly' : 'High-risk vessel monthly') + ' · ' + issueName(d, r));

        var uniq = n(s.unique_highrisk), crit = n(s.critical), sanc = n(s.sanctioned_vessels),
            cable = n(s.cable_loiter_vessels), foc = n(s.non_top10_flag_vessels), off = n(s.offshore_loiter_vessels);

        // 標題：最有新聞性的一句（制裁 > critical）
        var head;
        if (uniq != null && sanc) {
            head = T(thisP + ' ' + fmt(uniq) + ' 艘高風險船在台灣周邊活動，' + fmt(sanc) + ' 艘在制裁名單上',
                     thisP + ', ' + fmt(uniq) + ' high-risk vessels operated around Taiwan; ' + fmt(sanc) + ' are on sanctions lists');
        } else if (uniq != null && crit != null) {
            head = T(thisP + ' ' + fmt(uniq) + ' 艘高風險船在台灣周邊活動，' + fmt(crit) + ' 艘達最高警戒',
                     thisP + ', ' + fmt(uniq) + ' high-risk vessels operated around Taiwan; ' + fmt(crit) + ' at the top alert level');
        } else {
            head = T(thisP + '高風險船舶摘要', thisP + ': high-risk vessel summary');
        }
        $('stHead').textContent = head;

        var deck = [];
        if (crit != null) deck.push(T(fmt(crit) + ' 艘達 critical（12 分以上）', fmt(crit) + ' scored critical (12+)'));
        if (cable != null) deck.push(T(fmt(cable) + ' 艘曾在海底電纜 5 公里內低速停留', fmt(cable) + ' lingered at low speed within 5 km of a submarine cable'));
        if (foc != null) deck.push(T(fmt(foc) + ' 艘掛權宜或少見船籍', fmt(foc) + ' flew flags of convenience or rare flags'));
        if (off) deck.push(T(fmt(off) + ' 艘商船在外海徘徊五天以上', fmt(off) + ' merchant ships idled offshore for 5+ days'));
        var dtxt = deck.length ? T(deck.join('、') + '。', deck.join('; ') + '.') : '';
        if (p && uniq != null && p.unique_highrisk != null) {
            var dv = uniq - p.unique_highrisk;
            dtxt += ' ' + (dv === 0 ? T('高風險船數與上' + period[0] + '相同。', 'Same count as last ' + period[1] + '.')
                : T('高風險船比上' + period[0] + (dv > 0 ? '多 ' : '少 ') + fmt(Math.abs(dv)) + ' 艘。',
                    (dv > 0 ? 'Up ' : 'Down ') + fmt(Math.abs(dv)) + ' from last ' + period[1] + '.'));
        }
        $('stDeck').textContent = dtxt;
        $('stMeta').textContent = T('統計區間 ' + r.start + ' 至 ' + r.end + '（UTC）· 每週一更新週報、每月 1 日更新月報',
                                    'Period ' + r.start + ' to ' + r.end + ' (UTC) · weekly issue every Monday, monthly on the 1st');

        var figs = [
            ['', uniq, T('高風險船（不重複）', 'High-risk vessels'), delta(uniq, p && p.unique_highrisk, ' 艘', '', period)],
            ['hot', crit, T('達 critical', 'Critical'), delta(crit, p && p.critical, ' 艘', '', period)],
            ['', sanc, T('在制裁名單上', 'On sanctions lists'), ''],
            ['', cable, T('海纜旁低速停留', 'Lingered near cables'), delta(cable, p && p.cable_loiter_vessels, ' 艘', '', period)],
        ].filter(function (f) { return f[1] != null; });
        $('stFigs').innerHTML = figs.map(function (f) {
            return '<div class="' + f[0] + '"><b>' + esc(fmt(f[1])) + '</b><span>' + esc(f[2]) + '</span>' + f[3] + '</div>';
        }).join('');

        // 本期重點：資料可信度（先講）、分數最高的船、船籍組成、海纜熱區、哪條纜、常客
        var body = [];
        var cov = r.coverage, notes = r.method_notes || [];
        var caveat = [];
        if (cov && cov.known && cov.quality !== 'good') {
            caveat.push(T('這一期只有 ' + Math.round(cov.fill_rate * 100) + '% 的 2 小時時段抓到 AIS 快照，最長斷了 ' + cov.max_gap_h +
                          ' 小時，徘徊時數與船數會被低估。',
                          'Only ' + Math.round(cov.fill_rate * 100) + '% of two-hour slots had an AIS snapshot this period (longest gap ' +
                          cov.max_gap_h + ' h), so loitering hours and counts are biased low.'));
        }
        var changed = notes.filter(function (x) { return x.scope === 'in_period'; });
        if (changed.length) {
            caveat.push(T('本期內評分方法或資料頻率有變更（' + changed.map(function (x) { return x.date; }).join('、') + '），與上一期的差距有一部分來自方法本身。',
                          'The scoring method or data cadence changed during this period (' + changed.map(function (x) { return x.date; }).join(', ') +
                          '), so part of the change from last period comes from the method itself.'));
        }
        if (caveat.length) {
            body.push('<p><b>' + esc(T('先看資料', 'Read this first')) + '</b>　' + esc(caveat.join(T('', ' '))) + '</p>');
        }
        var top = (r.vessels || []).slice().sort(function (a, b) { return (b.max_risk_score || 0) - (a.max_risk_score || 0); })[0];
        if (top) {
            var flag = zh() ? top.flag_zh : top.flag_en;
            var bits = [];
            if (top.days_seen) bits.push(T(top.days_seen + ' 天都在監測範圍內', 'seen on ' + top.days_seen + ' day(s)'));
            if (top.cable_loiter_hours > 0) bits.push(T('在海纜旁低速停留 ' + top.cable_loiter_hours + ' 小時', top.cable_loiter_hours + ' h lingering near cables'));
            if (top.sanctioned) bits.push(T('在制裁名單上', 'on a sanctions list'));
            if (top.departure_port) bits.push(T('從 ' + top.departure_port + ' 出港', 'departed ' + top.departure_port));
            body.push('<p><b>' + esc(T('分數最高的一艘', 'Highest score')) + '</b>　' +
                esc(T((top.name || 'MMSI ' + top.mmsi) + '（' + (flag || '') + typeName(top.vessel_type) + '，MMSI ' + top.mmsi + '）以 ' + top.max_risk_score + ' 分居首' + (bits.length ? '，' + bits.join('，') : '') + '。',
                      (top.name || 'MMSI ' + top.mmsi) + ' (' + (flag ? flag + ' ' : '') + typeName(top.vessel_type) + ', MMSI ' + top.mmsi + ') tops the list at ' + top.max_risk_score + (bits.length ? '; ' + bits.join('; ') : '') + '.')) + '</p>');
        }
        var byFlag = s.by_flag || {}, agg = {};
        Object.keys(byFlag).forEach(function (mid) {
            var f = byFlag[mid], k = zh() ? f.zh : f.en;
            agg[k] = (agg[k] || 0) + (f.count || 0);
        });
        var flags = Object.keys(agg).map(function (k) { return [k, agg[k]]; }).sort(function (a, b) { return b[1] - a[1]; });
        if (flags.length && uniq) {
            var f1 = flags[0], f2 = flags[1];
            body.push('<p><b>' + esc(T('誰的船', 'Whose ships')) + '</b>　' +
                esc(T(fmt(f1[1]) + ' 艘懸掛' + f1[0] + '船籍，佔 ' + Math.round(f1[1] / uniq * 100) + '%' + (f2 ? '；其次是' + f2[0] + ' ' + fmt(f2[1]) + ' 艘' : '') + '。' +
                        (foc != null ? '另有 ' + fmt(foc) + ' 艘掛的是權宜或少見船籍，這類船較難追查船東。' : ''),
                      fmt(f1[1]) + ' fly the flag of ' + f1[0] + ' (' + Math.round(f1[1] / uniq * 100) + '%)' + (f2 ? ', followed by ' + f2[0] + ' with ' + fmt(f2[1]) : '') + '.' +
                        (foc != null ? ' Another ' + fmt(foc) + ' fly flags of convenience or rare flags, which makes owners harder to trace.' : ''))) + '</p>');
        }
        var hs = r.hotspots || [];
        if (hs.length) {
            var h = hs[0];
            body.push('<p><b>' + esc(T('海纜旁', 'Near the cables')) + '</b>　' +
                esc(T(h.lat.toFixed(1) + '°N ' + h.lon.toFixed(1) + '°E 一帶是' + (weekly ? '這一週' : '這個月') + '最常被佔用的海纜水域，' + h.vessels + ' 艘船在這一格累計低速停留 ' + h.loiter_hours + ' 小時。地圖上越紅的格子停留越久。',
                      'The waters around ' + h.lat.toFixed(1) + '°N ' + h.lon.toFixed(1) + '°E were the most occupied cable area: ' + h.vessels + ' vessel(s) lingered there for ' + h.loiter_hours + ' h in total. Redder cells on the map mean longer stays.')) + '</p>');
        } else {
            body.push('<p><b>' + esc(T('海纜旁', 'Near the cables')) + '</b>　' +
                esc(T('本期沒有形成徘徊熱區，地圖上不會有色塊；曾在海纜旁停留的船仍列在下方逐船表的「海纜滯留」欄。',
                      'No loitering hotspot formed this period, so the map has no shaded cells; ships that lingered near cables are still in the vessel table below (cable-loiter column).')) + '</p>');
        }
        var cx = (r.cable_exposure || [])[0];
        if (cx && cx.loiter_hours > 0) {
            var cx2 = (r.cable_exposure || [])[1];
            var topV = (cx.top_vessels || [])[0];
            body.push('<p><b>' + esc(T('哪一條海纜', 'Which cable')) + '</b>　' +
                esc(T(cx.name + ' 旁的低速停留最多：' + cx.vessels + ' 艘船合計 ' + fmt(Math.round(cx.loiter_hours)) + ' 小時，最長一次 ' + cx.max_event_hours + ' 小時' +
                        (topV ? '（' + (topV.name || 'MMSI ' + topV.mmsi) + '）' : '') + '。' +
                        (cx2 && cx2.loiter_hours > 0 ? '其次是 ' + cx2.name + '（' + fmt(Math.round(cx2.loiter_hours)) + ' 小時）。' : ''),
                      'Low-speed lingering was heaviest along ' + cx.name + ': ' + cx.vessels + ' vessel(s), ' + fmt(Math.round(cx.loiter_hours)) +
                        ' h in total, the longest single stay ' + cx.max_event_hours + ' h' + (topV ? ' (' + (topV.name || 'MMSI ' + topV.mmsi) + ')' : '') + '.' +
                        (cx2 && cx2.loiter_hours > 0 ? ' Next was ' + cx2.name + ' (' + fmt(Math.round(cx2.loiter_hours)) + ' h).' : ''))) + '</p>');
        }
        var rec = r.recurrence;
        if (rec && rec.persistent_vessels) {
            var rtop = (rec.persistent || [])[0];
            body.push('<p><b>' + esc(T('老面孔', 'Regulars')) + '</b>　' +
                esc(T(fmt(rec.persistent_vessels) + ' 艘船在前 4 週中至少 3 週也上了高風險名單' +
                        (rtop ? '，例如 ' + (rtop.name || 'MMSI ' + rtop.mmsi) + '（' + (zh() ? rtop.flag_zh : rtop.flag_en) + typeName(rtop.vessel_type) + '）' : '') + '。' +
                        (rec.history_sufficient && rec.new_vessels != null ? '另有 ' + fmt(rec.new_vessels) + ' 艘是前 4 週都沒出現的新面孔。' : ''),
                      fmt(rec.persistent_vessels) + ' vessel(s) were also listed in at least 3 of the previous 4 weeks' +
                        (rtop ? ', e.g. ' + (rtop.name || 'MMSI ' + rtop.mmsi) + ' (' + (rtop.flag_en || '') + ' ' + typeName(rtop.vessel_type) + ')' : '') + '.' +
                        (rec.history_sufficient && rec.new_vessels != null ? ' ' + fmt(rec.new_vessels) + ' were not listed in any of those weeks.' : ''))) + '</p>');
        }
        body.push('<p><b>' + esc(T('怎麼算出來的', 'How this is scored')) + '</b>　' +
            esc(T('每小時的 AIS 船位經威脅評分引擎打分：靠近海纜、低速徘徊、之字航行、身分變更、制裁名單、權宜船籍等共 14 項指標，8 分以上列為高風險、12 分以上為 critical。分數是追查線索，不是違法認定。',
                  'Hourly AIS positions run through a threat-scoring engine with 14 indicators, including cable proximity, low-speed loitering, zigzagging, identity changes, sanctions and flags of convenience. 8+ is high risk, 12+ is critical. Scores are leads for follow-up, not findings of wrongdoing.')) + '</p>');
        $('stBody').innerHTML = body.join('');
    }

    window.addEventListener('weeklyreport', function (e) { last = e.detail; render(); });
    window.addEventListener('langchange', render);
})();
