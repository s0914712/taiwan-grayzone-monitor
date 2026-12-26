/**
 * 海纜接近預警 — cable_warnings.json 的呈現（首頁海纜面板、行動版底部面板、船舶卷宗共用）
 *
 * 預警來自 src/cable_warning.py 的歷史行為表：p12 = 未來 12 小時內在海纜 5 公里內
 * 放慢到 5 節以下的機率。觀察期（shadow）——不進風險評分、不推 LINE。
 *
 * 只列商船（貨／油／LNG）與公務船：'other' 群組在回放裡以 `00C`、純數字船名、亂碼、
 * 漁網信標為主，列出來讀者無從判斷；漁船已在可疑船清單裡。
 *
 * 「實測」數字一律取自 validation（cable_warning.py 每輪出題、24 小時後用實際航跡
 * 對答案），不寫死離線回測的數字。樣本不足時寫「累積中」，不顯示百分比。
 */
var CableWarnings = (function () {
    'use strict';

    var HIGH_P = 0.4;               // 首頁醒目列出的門檻（回放：商船 ≥40% 檔約一半真的進入）
    var LIST_GROUPS = { commercial: 1, gov: 1 };
    var MIN_OBSERVED = 20;          // 這個檔的有效樣本少於此 → 不顯示實測百分比

    function lang() {
        return (typeof i18n !== 'undefined' && i18n.getLang) ? i18n.getLang() : 'zh';
    }
    function T(zh, en) { return lang() === 'en' ? en : zh; }

    function esc(v) {
        return String(v == null ? '' : v)
            .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
    }

    function pct(p) { return Math.round((p || 0) * 100) + '%'; }

    function fmt1(x) { return (Math.round((x || 0) * 10) / 10).toFixed(1); }

    /** 台灣時間 HH:MM（與卷宗頁一致，兩種語言同一時區）。 */
    function hhmm(iso) {
        var t = Date.parse(iso);
        if (isNaN(t)) return '';
        var d = new Date(t + 8 * 3600 * 1000);
        var p = function (n) { return (n < 10 ? '0' : '') + n; };
        return (d.getUTCMonth() + 1) + '/' + d.getUTCDate() + ' ' + p(d.getUTCHours()) + ':' + p(d.getUTCMinutes());
    }

    /** 可列出的預警（商船＋公務船），依 p12 由高到低。 */
    function listable(data) {
        return ((data && data.alerts) || [])
            .filter(function (a) { return LIST_GROUPS[a.group] && typeof a.p12h === 'number'; })
            .sort(function (a, b) { return b.p12h - a.p12h; });
    }

    function split(alerts) {
        return {
            high: alerts.filter(function (a) { return a.p12h >= HIGH_P; }),
            rest: alerts.filter(function (a) { return a.p12h < HIGH_P; })
        };
    }

    /** validation[群組].tiers 中涵蓋 p12 的那一檔（lo ≤ p < hi）。 */
    function tierFor(validation, group, p12) {
        var block = validation && validation[group === 'gov' ? 'other' : group];
        if (!block || !block.tiers) return null;
        for (var i = 0; i < block.tiers.length; i++) {
            var t = block.tiers[i];
            if ((t.lo == null || p12 >= t.lo) && (t.hi == null || p12 < t.hi)) return t;
        }
        return null;
    }

    function tierLabel(t) {
        if (!t) return '';
        if (t.hi == null) return T(Math.round(t.lo * 100) + '% 以上', Math.round(t.lo * 100) + '% or higher');
        if (t.lo == null) return T('未滿 ' + Math.round(t.hi * 100) + '%', 'below ' + Math.round(t.hi * 100) + '%');
        return Math.round(t.lo * 100) + '–' + Math.round(t.hi * 100) + '%';
    }

    function groupNoun(group) {
        return { commercial: T('商船', 'merchant-ship'), fishing: T('漁船', 'fishing-boat'),
                 other: T('其他船', 'other-vessel'), gov: T('其他船', 'other-vessel') }[group] || T('船', 'vessel');
    }

    /** 「過去 N 天」；含回放時註明（全部是回放 → 「回放過去 N 天的航跡」）。 */
    function windowPhrase(v) {
        var days = Math.min(v.days || 0, v.window_days || 30);
        var r = Math.min(v.replay_days || 0, days);
        if (r && r >= days) return T('回放過去 ' + days + ' 天的航跡', 'Replaying the past ' + days + ' days of tracks');
        if (r) return T('過去 ' + days + ' 天（含上線前回放 ' + r + ' 天）',
                        'Over the past ' + days + ' days (' + r + ' of them replayed before launch)');
        return T('過去 ' + days + ' 天', 'Over the past ' + days + ' days');
    }

    /**
     * 某艘船所在機率檔的實測句：
     * 「過去 30 天，機率 40% 以上的商船預警有 47% 在 12 小時內真的進入（221 次）。」
     * 樣本不足 → null（呼叫端改寫「累積中」或不寫）。
     */
    function measuredSentence(validation, group, p12) {
        var t = tierFor(validation, group, p12);
        if (!t || !t.observed || t.observed < MIN_OBSERVED || t.precision_12h == null) return null;
        var label = tierLabel(t);
        var sep = /[\u4e00-\u9fff]$/.test(label) ? '' : ' ';      // 「40% 以上的」「30–40% 的」
        return T(windowPhrase(validation) + '，機率 ' + label + sep + '的' + groupNoun(group) + '預警，有 ' +
                 pct(t.precision_12h) + ' 在 12 小時內真的進入（共 ' + t.observed + ' 次）。',
                 windowPhrase(validation) + ', ' + pct(t.precision_12h) + ' of ' + groupNoun(group) + ' warnings at ' +
                 tierLabel(t) + ' actually entered within 12 h (' + t.observed + ' warnings).');
    }

    /** 首頁的實測導言：以商船 ≥40% 那一檔為主。 */
    function headline(validation) {
        var s = validation ? measuredSentence(validation, 'commercial', HIGH_P) : null;
        if (s) return s;
        return T('實測命中率累積中——每筆預警滿 24 小時後才用實際航跡對答案。',
                 'Measured hit rate still accumulating — each warning is checked against the actual track 24 h later.');
    }

    function typeLabel(a) {
        var key = 'vessel.' + (a.type_name || a.group);
        if (typeof i18n !== 'undefined' && i18n.t) {
            var s = i18n.t(key);
            if (s && s !== key) return s;
        }
        return a.type_name || '';
    }

    function flagOf(mmsi) {
        return (typeof MapData !== 'undefined' && MapData.getMidFlag) ? MapData.getMidFlag(String(mmsi)) : null;
    }

    function rowHtml(a, opts) {
        var meta = [typeLabel(a), flagOf(a.mmsi)].filter(Boolean).join(' · ');
        var where = T('距海纜 ', '') + fmt1(a.dist_km) + T(' 公里 · ', ' km from a cable · ') + fmt1(a.sog) + T(' 節', ' kn');
        var measured = opts && opts.validation ? measuredSentence(opts.validation, a.group, a.p12h) : null;
        var focus = opts && opts.focus
            ? ' onclick="' + opts.focus + '(' + Number(a.lat) + ', ' + Number(a.lon) + ')" role="button" tabindex="0"'
            : '';
        return '<div class="cw-row' + (a.p12h >= HIGH_P ? ' is-high' : '') + '"' + focus + '>' +
            '<span class="cw-p" title="' + esc(T('12 小時內進入的機率', 'Chance of entry within 12 h') +
                (measured ? ' — ' + measured : '')) + '">' + pct(a.p12h) + '</span>' +
            '<span class="cw-main"><span class="cw-name">' + esc(a.name || a.mmsi) + '</span>' +
            (meta ? '<span class="cw-meta">' + esc(meta) + '</span>' : '') +
            '<span class="cw-where">' + esc(where) + '</span></span>' +
            '<a class="cw-link" href="vessel.html?mmsi=' + encodeURIComponent(a.mmsi) + '" onclick="event.stopPropagation()">' +
            esc(T('卷宗', 'Dossier')) + '</a>' +
            '</div>';
    }

    /**
     * 整塊 HTML。opts.focus = 全域函式名（點列 → 地圖飛到該點），opts.compact = 行動版
     * （只列高機率＋其餘艘數）。沒有資料 → ''（呼叫端隱藏區塊）。
     */
    function render(data, opts) {
        opts = opts || {};
        if (!data || !data.alerts) return '';
        opts = Object.assign({ validation: data.validation }, opts);
        var parts = split(listable(data));
        var out = [];
        out.push('<p class="cw-lede">' + esc(T('依過去的航行行為，估計未來 12 小時內可能在海纜 5 公里內放慢到 5 節以下的商船。',
            'Merchant ships that, based on past traffic patterns, may slow below 5 kn within 5 km of a cable in the next 12 hours.')) + '</p>');
        out.push('<p class="cw-measured">' + esc(headline(data.validation)) + '</p>');
        if (parts.high.length) {
            out.push(parts.high.map(function (a) { return rowHtml(a, opts); }).join(''));
        } else {
            out.push('<div class="panel-empty">' + esc(T('目前沒有機率 ' + pct(HIGH_P) + ' 以上的商船預警。',
                'No merchant-ship warnings at ' + pct(HIGH_P) + ' or higher right now.')) + '</div>');
        }
        if (parts.rest.length) {
            var label = T('其他 ' + parts.rest.length + ' 艘（' + pct(data.model && data.model.alert_p || 0.12) + '–' + pct(HIGH_P) + '）',
                          parts.rest.length + ' more (' + pct(data.model && data.model.alert_p || 0.12) + '–' + pct(HIGH_P) + ')');
            if (opts.compact) {
                out.push('<div class="cw-more">' + esc(label) + '</div>');
            } else {
                out.push('<details class="cw-rest"><summary>' + esc(label) + '</summary>' +
                    parts.rest.map(function (a) { return rowHtml(a, opts); }).join('') + '</details>');
            }
        }
        out.push('<div class="cw-foot">' + esc(T('觀察期，不列入風險評分 · 更新 ', 'Shadow mode, not part of the risk score · updated ') +
            hhmm(data.generated_at) + ' (UTC+8)') + '</div>');
        return out.join('');
    }

    return {
        HIGH_P: HIGH_P,
        MIN_OBSERVED: MIN_OBSERVED,
        listable: listable,
        split: split,
        tierFor: tierFor,
        measuredSentence: measuredSentence,
        headline: headline,
        render: render,
        hhmm: hhmm,
        esc: esc
    };
})();

if (typeof module !== 'undefined' && module.exports) module.exports = CableWarnings;
