/**
 * Taiwan Gray Zone Monitor — 統計分析頁
 * statistics.html：新聞式長文頁（斗大標題 → 導言 → 數字 → 停在哪裡 → 是什麼船 → 這幾週）。
 *
 * 資料來源與 weekly-report.html 相同（aggregate_highrisk 產出的週/月報 JSON，
 * 經 reports/weekly/index.json manifest 索引）。熱區色階與格線幾何一律走
 * js/hotspot-layer.js —— 同一份資料在兩個頁面與 LINE 的 PNG 不能是不同顏色。
 *
 * 本頁只做呈現：熱區判定、分位色階的門檻、逐船篩選都是後端算好的。
 * 所有句子由數字組成，欄位缺漏時整句省略，不編造。
 */
(function () {
    'use strict';

    var MANIFEST_URL = 'reports/weekly/index.json';
    var map = null;
    var layers = {};
    var charts = {};
    var manifest = null;
    var current = null;    // {kind, label}
    var cached = null;

    function zh() {
        return (typeof i18n !== 'undefined' && i18n.getLang)
            ? i18n.getLang() === 'zh' : true;
    }
    function T(a, b) { return zh() ? a : b; }

    function esc(s) {
        return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
            return { '&': '&amp;', '<': '&lt;', '>': '&gt;',
                     '"': '&quot;', "'": '&#39;' }[c];
        });
    }
    function fmt(v) { return Number(v).toLocaleString('en-US'); }
    function num(v) { return v == null ? null : Number(v); }
    function pct(a, b) { return b ? Math.round(a * 100 / b) : 0; }

    function $(id) { return document.getElementById(id); }

    var TYPE_LABELS = {
        fishing: ['漁船', 'Fishing'], cargo: ['貨輪', 'Cargo'],
        tanker: ['油輪', 'Tanker'], lng: ['LNG 船', 'LNG'],
        coastguard: ['海警', 'Coast Guard'], msa: ['海巡', 'MSA'],
        rescue: ['海救', 'Rescue'], research: ['科研', 'Research'],
        passenger: ['客船', 'Passenger'], special: ['特種船', 'Special craft'],
        high_speed: ['高速船', 'High-speed craft'],
        other: ['其他', 'Other'], unknown: ['不明', 'Unknown']
    };
    // 淺底可讀的船種色（與 main.css 船種色同色相，但加深）
    var TYPE_COLORS = {
        fishing: '#2a9d55', cargo: '#0a7f8c', tanker: '#d9622b',
        lng: '#a88f00', coastguard: '#10283a', msa: '#2f6fd0',
        rescue: '#e08a00', research: '#8a4fc7', other: '#c8306f',
        unknown: '#8aa0ae'
    };

    function typeLabel(t) {
        var e = TYPE_LABELS[t];
        // 未對映的型別顯示原始字串，否則圖上會出現兩個都叫「不明」的長條
        if (!e) return t || T('不明', 'Unknown');
        return zh() ? e[0] : e[1];
    }

    // ── 熱區地名 ──────────────────────────────────────────
    // 0.1° 格中心 → 最近的參考地名（30 km 內），讓標題能寫「淡水河口外」而不是座標。
    // 參考點都是本專案實測的熱區（港外候泊水域、離島錨地、海纜登陸點）。
    var PLACES = [
        [25.18, 121.38, '淡水河口外（台北港）', 'off the Tamsui River mouth (Taipei Port)'],
        [25.17, 121.78, '基隆港外', 'off Keelung'],
        [25.75, 121.62, '基隆北方外海', 'north of Keelung'],
        [24.60, 121.88, '蘇澳外海', 'off Su-ao'],
        [23.98, 121.65, '花蓮外海', 'off Hualien'],
        [24.28, 120.48, '台中港外', 'off Taichung Port'],
        [23.80, 120.18, '麥寮外海', 'off Mailiao'],
        [23.38, 120.10, '布袋外海', 'off Budai'],
        [22.98, 120.16, '台南安平外', 'off Anping, Tainan'],
        [22.58, 120.25, '高雄港外', 'off Kaohsiung'],
        [23.55, 119.55, '澎湖馬公外', 'off Magong, Penghu'],
        [24.40, 118.42, '金門料羅灣', 'in Liaoluo Bay, Kinmen'],
        [24.46, 118.10, '廈門港外', 'off Xiamen'],
        [26.15, 119.95, '馬祖南竿外', 'off Nangan, Matsu'],
        [26.25, 120.15, '馬祖北竿東側', 'east of Beigan, Matsu'],
        [25.98, 119.98, '馬祖東莒外', 'off Dongju, Matsu'],
        [23.40, 117.00, '廣東南澳外海', 'off Nan\'ao, Guangdong'],
        [25.45, 119.85, '福建平潭外海', 'off Pingtan, Fujian']
    ];
    function km(aLat, aLon, bLat, bLon) {
        var r = Math.PI / 180;
        var x = (bLon - aLon) * r * Math.cos((aLat + bLat) / 2 * r);
        var y = (bLat - aLat) * r;
        return Math.sqrt(x * x + y * y) * 6371;
    }
    function placeOf(lat, lon) {
        var best = null, bd = 30;
        PLACES.forEach(function (p) {
            var d = km(lat, lon, p[0], p[1]);
            if (d < bd) { bd = d; best = p; }
        });
        return best;
    }
    function coord(c) { return c.lat.toFixed(1) + '°N ' + c.lon.toFixed(1) + '°E'; }
    function placeName(c) {
        var p = placeOf(c.lat, c.lon);
        return p ? T(p[2], p[3]) : coord(c);
    }

    function periodName(kind, label) {
        if (kind === 'weekly') {
            var m = /^(\d{4})-W(\d+)$/.exec(label || '');
            return m ? T(m[1] + ' 年第 ' + (+m[2]) + ' 週', 'week ' + (+m[2]) + ' of ' + m[1]) : label;
        }
        var mm = /^(\d{4})-(\d{2})$/.exec(label || '');
        var EN = ['January', 'February', 'March', 'April', 'May', 'June', 'July',
                  'August', 'September', 'October', 'November', 'December'];
        return mm ? T(mm[1] + ' 年 ' + (+mm[2]) + ' 月', EN[+mm[2] - 1] + ' ' + mm[1]) : label;
    }
    function shortPeriod(kind, label) {
        if (kind === 'weekly') {
            var m = /^(\d{4})-W(\d+)$/.exec(label || '');
            return m ? T('第 ' + (+m[2]) + ' 週', 'In week ' + (+m[2])) : label;
        }
        var mm = /^(\d{4})-(\d{2})$/.exec(label || '');
        var EN = ['January', 'February', 'March', 'April', 'May', 'June', 'July',
                  'August', 'September', 'October', 'November', 'December'];
        return mm ? T((+mm[2]) + ' 月', 'In ' + EN[+mm[2] - 1]) : label;
    }

    // ── 地圖 ──────────────────────────────────────────────
    function initMap() {
        map = L.map('map', {
            center: [24.0, 120.8], zoom: 6,
            zoomControl: true, attributionControl: true,
            scrollWheelZoom: false
        });
        // CARTO 免費底圖已改為需 API key（無 key 會打浮水印）→ 免金鑰的 Esri 暗色底圖。
        // 淡藍主題下仍刻意用暗底：熱區色階是為深底設計的。
        L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}', {
            maxNativeZoom: 16, maxZoom: 18, opacity: 0.9,
            attribution: 'Tiles &copy; Esri'
        }).addTo(map);
        L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Reference/MapServer/tile/{z}/{y}/{x}', {
            maxNativeZoom: 16, maxZoom: 18, opacity: 0.9
        }).addTo(map);
        layers.cables = L.layerGroup().addTo(map);
        layers.hotspots = L.layerGroup().addTo(map);

        [['lyrHotspots', 'hotspots'], ['lyrCables', 'cables']].forEach(function (pair) {
            $(pair[0]).addEventListener('change', function (e) {
                if (e.target.checked) map.addLayer(layers[pair[1]]);
                else map.removeLayer(layers[pair[1]]);
            });
        });
        loadCables();
    }

    function loadCables() {
        fetch('taiwan_cables.json').then(function (r) {
            if (!r.ok) throw new Error('HTTP ' + r.status);
            return r.json();
        }).then(function (gj) {
            L.geoJSON(gj, {
                style: function (f) {
                    var p = f.properties || {};
                    return {
                        color: '#' + (p.color || '00f5ff'),
                        weight: 1.4, opacity: 0.55,
                        dashArray: p.status === '規劃中' ? '4 4' : null
                    };
                },
                onEachFeature: function (f, l) {
                    var p = f.properties || {};
                    if (p.name) l.bindTooltip(esc(p.name), { sticky: true });
                }
            }).addTo(layers.cables);
        }).catch(function () { /* 海纜圖層缺檔不擋主功能 */ });
    }

    function plotHotspots(cells) {
        HotspotLayer.plotCells(L, layers.hotspots, cells, {
            popup: function (c) {
                return '<b>' + esc(placeName(c)) + '</b><br>' +
                    c.lat.toFixed(1) + '°N, ' + c.lon.toFixed(1) + '°E<br>' +
                    T('累計停留：', 'Total loiter: ') + c.loiter_hours + ' h<br>' +
                    T('涉及船數：', 'Vessels: ') + c.vessels + '<br>' +
                    T('事件數：', 'Events: ') + c.events + '<br>' +
                    T('平均航速：', 'Avg speed: ') +
                    HotspotLayer.speedLabel(c.avg_speed_kn);
            }
        });
    }

    function fitToHotspots(cells) {
        var pts = (cells || []).filter(function (c) {
            return c.lat != null && c.lon != null;
        }).map(function (c) { return [c.lat, c.lon]; });
        if (pts.length) map.fitBounds(L.latLngBounds(pts).pad(window.innerWidth <= 600 ? 0.02 : 0.15), { maxZoom: 8 });
    }

    function sortedHotspots(r) {
        return (r.hotspots || []).filter(function (c) {
            return c.lat != null && c.lon != null;
        }).slice().sort(function (a, b) {
            return (b.loiter_hours || 0) - (a.loiter_hours || 0);
        });
    }

    // ── 前一期（manifest 依新→舊排列）────────────────────
    function previous() {
        if (!manifest || !current) return null;
        var list = manifest[current.kind] || [];
        var key = current.kind === 'weekly' ? 'week' : 'month';
        for (var i = 0; i < list.length; i++) {
            if (list[i][key] === current.label) return list[i + 1] || null;
        }
        return null;
    }

    function delta(cur, prev) {
        if (cur == null || prev == null) return '';
        var weekly = current.kind === 'weekly';
        var per = weekly ? ['週', 'week'] : ['月', 'month'];
        var dv = cur - prev;
        if (dv === 0) return '<span class="delta">' + esc(T('與上' + per[0] + '持平', 'flat vs. last ' + per[1])) + '</span>';
        var txt = T('比上' + per[0] + (dv > 0 ? '多 ' : '少 ') + fmt(Math.abs(dv)),
                    (dv > 0 ? '+' : '−') + fmt(Math.abs(dv)) + ' vs. last ' + per[1]);
        return '<span class="delta ' + (dv > 0 ? 'up' : 'down') + '">' + esc(txt) + '</span>';
    }

    // ── 斗大標題 ──────────────────────────────────────────
    function renderHero(r) {
        var s = r.summary || {};
        var hs = sortedHotspots(r);
        var uniq = num(s.unique_highrisk), crit = num(s.critical),
            cable = num(s.cable_loiter_vessels), sanc = num(s.sanctioned_vessels);
        var p = previous();
        var sp = shortPeriod(current.kind, current.label);

        $('heroKicker').textContent = T(
            (current.kind === 'weekly' ? '高風險船週統計' : '高風險船月統計') + ' · ' + periodName(current.kind, current.label),
            (current.kind === 'weekly' ? 'High-risk vessels, weekly' : 'High-risk vessels, monthly') + ' · ' + periodName(current.kind, current.label));

        var head, top = hs[0];
        if (top && cable) {
            head = T(sp + '，' + fmt(cable) + ' 艘高風險船曾在海底電纜旁低速停留，停最久的地方在' + placeName(top),
                     sp + ', ' + fmt(cable) + ' high-risk vessels lingered beside submarine cables. They stayed longest ' + placeName(top));
        } else if (uniq != null && sanc) {
            head = T(sp + '，' + fmt(uniq) + ' 艘高風險船在台灣周邊活動，' + fmt(sanc) + ' 艘在制裁名單上',
                     sp + ', ' + fmt(uniq) + ' high-risk vessels operated around Taiwan; ' + fmt(sanc) + ' are on sanctions lists');
        } else if (uniq != null) {
            head = T(sp + '，' + fmt(uniq) + ' 艘高風險船在台灣周邊活動',
                     sp + ', ' + fmt(uniq) + ' high-risk vessels operated around Taiwan');
        } else {
            head = T('高風險船統計', 'High-risk vessel statistics');
        }
        $('heroTitle').textContent = head;

        var dek = [];
        if (top) {
            var totalH = hs.reduce(function (a, c) { return a + (c.loiter_hours || 0); }, 0);
            var top5 = hs.slice(0, 5).reduce(function (a, c) { return a + (c.loiter_hours || 0); }, 0);
            dek.push(T(placeName(top) + '這一格（' + coord(top) + '）累計停留 ' + fmt(top.loiter_hours) + ' 小時，涉及 ' + top.vessels + ' 艘船，平均航速 ' + HotspotLayer.speedLabel(top.avg_speed_kn) + '。',
                       'The cell at ' + coord(top) + ', ' + placeName(top) + ', logged ' + fmt(top.loiter_hours) + ' hours from ' + top.vessels + ' vessel(s) at an average ' + HotspotLayer.speedLabel(top.avg_speed_kn) + '.'));
            if (hs.length > 5 && totalH) {
                dek.push(T('全部 ' + hs.length + ' 個熱區格裡，前 5 格就佔了 ' + pct(top5, totalH) + '% 的停留時數。',
                           'Of ' + hs.length + ' hotspot cells, the top five hold ' + pct(top5, totalH) + '% of the hours.'));
            }
        } else if (uniq != null) {
            dek.push(T('本期沒有形成海纜旁的徘徊熱區（連續 3 小時以上的低速停留），地圖上不會有色塊。',
                       'No loitering hotspot (3+ hours of continuous low-speed stay beside a cable) formed this period, so the map has no shaded cells.'));
        }
        var who = [];
        if (uniq != null) who.push(T('同期共有 ' + fmt(uniq) + ' 艘船評分達高風險', fmt(uniq) + ' vessels scored high risk in the same period'));
        if (crit != null) who.push(T(fmt(crit) + ' 艘達 critical', fmt(crit) + ' reached critical'));
        if (sanc) who.push(T(fmt(sanc) + ' 艘在制裁名單上', fmt(sanc) + ' are on sanctions lists'));
        if (who.length) dek.push(T(who.join('，') + '。', who.join(', ') + '.'));
        $('heroDek').textContent = dek.join(zh() ? '' : ' ');

        var figs = [
            ['hot', cable, T('海纜旁低速停留', 'Lingered near cables'), delta(cable, p && p.cable_loiter_vessels)],
            ['', uniq, T('高風險船（不重複）', 'High-risk vessels'), delta(uniq, p && p.unique_highrisk)],
            ['', crit, T('達 critical（12 分以上）', 'Critical (12+)'), delta(crit, p && p.critical)],
            ['', sanc, T('在制裁名單上', 'On sanctions lists'), '']
        ].filter(function (f) { return f[1] != null; });
        $('kpis').innerHTML = figs.map(function (f) {
            return '<div class="' + f[0] + '"><b>' + esc(fmt(f[1])) + '</b>' + esc(f[2]) + f[3] + '</div>';
        }).join('');

        $('byline').textContent = T(
            '統計區間 ' + r.start + ' 至 ' + r.end + '（UTC）· 資料：航港局 AIS × 本站威脅評分 · 每週一更新週報、每月 1 日更新月報',
            'Period ' + r.start + ' to ' + r.end + ' (UTC) · Data: MPB AIS × this site\'s threat scoring · weekly every Monday, monthly on the 1st');

        var expect = current.kind === 'weekly' ? 7 : 28;
        var covered = r.days_covered || 0;
        var note = covered < expect ? T(
            '本期只累積了 ' + covered + ' 天資料（累積剛啟用或該期有漏跑），數字不完整。',
            'Only ' + covered + ' day(s) of data were accumulated for this period, so the figures are incomplete.') : '';
        $('coverageNote').textContent = note;
        $('coverageNote').style.display = note ? '' : 'none';
    }

    // ── 停在哪裡 ──────────────────────────────────────────
    function renderWhere(r) {
        var hs = sortedHotspots(r);
        var lede;
        if (hs.length) {
            var places = [], seen = {};
            hs.slice(0, 8).forEach(function (c) {
                var p = placeOf(c.lat, c.lon);
                var k = p ? p[2] : null;
                if (k && !seen[k] && places.length < 3) { seen[k] = 1; places.push(T(p[2], p[3])); }
            });
            lede = T('地圖上越紅的格子，高風險船在海纜旁停得越久。' +
                     (places.length ? '停留最多的是' + places.join('、') + '，' : '') +
                     '多半是海纜登陸點旁的港外候泊水域或離島錨地。',
                     'The redder the cell, the longer high-risk vessels stayed beside the cables. ' +
                     (places.length ? 'Most of the time was spent ' + places.join('; ') + ' — ' : 'They are ') +
                     'mostly berth-waiting waters next to cable landings and anchorages around the outlying islands.');
        } else {
            lede = T('本期沒有形成徘徊熱區。曾在海纜旁停留的船仍列在週報逐船表的「海纜滯留」欄。',
                     'No loitering hotspot formed this period. Ships that lingered near cables are still listed in the weekly report\'s vessel table.');
        }
        $('whereLede').textContent = lede;

        var max = hs.length ? (hs[0].loiter_hours || 0) : 0;
        $('hotList').innerHTML = hs.length ? hs.slice(0, 6).map(function (c, i) {
            return '<li><button type="button" data-lat="' + c.lat + '" data-lon="' + c.lon + '">' +
                '<span class="rk">' + (i + 1) + '</span>' +
                '<span class="pl">' + esc(placeName(c)) + '</span>' +
                '<span class="bar"><i style="width:' + Math.max(3, pct(c.loiter_hours || 0, max)) + '%"></i></span>' +
                '<small>' + esc(fmt(c.loiter_hours) + T(' 小時 · ', ' h · ') + c.vessels + T(' 艘船 · 均速 ', ' vessel(s) · avg ') +
                HotspotLayer.speedLabel(c.avg_speed_kn)) + '</small></button></li>';
        }).join('') : '<li class="empty">' + esc(T('本期沒有熱區。', 'No hotspots this period.')) + '</li>';
    }

    // ── 長條圖 ────────────────────────────────────────────
    function barChart(canvasId, key, labels, values, colors) {
        if (typeof Chart === 'undefined') return;
        if (charts[key]) charts[key].destroy();
        var el = $(canvasId);
        if (!el) return;
        charts[key] = new Chart(el.getContext('2d'), {
            type: 'bar',
            data: {
                labels: labels,
                datasets: [{ data: values, backgroundColor: colors,
                             borderWidth: 0, borderRadius: 3 }]
            },
            options: {
                indexAxis: 'y',
                responsive: true, maintainAspectRatio: false,
                plugins: { legend: { display: false } },
                scales: {
                    x: { ticks: { color: '#4d6a7d' },
                         grid: { color: 'rgba(16,40,58,0.08)' } },
                    y: { ticks: { color: '#10283a', font: { size: 13 } }, grid: { display: false } }
                }
            }
        });
    }

    function renderCharts(report) {
        var s = report.summary || {};
        var uniq = num(s.unique_highrisk);

        var byType = s.by_type || {};
        var types = Object.keys(byType).sort(function (a, b) {
            return byType[b] - byType[a];
        });
        barChart('typeChart', 'type',
                 types.map(typeLabel),
                 types.map(function (t) { return byType[t]; }),
                 types.map(function (t) { return TYPE_COLORS[t] || '#8aa0ae'; }));

        var total = types.reduce(function (a, t) { return a + byType[t]; }, 0) || uniq;
        if (types.length && total) {
            var t1 = types[0], rest = types.slice(1, 3);
            $('typeText').innerHTML = esc(T(
                typeLabel(t1) + ' ' + fmt(byType[t1]) + ' 艘最多，佔 ' + pct(byType[t1], total) + '%' +
                    (rest.length ? '；其次是' + rest.map(function (t) { return typeLabel(t) + ' ' + fmt(byType[t]); }).join('、') : '') + '。',
                typeLabel(t1) + ' leads with ' + fmt(byType[t1]) + ' (' + pct(byType[t1], total) + '%)' +
                    (rest.length ? ', then ' + rest.map(function (t) { return typeLabel(t).toLowerCase() + ' ' + fmt(byType[t]); }).join(' and ') : '') + '.'));
        } else {
            $('typeText').textContent = '';
        }

        // ⚠️ by_flag 的鍵是「整數樣式」字串 —— JS 物件一律按數值升冪列舉，
        // 會把後端排好的 count 降冪推翻（實測變成 MID 100、101、106…）。
        // 因此這裡一定要自己再排一次。
        var byFlag = s.by_flag || {};
        var flags = Object.keys(byFlag).map(function (mid) {
            return { mid: mid, f: byFlag[mid] };
        }).sort(function (a, b) {
            return (b.f.count || 0) - (a.f.count || 0) || a.mid.localeCompare(b.mid);
        });
        var top8 = flags.slice(0, 8);
        barChart('flagChart', 'flag',
                 top8.map(function (e) {
                     return (zh() ? e.f.zh : e.f.en) + ' (' + e.mid + ')';
                 }),
                 top8.map(function (e) { return e.f.count; }),
                 top8.map(function () { return '#0a7f8c'; }));

        // 同一國可能有多個 MID（中國 412/413/414），句子以國名合計
        var agg = {};
        flags.forEach(function (e) {
            var k = zh() ? e.f.zh : e.f.en;
            agg[k] = (agg[k] || 0) + (e.f.count || 0);
        });
        var countries = Object.keys(agg).map(function (k) { return [k, agg[k]]; })
            .sort(function (a, b) { return b[1] - a[1]; });
        var foc = num(s.non_top10_flag_vessels);
        if (countries.length && uniq) {
            var c1 = countries[0], c2 = countries[1];
            $('flagText').innerHTML = esc(T(
                c1[0] + '船籍 ' + fmt(c1[1]) + ' 艘，佔 ' + pct(c1[1], uniq) + '%' + (c2 ? '；其次是' + c2[0] + ' ' + fmt(c2[1]) + ' 艘' : '') + '。' +
                    (foc != null ? '另有 ' + fmt(foc) + ' 艘掛權宜或少見船籍，這類船的船東較難追查。' : ''),
                fmt(c1[1]) + ' fly the flag of ' + c1[0] + ' (' + pct(c1[1], uniq) + '%)' + (c2 ? ', followed by ' + c2[0] + ' with ' + fmt(c2[1]) : '') + '.' +
                    (foc != null ? ' ' + fmt(foc) + ' fly flags of convenience or rare flags, whose owners are harder to trace.' : '')));
        } else {
            $('flagText').textContent = '';
        }
    }

    // ── 這幾週 ────────────────────────────────────────────
    function renderWeeks() {
        if (!manifest) return;
        var weeks = (manifest.weekly || []).filter(function (w) {
            return (w.days_covered || 0) >= 7 && w.unique_highrisk != null;
        }).slice().reverse();     // 舊 → 新
        if (!weeks.length) {
            $('weeksText').textContent = T('還沒有資料滿 7 天的週報。', 'No full week of data yet.');
            return;
        }
        var last = weeks[weeks.length - 1];
        var prior = weeks.slice(-5, -1);
        var avg = function (k) {
            var v = prior.filter(function (w) { return w[k] != null; });
            return v.length ? Math.round(v.reduce(function (a, w) { return a + w[k]; }, 0) / v.length) : null;
        };
        var wk = function (w) { var m = /W(\d+)$/.exec(w.week || ''); return m ? T('第 ' + (+m[1]) + ' 週', 'W' + (+m[1])) : w.week; };
        var bits = [];
        var au = avg('unique_highrisk'), ac = avg('critical'), al = avg('cable_loiter_vessels');
        bits.push(T('最近一週（' + wk(last) + '）有 ' + fmt(last.unique_highrisk) + ' 艘高風險船' + (au != null ? '，前四週平均 ' + fmt(au) + ' 艘' : '') + '。',
                    'The latest week (' + wk(last) + ') had ' + fmt(last.unique_highrisk) + ' high-risk vessels' + (au != null ? ', against a four-week average of ' + fmt(au) : '') + '.'));
        if (last.critical != null && ac != null) {
            bits.push(T('critical ' + fmt(last.critical) + ' 艘（前四週平均 ' + fmt(ac) + '）', 'Critical: ' + fmt(last.critical) + ' (average ' + fmt(ac) + ')') +
                      (last.cable_loiter_vessels != null && al != null
                          ? T('，海纜旁低速停留 ' + fmt(last.cable_loiter_vessels) + ' 艘（平均 ' + fmt(al) + '）。', '; lingered near cables: ' + fmt(last.cable_loiter_vessels) + ' (average ' + fmt(al) + ').')
                          : T('。', '.')));
        }
        $('weeksText').textContent = bits.join(zh() ? '' : ' ');

        if (typeof Chart === 'undefined') return;
        if (charts.weeks) charts.weeks.destroy();
        var el = $('weeksChart');
        if (!el) return;
        var series = [
            ['unique_highrisk', T('高風險船', 'High-risk'), '#0a7f8c'],
            ['critical', T('critical', 'Critical'), '#c8306f'],
            ['cable_loiter_vessels', T('海纜旁低速停留', 'Near cables'), '#a87400']
        ];
        charts.weeks = new Chart(el.getContext('2d'), {
            type: 'line',
            data: {
                labels: weeks.map(wk),
                datasets: series.map(function (sr) {
                    return {
                        label: sr[1], data: weeks.map(function (w) { return w[sr[0]]; }),
                        borderColor: sr[2], backgroundColor: sr[2], borderWidth: 2.5,
                        pointRadius: 3, tension: 0.25, spanGaps: true
                    };
                })
            },
            options: {
                responsive: true, maintainAspectRatio: false,
                interaction: { mode: 'index', intersect: false },
                plugins: { legend: { labels: { color: '#10283a', boxWidth: 14 } } },
                scales: {
                    x: { ticks: { color: '#4d6a7d' }, grid: { display: false } },
                    y: { beginAtZero: true, ticks: { color: '#4d6a7d' },
                         grid: { color: 'rgba(16,40,58,0.08)' } }
                }
            }
        });
    }

    // ── 期別清單 ──────────────────────────────────────────
    function chipHtml(kind, e) {
        var label = kind === 'weekly' ? e.week : e.month;
        var active = current && current.kind === kind && current.label === label;
        return '<button type="button" class="period-chip' + (active ? ' active' : '') +
            '" aria-pressed="' + (active ? 'true' : 'false') +
            '" data-kind="' + kind + '" data-label="' + esc(label) + '">' +
            '<span class="chip-label">' + esc(label) + '</span>' +
            '<span class="chip-sub">' + (e.unique_highrisk == null ? '—'
                : fmt(e.unique_highrisk)) + T(' 艘', ' vsl') + '</span></button>';
    }

    function renderPeriodList() {
        if (!manifest) return;
        $('periodListWeekly').innerHTML = manifest.weekly.length
            ? manifest.weekly.map(function (e) { return chipHtml('weekly', e); }).join('')
            : '<span class="period-empty">' + T('尚無週報', 'No weekly reports yet') + '</span>';
        $('periodListMonthly').innerHTML = manifest.monthly.length
            ? manifest.monthly.map(function (e) { return chipHtml('monthly', e); }).join('')
            : '<span class="period-empty">' + T('尚無月報', 'No monthly reports yet') + '</span>';
    }

    // 事件委派：chips 每次重繪都換新節點，綁在容器上就不用重綁
    function onChipClick(e) {
        var btn = e.target && e.target.closest ? e.target.closest('.period-chip') : null;
        if (btn) selectPeriod(btn.dataset.kind, btn.dataset.label);
    }
    function onHotClick(e) {
        var btn = e.target && e.target.closest ? e.target.closest('button[data-lat]') : null;
        if (!btn || !map) return;
        map.setView([+btn.dataset.lat, +btn.dataset.lon], 10);
        if ($('map').scrollIntoView && window.innerWidth <= 900) $('map').scrollIntoView({ behavior: 'smooth', block: 'center' });
    }

    // ── 報表渲染 ──────────────────────────────────────────
    function renderReport(report) {
        plotHotspots(report.hotspots || []);
        renderHero(report);
        renderWhere(report);
        renderCharts(report);
        renderWeeks();

        $('updateInfo').textContent =
            T('報表區間（UTC）：', 'Period (UTC): ') + report.start + ' ～ ' + report.end +
            T('　熱區 ', ' · ') + (report.hotspots || []).length +
            T(' 格　產生於 ', ' cells · generated ') +
            new Date(report.generated_at).toLocaleString();

        $('reportBody').style.display = '';
        $('pendingNotice').style.display = 'none';
    }

    function selectPeriod(kind, label) {
        current = { kind: kind, label: label };
        renderPeriodList();
        $('dataStatus').textContent = T('載入中...', 'Loading...');
        fetch('reports/' + kind + '/' + label + '.json?' + Date.now())
            .then(function (r) {
                if (!r.ok) throw new Error('HTTP ' + r.status);
                return r.json();
            })
            .then(function (d) {
                cached = d;
                renderReport(d);
                fitToHotspots(d.hotspots);
                $('dataStatus').textContent = '✅';
            })
            .catch(function (e) {
                console.error('Report load failed:', e);
                $('dataStatus').textContent = T('❌ 載入失敗', '❌ Load failed');
            });
    }

    function showPending() {
        $('reportBody').style.display = 'none';
        $('pendingNotice').style.display = '';
        $('heroTitle').textContent = T('第一份彙整報表尚未產生', 'The first aggregated report is not out yet');
        $('dataStatus').textContent = T('⏳ 尚未產生', '⏳ Pending');
    }

    // 預設看「結束日最新」的那一期：月中時最新的完整週報比上個月的月報新
    // （12-21 打開頁面看到的是 11 月月報，W51 已經出來了）。同一天結束時月報優先
    // ——統計頁看的是較長的時間尺度。只有滿 7 天的週報算數，月初不完整的週不搶預設。
    function pickDefaultPeriod(m) {
        var cands = m.monthly.map(function (e) { return { kind: 'monthly', key: e.month, end: e.end || '' }; })
            .concat(m.weekly.filter(function (e) { return (e.days_covered || 0) >= 7; })
                .map(function (e) { return { kind: 'weekly', key: e.week, end: e.end || '' }; }));
        cands.sort(function (a, b) {
            if (a.end !== b.end) return a.end < b.end ? 1 : -1;
            return a.kind === 'monthly' ? -1 : (b.kind === 'monthly' ? 1 : 0);
        });
        if (cands.length) return cands[0];
        if (m.weekly.length) return { kind: 'weekly', key: m.weekly[0].week };
        return null;
    }

    function loadManifest() {
        fetch(MANIFEST_URL + '?' + Date.now())
            .then(function (r) {
                if (!r.ok) throw new Error('HTTP ' + r.status);
                return r.json();
            })
            .then(function (m) {
                manifest = { weekly: m.weekly || [], monthly: m.monthly || [] };
                renderPeriodList();
                var def = pickDefaultPeriod(manifest);
                if (def) selectPeriod(def.kind, def.key);
                else showPending();
            })
            .catch(function () { showPending(); });
    }

    document.addEventListener('DOMContentLoaded', function () {
        initMap();
        $('periodListWeekly').addEventListener('click', onChipClick);
        $('periodListMonthly').addEventListener('click', onChipClick);
        $('hotList').addEventListener('click', onHotClick);
        loadManifest();
    });
    // 語言切換：標題、句子、chips、popup 與圖表標籤都是動態字串，需重繪
    window.addEventListener('langchange', function () {
        renderPeriodList();
        if (cached) renderReport(cached);
    });
})();
