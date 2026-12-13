/* 旁靠偵測頁首的新聞式結論：讀 ship_transfers.json 自己算數字（與頁面主程式各抓一次，
   檔案 ~140KB、瀏覽器快取共用）。句子全部由資料組成，缺資料就省略，不編造。 */
(function () {
    'use strict';
    var data = null;
    function zh() { return (typeof i18n !== 'undefined' ? i18n.getLang() : 'zh') !== 'en'; }
    function T(a, b) { return zh() ? a : b; }
    function $(id) { return document.getElementById(id); }
    function esc(v) {
        return String(v == null ? '' : v).replace(/[&<>"']/g, function (c) {
            return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
        });
    }
    var FLAG = { '412': ['中國', 'China'], '413': ['中國', 'China'], '414': ['中國', 'China'], '416': ['台灣', 'Taiwan'],
        '477': ['香港', 'Hong Kong'], '352': ['巴拿馬', 'Panama'], '667': ['獅子山', 'Sierra Leone'], '273': ['俄羅斯', 'Russia'] };
    function isTw(m) { m = String(m || ''); return m.indexOf('416') === 0 || m.indexOf('419') === 0; }

    function render() {
        if (!data) return;
        var ev = (data.active_transfers || []).concat(data.history || []);
        var days = (data.summary && data.summary.history_days) || 14;
        if (!ev.length) {
            $('stHead').textContent = T('近 ' + days + ' 天沒有偵測到海上旁靠', 'No ship-to-ship meetings detected in the last ' + days + ' days');
            $('stDeck').textContent = ''; $('stFigs').innerHTML = '';
            return;
        }
        var sus = ev.filter(function (e) { return e.classification === 'suspicious'; });
        var pair = ev.filter(function (e) { return e.classification === 'pair_trawling'; });
        var ships = {};
        ev.forEach(function (e) { ships[e.vessel1.mmsi] = 1; ships[e.vessel2.mmsi] = 1; });
        var nShips = Object.keys(ships).length;
        var foreign = ev.filter(function (e) { return !isTw(e.vessel1.mmsi) || !isTw(e.vessel2.mmsi); }).length;
        var still = sus.filter(function (e) { return (e.risk_factors || []).indexOf('stationary') >= 0; }).length;
        var mixed = ev.filter(function (e) { return (e.risk_factors || []).indexOf('different_types') >= 0; }).length;
        var longest = ev.slice().sort(function (a, b) { return (b.duration_hours || 0) - (a.duration_hours || 0); })[0];
        var live = (data.active_transfers || []).length;

        $('stHead').textContent = T('近 ' + days + ' 天，' + ev.length + ' 次海上貼身停靠，' + sus.length + ' 次被列為可疑',
            'In ' + days + ' days, ' + ev.length + ' ships tied up at sea; ' + sus.length + ' were flagged suspicious');

        var d = [];
        d.push(T('共 ' + nShips + ' 艘船參與', nShips + ' ships took part'));
        if (foreign) d.push(T(foreign + ' 次至少一方不是台灣船', foreign + ' involved at least one non-Taiwan ship'));
        if (still) d.push(T(still + ' 次可疑旁靠兩船都停在原地', 'in ' + still + ' suspicious meetings both ships sat still'));
        if (pair.length) d.push(T(pair.length + ' 次是常見的雙拖作業', pair.length + ' were ordinary pair trawling'));
        $('stDeck').textContent = T(d.join('，') + '。', d.join('; ') + '.');

        var figs = [
            ['', ev.length, T('旁靠事件', 'Meetings')],
            ['hot', sus.length, T('可疑（≥40 分）', 'Suspicious (40+)')],
            ['', nShips, T('參與船隻', 'Ships involved')],
            ['', live, T('最新一輪仍在旁靠', 'Alongside right now')]
        ];
        $('stFigs').innerHTML = figs.map(function (f) {
            return '<div class="' + f[0] + '"><b>' + esc(Number(f[1]).toLocaleString()) + '</b><span>' + esc(f[2]) + '</span></div>';
        }).join('');

        var note = [];
        if (longest && longest.duration_hours >= 3) {
            note.push(T('最久的一次：' + (longest.vessel1.name || longest.vessel1.mmsi) + ' 與 ' + (longest.vessel2.name || longest.vessel2.mmsi) + ' 貼在一起約 ' + Math.round(longest.duration_hours) + ' 小時。',
                'Longest: ' + (longest.vessel1.name || longest.vessel1.mmsi) + ' and ' + (longest.vessel2.name || longest.vessel2.mmsi) + ' stayed together for about ' + Math.round(longest.duration_hours) + ' h.'));
        }
        if (mixed) note.push(T(mixed + ' 次是不同船種相靠（例如漁船靠上貨船），這是轉運最典型的組合。', mixed + ' paired different ship types (e.g. a fishing boat alongside a cargo ship), the classic transshipment pattern.'));
        if (data.updated_at) note.push(T('資料更新：' + new Date(data.updated_at).toLocaleString(), 'Updated ' + new Date(data.updated_at).toLocaleString()));
        $('stNote').textContent = note.join(' ');
    }

    document.addEventListener('DOMContentLoaded', function () {
        fetch('ship_transfers.json?' + Date.now()).then(function (r) { return r.json(); })
            .then(function (d) { data = d; render(); })
            .catch(function () { $('stHead').textContent = T('旁靠資料暫時無法載入', 'Ship-to-ship data could not be loaded'); });
    });
    window.addEventListener('langchange', render);
})();
