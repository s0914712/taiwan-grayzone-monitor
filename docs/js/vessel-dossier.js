/**
 * 船舶卷宗 vessel.html — 一艘船的航跡、海纜距離、身分、旁靠與衛星紀錄併成一頁。
 *
 * 資料：
 *   dossiers/<MMSI%13>.json 卷宗列（src/build_dossiers.py，analyze_suspicious 每輪寫）
 *   dossiers/index.json    目錄（無 ?mmsi= 時）
 *   Supabase vessel_routes 航跡（js/vessel-routes-source.js）
 *   taiwan_cables.json     海纜路由（地圖 + 逐點距海纜距離）
 *   cable_warnings.json    海纜接近預警（shadow，本輪快照）
 *
 * 判讀全在後端；這裡只負責呈現，唯一的計算是逐點「距最近海纜」——後端只存
 * 最小距離與徘徊事件，畫時間序列要每個航跡點的距離。所有 AIS 字串一律 esc()。
 */
var VesselDossier = (function () {
    'use strict';

    var SITE = 'https://s0914712.github.io/taiwan-grayzone-monitor/';
    var CABLE_KM = 5;          // 與威脅評分 CABLE_PROXIMITY_KM 相同
    var SLOW_KN = 5;           // 與 CABLE_LOITER_MAX_KNOTS 相同
    var GAP_HOURS = 6;         // 航跡斷點：超過就不連線
    var KM_AXIS_MAX = 30;      // 距離軸上限：遠離海纜的點（上百公里）會把 0–5km 的細節壓扁
    var DIR_LIMIT = 300;

    // ───────────────────────── 純函式（tests/vessel-dossier-smoke.js） ─────────────────────────

    function isZh() {
        return typeof i18n === 'undefined' || typeof i18n.getLang !== 'function' || i18n.getLang() !== 'en';
    }
    function T(zh, en) { return isZh() ? zh : en; }

    function esc(s) {
        return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
            return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
        });
    }

    var TYPE_LABELS = {
        cargo: ['貨輪', 'cargo ship'], tanker: ['油輪', 'tanker'], lng: ['液化天然氣船', 'LNG carrier'],
        fishing: ['漁船', 'fishing vessel'], passenger: ['客輪', 'passenger ship'],
        high_speed: ['高速船', 'high-speed craft'], special: ['特種船', 'special craft'],
        coastguard: ['中國海警船', 'China Coast Guard vessel'], msa: ['中國海巡船', 'China MSA patrol vessel'],
        rescue: ['中國海救船', 'China rescue vessel'], research: ['中國科研船', 'Chinese research vessel'],
        other: ['船舶', 'vessel'], unknown: ['船舶', 'vessel']
    };
    var GOV = { coastguard: 1, msa: 1, rescue: 1, research: 1 };
    var LEVELS = {
        critical: ['極高風險', 'Critical'], high: ['高風險', 'High risk'],
        medium: ['中度', 'Medium'], normal: ['低', 'Low']
    };

    function typeLabel(t) {
        var l = TYPE_LABELS[t] || TYPE_LABELS.unknown;
        return isZh() ? l[0] : l[1];
    }
    function levelLabel(l) {
        var x = LEVELS[l] || LEVELS.normal;
        return isZh() ? x[0] : x[1];
    }

    /** ?mmsi= 只收純數字（5–9 位；無效 MMSI 也是數字），其餘當作沒給。 */
    function parseMmsi(search) {
        var m = /[?&]mmsi=([^&#]*)/.exec(search || '');
        var v = m ? decodeURIComponent(m[1]).trim() : '';
        return /^\d{5,9}$/.test(v) ? v : null;
    }

    /** 與 src/build_dossiers.shard_of 同一公式：int(MMSI) % 13（MMSI 常以 000 結尾，不能用末碼）。 */
    function shardOf(mmsi) {
        var s = String(mmsi || '');
        return /^\d+$/.test(s) ? String(parseInt(s, 10) % 13) : '0';
    }

    function flagOf(mmsi) {
        return (typeof MapData !== 'undefined' && MapData.getMidFlag) ? MapData.getMidFlag(String(mmsi)) : null;
    }

    function round(x, d) {
        if (x == null || isNaN(x)) return null;
        var p = Math.pow(10, d || 0);
        return Math.round(x * p) / p;
    }

    /** ISO → 'YYYY-MM-DD HH:MM'（UTC+8）。引用要能跨語言對照，所以兩種語言都用同一時區。 */
    function fmtTime(iso, dateOnly) {
        var t = Date.parse(iso);
        if (isNaN(t)) return '—';
        var d = new Date(t + 8 * 3600e3);
        var p = function (n) { return (n < 10 ? '0' : '') + n; };
        var day = d.getUTCFullYear() + '-' + p(d.getUTCMonth() + 1) + '-' + p(d.getUTCDate());
        return dateOnly ? day : day + ' ' + p(d.getUTCHours()) + ':' + p(d.getUTCMinutes());
    }

    // ── 海纜幾何 ──
    /** GeoJSON → [{slug, name, color, lines:[[[lat,lon],…]], bbox}] */
    function cableLines(geojson) {
        var out = [];
        ((geojson && geojson.features) || []).forEach(function (f) {
            var g = f.geometry || {};
            var parts = g.type === 'MultiLineString' ? g.coordinates : g.type === 'LineString' ? [g.coordinates] : [];
            var lines = [], b = [90, 180, -90, -180];
            parts.forEach(function (line) {
                var pts = (line || []).map(function (c) { return [c[1], c[0]]; });
                pts.forEach(function (p) {
                    b[0] = Math.min(b[0], p[0]); b[1] = Math.min(b[1], p[1]);
                    b[2] = Math.max(b[2], p[0]); b[3] = Math.max(b[3], p[1]);
                });
                if (pts.length > 1) lines.push(pts);
            });
            var p = f.properties || {};
            if (lines.length) out.push({ slug: p.slug, name: p.name || p.slug, color: p.color, lines: lines, bbox: b });
        });
        return out;
    }

    /** 點到線段距離（km），以點所在緯度做等距投影 —— 數十公里內誤差可忽略。 */
    function pointSegKm(lat, lon, a, b) {
        var kx = 111.32 * Math.cos(lat * Math.PI / 180), ky = 110.57;
        var ax = (a[1] - lon) * kx, ay = (a[0] - lat) * ky;
        var bx = (b[1] - lon) * kx, by = (b[0] - lat) * ky;
        var dx = bx - ax, dy = by - ay, len2 = dx * dx + dy * dy;
        var t = len2 ? Math.max(0, Math.min(1, -(ax * dx + ay * dy) / len2)) : 0;
        var x = ax + t * dx, y = ay + t * dy;
        return Math.sqrt(x * x + y * y);
    }

    /** 最近海纜 {km, slug, name}；bbox 外擴 ~0.5° 預篩，全部篩掉時回 null（遠離所有海纜）。 */
    function nearestCable(lat, lon, cables) {
        var best = null, pad = 0.5;
        (cables || []).forEach(function (c) {
            var b = c.bbox;
            if (lat < b[0] - pad || lat > b[2] + pad || lon < b[1] - pad || lon > b[3] + pad) return;
            c.lines.forEach(function (pts) {
                for (var i = 1; i < pts.length; i++) {
                    var d = pointSegKm(lat, lon, pts[i - 1], pts[i]);
                    if (!best || d < best.km) best = { km: d, slug: c.slug, name: c.name };
                }
            });
        });
        return best;
    }

    /** 航跡 → [{t(ms), km|null, kn, near, slow}]；只算 0.5° 預篩內的海纜。 */
    function distanceSeries(track, cables) {
        return (track || []).map(function (p) {
            var n = nearestCable(p.lat, p.lon, cables);
            var km = n ? round(n.km, 2) : null;
            var kn = p.speed == null ? null : +p.speed;
            return {
                t: Date.parse(p.t), km: km, kn: kn, slug: n ? n.slug : null,
                near: km != null && km <= CABLE_KM,
                slow: km != null && km <= CABLE_KM && kn != null && kn < SLOW_KN
            };
        }).filter(function (r) { return !isNaN(r.t); });
    }

    /** 相鄰兩點相隔 >GAP_HOURS 時插入 null，圖上斷開而不是一條假的直線。 */
    function withGaps(series, key) {
        var out = [];
        series.forEach(function (r, i) {
            if (i && r.t - series[i - 1].t > GAP_HOURS * 3600e3) out.push({ x: (r.t + series[i - 1].t) / 2, y: null });
            out.push({ x: r.t, y: r[key] });
        });
        return out;
    }

    function cableName(slug, names) {
        return (names && names[slug]) || slug || '';
    }

    /** 後端中文旗標寫的是海纜 slug（英文旗標才換成名稱）→ 顯示前換成名稱；長的先換，避免子字串誤換。 */
    function prettifyFlag(text, names) {
        var out = String(text || '');
        Object.keys(names || {}).sort(function (a, b) { return b.length - a.length; }).forEach(function (slug) {
            if (slug && names[slug] && out.indexOf(slug) >= 0) out = out.split(slug).join(names[slug]);
        });
        return out;
    }

    /** IMO 號碼：7 位數且檢查碼正確（前 6 位依序乘 7..2 加總，個位數＝第 7 位）。 */
    function imoValid(imo) {
        var s = String(imo || '');
        if (!/^\d{7}$/.test(s)) return false;
        var sum = 0;
        for (var i = 0; i < 6; i++) sum += (+s.charAt(i)) * (7 - i);
        return sum % 10 === +s.charAt(6);
    }

    /**
     * 導言要點名的海纜：只在後端列出的海纜（cable.cables）裡挑 —— 前端圖層與評分引擎的圖層不同，
     * 不限制的話導言會點名一條評分旗標裡沒有的海纜。挑「低速且最靠近」的那條，沒有低速點就挑最靠近的；
     * 沒有航跡才用後端清單第一條。
     */
    function primaryCable(track, row, cables) {
        var listed = (row && row.cable && row.cable.cables) || [];
        var pool = (cables || []).filter(function (c) { return listed.indexOf(c.slug) >= 0; });
        if (!pool.length) return listed[0];
        var best = null;
        (track || []).forEach(function (p) {
            var n = nearestCable(p.lat, p.lon, pool);
            if (!n) return;
            var slow = n.km <= CABLE_KM && p.speed != null && +p.speed < SLOW_KN;
            var rank = (slow ? 0 : 1e6) + n.km;
            if (!best || rank < best.rank) best = { rank: rank, slug: n.slug };
        });
        return best ? best.slug : listed[0];
    }

    function identityCount(row) {
        var ids = (row && row.identity) || [];
        for (var i = 0; i < ids.length; i++) {
            if (ids[i].type === 'identity_change' && ids[i].count) return +ids[i].count;
        }
        return Math.max(0, ((row && row.names) || []).length - 1);
    }

    function stsPartners(row) {
        var s = {};
        ((row && row.sts) || []).forEach(function (e) { if (e.partner && e.partner.mmsi) s[e.partner.mmsi] = 1; });
        return Object.keys(s).length;
    }

    function article(word) { return /^[aeiou]/i.test(word) ? 'An ' : 'A '; }

    /** 資料組成的導言。每個子句都有數字支撐，欄位缺漏就整句省略。 */
    /** 英文海纜名：本身已含 Cable/System 就不再補 "cable"（避免 "…Cable System cable"）。 */
    function cableEn(name) {
        return 'the ' + name + (/\b(cable|system)\b/i.test(name) ? '' : ' cable');
    }

    function leadSentence(row, names, slug) {
        var zh = isZh();
        var flag = GOV[row.type] ? null : flagOf(row.mmsi);
        var tl = typeLabel(row.type);
        var s = row.sanction;
        var progs = s && (s.programs || []).length ? s.programs : null;
        // 制裁是身分屬性，不是「近 14 天」的行為 → 併進主詞，不佔子句名額
        var subject;
        if (zh) {
            var attrs = [];
            if (flag) attrs.push('懸掛' + flag + '旗');
            if (progs) attrs.push('列在 ' + progs.join('、') + ' 制裁名單上');
            subject = '這艘' + (attrs.length ? attrs.join('、') + '的' : '') + tl;
        } else {
            var head = flag ? flag + '-flagged ' + tl : tl;
            subject = article(head) + head +
                (progs ? ' on the ' + progs.join(', ') + ' sanctions list' + (progs.length > 1 ? 's' : '') : '');
        }

        var c = row.cable || {}, clauses = [];
        var firstCable = cableName(slug || (c.cables || [])[0], names);
        if (c.loiter_h >= 3 && c.min_km != null) {
            clauses.push(zh ? '在 ' + firstCable + ' 海纜 ' + round(c.min_km, 1) + ' 公里內低速停留 ' + round(c.loiter_h, 1) + ' 小時'
                : 'loitered at low speed for ' + round(c.loiter_h, 1) + ' hours within ' + round(c.min_km, 1) + ' km of ' + cableEn(firstCable));
        } else if (c.min_km != null && c.min_km <= CABLE_KM) {
            clauses.push(zh ? '曾駛近 ' + firstCable + ' 海纜 ' + round(c.min_km, 1) + ' 公里'
                : 'came within ' + round(c.min_km, 1) + ' km of ' + cableEn(firstCable));
        }
        var idn = identityCount(row);
        if (idn >= 2) clauses.push(zh ? idn + ' 次變更身分' : 'changed its identity ' + idn + ' times');
        var sts = (row.sts || []).length;
        if (sts) {
            var k = stsPartners(row);
            clauses.push(zh ? '與 ' + k + ' 艘船旁靠 ' + sts + ' 次'
                : 'came alongside ' + k + ' vessel' + (k > 1 ? 's' : '') + ' ' + sts + ' time' + (sts > 1 ? 's' : ''));
        }
        var gov = row.gov || {};
        if ((gov.formations || []).length) {
            var h = round(gov.formations[0].hours, 1);
            clauses.push(zh ? '與其他公務船編隊航行 ' + h + ' 小時' : 'sailed in formation with other state vessels for ' + h + ' hours');
        }
        if ((gov.companions || []).length) {
            var cp = gov.companions[0];
            clauses.push(zh ? '跟著 ' + cp.anchor.name + ' 航行 ' + round(cp.hours, 1) + ' 小時'
                : 'followed ' + cp.anchor.name + ' for ' + round(cp.hours, 1) + ' hours');
        }
        if (row.offshore) clauses.push(zh ? '在離岸海域原地徘徊 ' + round(row.offshore.days, 1) + ' 天'
            : 'idled offshore for ' + round(row.offshore.days, 1) + ' days');
        clauses = clauses.slice(0, 3);

        if (!clauses.length) {
            return zh ? subject + '，近 14 天沒有' + (progs ? '其他' : '') + '顯著的異常行為紀錄。'
                : subject + (progs ? ', with no other' : ' with no') + ' notable anomalies in the past 14 days.';
        }
        if (zh) {
            var last = clauses.pop();
            return subject + '，近 14 天' + (clauses.length ? clauses.join('，') + '，並' + last : last) + '。';
        }
        var tail = clauses.length > 1 ? clauses.slice(0, -1).join(', ') + ' and ' + clauses[clauses.length - 1] : clauses[0];
        return subject + ' that, in the past 14 days, ' + tail + '.';
    }

    function citation(row, url) {
        var at = row.assessed_at || '';
        var year = at.slice(0, 4) || String(new Date().getUTCFullYear());
        var name = row.name || ('MMSI ' + row.mmsi);
        return isZh()
            ? '台灣灰色地帶與海底電纜監測（' + year + '）。〈' + name + '（MMSI ' + row.mmsi + '）船舶卷宗〉。評估時間 ' + fmtTime(at) + '（UTC+8）。' + url
            : 'Taiwan Gray Zone & Submarine Cable Monitor (' + year + '). "' + name + ' (MMSI ' + row.mmsi + ') vessel dossier." Assessed ' + fmtTime(at) + ' (UTC+8). ' + url;
    }

    function dossierUrl(mmsi) { return SITE + 'vessel.html?mmsi=' + encodeURIComponent(mmsi); }

    /** 目錄篩選：listed 目前高風險／gov 公務船／past 曾列入但目前未達／all。 */
    function filterIndex(vessels, filter, q) {
        q = String(q || '').trim().toUpperCase();
        return (vessels || []).filter(function (v) {
            if (filter === 'listed' && !v.listed) return false;
            if (filter === 'gov' && !GOV[v.type]) return false;
            if (filter === 'past' && (v.listed || !v.peak)) return false;
            if (!q) return true;
            return v.mmsi.indexOf(q) === 0 || String(v.name || '').toUpperCase().indexOf(q) >= 0;
        });
    }

    // ───────────────────────── 頁面狀態 ─────────────────────────
    var state = { mmsi: null, row: null, route: null, cables: null, cableNames: {}, series: null,
                  warnings: null, index: null, filter: 'listed', q: '' };
    var map = null, chart = null;
    function $(id) { return document.getElementById(id); }
    function show(id, on) { var el = $(id); if (el) el.style.display = on ? '' : 'none'; }
    function getJSON(url) {
        return fetch(url, { cache: 'no-cache' }).then(function (r) {
            if (!r.ok) throw new Error('HTTP ' + r.status);
            return r.json();
        });
    }
    function setStatus(text) { var el = $('dataStatus'); if (el) el.textContent = text; }

    // ───────────────────────── 目錄模式 ─────────────────────────
    function renderDirectory() {
        var idx = state.index;
        show('dirView', true); show('dossierView', false);
        if (!idx) return;
        var listed = idx.listed || 0, gov = (idx.vessels || []).filter(function (v) { return GOV[v.type]; }).length;
        $('heroKicker').innerHTML = T('船舶卷宗', 'Vessel dossiers');
        $('heroTitle').textContent = T(
            listed + ' 艘高風險船，一船一頁',
            listed + ' high-risk vessels, one page each');
        $('heroDek').textContent = T(
            '每一頁把同一艘船的航跡、與海底電纜的距離、身分變更、旁靠和衛星影像併在一起，評分理由逐條列出，可直接引用。另收錄 ' + gov + ' 艘中國公務船，以及過去 ' + (idx.retention_days || 30) + ' 天曾列入高風險、目前已降下來的船。',
            'Each page puts one vessel\'s track, its distance from submarine cables, identity changes, ship-to-ship meetings and satellite sightings in one place, with every scoring reason listed and a ready-made citation. Also covers ' + gov + ' Chinese state vessels and ships that were high-risk in the past ' + (idx.retention_days || 30) + ' days.');
        $('byline').textContent = T('更新時間 ', 'Updated ') + fmtTime(idx.updated_at) + ' (UTC+8)';
        $('kpis').innerHTML = '';
        $('badges').innerHTML = '';
        $('statusNote').style.display = 'none';
        document.title = T('船舶卷宗', 'Vessel dossiers') + ' | Taiwan Gray Zone & Submarine Cable Monitor';

        var counts = {
            listed: listed,
            gov: gov,
            past: (idx.vessels || []).filter(function (v) { return !v.listed && v.peak; }).length,
            all: (idx.vessels || []).length
        };
        var labels = { listed: T('目前高風險', 'High risk now'), gov: T('中國公務船', 'Chinese state vessels'),
                       past: T('曾列入', 'Previously listed'), all: T('全部', 'All') };
        $('dirFilters').innerHTML = ['listed', 'gov', 'past', 'all'].map(function (k) {
            return '<button type="button" class="chip' + (state.filter === k ? ' active' : '') + '" data-filter="' + k + '">' +
                esc(labels[k]) + ' <small>' + counts[k] + '</small></button>';
        }).join('');
        renderDirRows();
    }

    function renderDirRows() {
        var rows = filterIndex(state.index.vessels, state.filter, state.q);
        var shown = rows.slice(0, DIR_LIMIT);
        $('dirCount').textContent = rows.length > DIR_LIMIT
            ? T('符合 ' + rows.length + ' 艘，顯示前 ' + DIR_LIMIT + ' 艘（用名稱或 MMSI 搜尋可縮小範圍）',
                rows.length + ' matches; showing the first ' + DIR_LIMIT + ' (search by name or MMSI to narrow)')
            : T('符合 ' + rows.length + ' 艘', rows.length + ' matches');
        $('dirBody').innerHTML = shown.map(function (v) {
            var flag = flagOf(v.mmsi) || '—';
            var score = v.listed || !v.peak ? v.score : v.score + ' <small>(' + T('峰值 ', 'peak ') + v.peak + ')</small>';
            return '<tr' + (v.active ? '' : ' class="inactive"') + '>' +
                '<td><a href="vessel.html?mmsi=' + esc(v.mmsi) + '"><b>' + esc(v.name || '—') + '</b></a>' +
                (v.sanctioned ? ' <span class="tag pink">' + T('制裁', 'Sanctioned') + '</span>' : '') + '</td>' +
                '<td class="mono">' + esc(v.mmsi) + '</td>' +
                '<td>' + esc(flag) + '</td>' +
                '<td>' + esc(typeLabel(v.type)) + '</td>' +
                '<td class="num"><span class="lvl ' + esc(v.level) + '">' + score + '</span></td>' +
                '<td class="num">' + (v.sts || '') + '</td>' +
                '<td class="num">' + (v.sat || '') + '</td>' +
                '<td class="mono">' + (v.last_seen ? fmtTime(v.last_seen, true) : '—') + '</td></tr>';
        }).join('') || '<tr><td colspan="8" class="empty-cell">' + T('沒有符合的船', 'No matching vessels') + '</td></tr>';
    }

    function wireDirectory() {
        $('dirFilters').addEventListener('click', function (e) {
            var b = e.target.closest('button[data-filter]');
            if (!b) return;
            state.filter = b.getAttribute('data-filter');
            renderDirectory();
        });
        $('dirSearch').addEventListener('input', function (e) {
            state.q = e.target.value;
            var m = /^\s*(\d{9})\s*$/.exec(state.q);
            if (m && filterIndex(state.index.vessels, 'all', m[1]).length === 0) {
                $('dirCount').innerHTML = T('沒有這艘船的卷宗。', 'No dossier for this vessel. ') +
                    ' <a href="vessel.html?mmsi=' + m[1] + '">' + T('仍可查看它的航跡 →', 'View its track anyway →') + '</a>';
                $('dirBody').innerHTML = '';
                return;
            }
            renderDirRows();
        });
    }

    // ───────────────────────── 卷宗模式 ─────────────────────────
    function kpi(value, label, cls) {
        return '<div' + (cls ? ' class="' + cls + '"' : '') + '><b>' + value + '</b>' + label + '</div>';
    }

    function renderHero() {
        var row = state.row, m = state.mmsi;
        $('heroKicker').innerHTML = T('船舶卷宗', 'Vessel dossier') + ' · MMSI <span class="mono">' + esc(m) + '</span>';
        if (!row) {
            var name = state.route && state.route.name;
            $('heroTitle').textContent = name || ('MMSI ' + m);
            $('heroDek').textContent = T(
                '這艘船沒有卷宗：過去 30 天它的威脅評分從未達到 8 分，也不是中國公務船。' + (state.route ? '下方仍列出它近期的航跡與距海纜距離。' : '本站目前也查不到它的航跡。'),
                'There is no dossier for this vessel: its threat score has not reached 8 in the past 30 days and it is not a Chinese state vessel. ' + (state.route ? 'Its recent track and cable distance are still shown below.' : 'No recent track is available either.'));
            $('badges').innerHTML = flagOf(m) ? '<span class="tag">' + esc(flagOf(m)) + '</span>' : '';
            $('kpis').innerHTML = '';
            $('statusNote').style.display = 'none';
            $('byline').textContent = '';
            document.title = (name || 'MMSI ' + m) + ' | ' + T('船舶卷宗', 'Vessel dossier');
            return;
        }
        var flag = flagOf(row.mmsi);
        $('heroTitle').textContent = row.name || ('MMSI ' + row.mmsi);
        $('badges').innerHTML =
            '<span class="lvl ' + esc(row.level) + '">' + esc(levelLabel(row.level)) + ' · ' + row.score + T(' 分', ' pts') + '</span>' +
            (flag ? '<span class="tag">' + esc(flag) + '</span>' : '') +
            '<span class="tag">' + esc(typeLabel(row.type)) + '</span>' +
            (imoValid(row.imo) ? '<span class="tag mono">IMO ' + esc(row.imo) + '</span>' : '') +
            (row.callsign ? '<span class="tag mono">' + T('呼號 ', 'Call sign ') + esc(row.callsign) + '</span>' : '') +
            (row.sanction ? '<span class="tag pink">' + T('制裁名單', 'Sanctioned') + '</span>' : '');
        $('heroDek').textContent = leadSentence(row, state.cableNames, primaryCable(state.route && state.route.track, row, state.cables));

        var note = '';
        if (row.active === false) {
            note = T('這艘船 14 天內沒有再出現在 AIS 上。以下是最後一次評估（' + fmtTime(row.assessed_at) + '），之後不再更新；卷宗保留到最後收錄後 30 天。',
                'This vessel has not appeared on AIS in the past 14 days. What follows is its last assessment (' + fmtTime(row.assessed_at) + ' UTC+8), no longer updated; the dossier is kept for 30 days after it was last listed.');
        } else if (!row.listed && row.peak) {
            note = T('目前分數 ' + row.score + '，未達高風險門檻 8 分。它在 ' + fmtTime(row.peak.at, true) + ' 曾到 ' + row.peak.score + ' 分，最後一次列入高風險是 ' + fmtTime(row.last_listed, true) + '。',
                'Current score ' + row.score + ', below the high-risk threshold of 8. It peaked at ' + row.peak.score + ' on ' + fmtTime(row.peak.at, true) + ' and was last listed as high risk on ' + fmtTime(row.last_listed, true) + '.');
        } else if (!row.listed && GOV[row.type]) {
            note = T('中國公務船一律收錄追蹤；分數 ' + row.score + ' 分未達高風險門檻，不代表行為可疑。',
                'Chinese state vessels are always tracked; a score of ' + row.score + ' is below the high-risk threshold and does not by itself indicate suspicious behaviour.');
        }
        $('statusNote').textContent = note;
        $('statusNote').style.display = note ? '' : 'none';

        var c = row.cable || {};
        var peak = row.peak && row.peak.score > row.score ? T('峰值 ', 'peak ') + row.peak.score : T('門檻 8 分', 'threshold 8');
        $('kpis').innerHTML =
            kpi(row.score, T('威脅評分', 'Threat score') + '<span class="sub">' + peak + '</span>', row.listed ? 'hot' : '') +
            kpi(c.min_km != null ? round(c.min_km, 1) + '<small> km</small>' : '—', T('離海纜最近', 'Closest to a cable')) +
            kpi(round(c.loiter_h || 0, 1) + '<small> h</small>', T('最長一次海纜旁低速停留', 'Longest slow stay by a cable') +
                '<span class="sub">' + T('滿 3 小時才計分', 'scores from 3 h') + '</span>', c.loiter_h >= 3 ? 'hot' : '') +
            kpi(identityCount(row), T('身分變更', 'Identity changes'), identityCount(row) >= 2 ? 'hot' : '') +
            kpi((row.sts || []).length, T('旁靠', 'Ship-to-ship meetings')) +
            kpi((row.sat || []).length, T('衛星看到', 'Satellite sightings'));
        $('byline').innerHTML = T('評估時間 ', 'Assessed ') + fmtTime(row.assessed_at) + ' (UTC+8)' +
            (row.first_listed ? ' · ' + T('首次列入高風險 ', 'first listed ') + fmtTime(row.first_listed, true) : '') +
            ' · ' + T('近 14 天 AIS 快照 ', 'AIS snapshots in 14 days: ') + (row.snapshots || 0);
        document.title = (row.name || 'MMSI ' + row.mmsi) + ' (MMSI ' + row.mmsi + ') | ' + T('船舶卷宗', 'Vessel dossier');
    }

    function renderReasons() {
        var row = state.row;
        show('secReasons', !!row);
        if (!row) return;
        var flags = (typeof i18n !== 'undefined' && i18n.flagsOf) ? i18n.flagsOf(row) : row.flags || [];
        $('reasonList').innerHTML = flags.length
            ? flags.map(function (f) { return '<li>' + esc(prettifyFlag(f, state.cableNames)) + '</li>'; }).join('')
            : '<li class="muted">' + T('沒有觸發任何評分指標。', 'No scoring indicator triggered.') + '</li>';
        var mult = row.mult != null && row.mult !== 1
            ? T('「' + typeLabel(row.type) + '」的行為分數乘以 ' + row.mult + '（小船拖錨扯斷海纜的風險較低）；身分、制裁、偽冒、旁靠等指標不打折。',
                'Behavioural points for a ' + typeLabel(row.type) + ' are multiplied by ' + row.mult + ' (small craft pose less cable risk); identity, sanctions, spoofing and STS points are not discounted.')
            : '';
        $('reasonNote').textContent = T('8 分以上列為高風險、12 分以上為極高風險。', '8+ is high risk; 12+ is critical. ') + mult;

        var ev = (row.cable && row.cable.events) || [];
        $('loiterBody').innerHTML = ev.map(function (e) {
            var nc = e.lat != null ? nearestCable(e.lat, e.lon, state.cables) : null;
            return '<tr><td class="mono">' + fmtTime(e.start) + '</td><td class="num">' + round(e.hours, 1) + ' h</td>' +
                '<td>' + (nc ? esc(nc.name) + ' <small class="muted">' + round(nc.km, 1) + ' km</small>' : '—') + '</td>' +
                '<td class="num">' + (e.kn != null ? round(e.kn, 1) + ' kn' : '—') + '</td>' +
                '<td><button type="button" class="linkish" data-fly="' + e.lat + ',' + e.lon + '">' + round(e.lat, 3) + ', ' + round(e.lon, 3) + '</button></td></tr>';
        }).join('');
        show('loiterWrap', ev.length > 0);
    }

    function renderIdentity() {
        var row = state.row;
        show('secIdentity', !!row);
        if (!row) return;
        var flag = flagOf(row.mmsi);
        var facts = [
            [T('MMSI', 'MMSI'), '<span class="mono">' + esc(row.mmsi) + '</span>' + (flag ? '（' + esc(flag) + '）' : T('（MID 不在 ITU 分配表）', ' (MID not ITU-assigned)'))],
            [T('IMO', 'IMO'), row.imo ? '<span class="mono">' + esc(row.imo) + '</span>' +
                (imoValid(row.imo) ? '' : ' <span class="pink">' + T('（不是有效的 IMO 號碼）', '(not a valid IMO number)') + '</span>') : '—'],
            [T('呼號', 'Call sign'), row.callsign ? '<span class="mono">' + esc(row.callsign) + '</span>' : '—'],
            [T('AIS 船種', 'AIS type'), esc(typeLabel(row.type))]
        ];
        $('idFacts').innerHTML = facts.map(function (f) { return '<dt>' + f[0] + '</dt><dd>' + f[1] + '</dd>'; }).join('');
        $('idNames').innerHTML = (row.names || []).map(function (n) { return '<span class="tag mono">' + esc(n) + '</span>'; }).join('') || '—';

        var items = [];
        (row.identity || []).forEach(function (a) {
            var d = isZh() ? a.d : (a.d_en || a.d);
            items.push('<li><b>' + esc(d) + '</b>' + ((a.details || []).length
                ? '<ul class="details">' + a.details.map(function (x) { return '<li class="mono">' + esc(x) + '</li>'; }).join('') + '</ul>' : '') + '</li>');
        });
        $('idEvents').innerHTML = items.join('') || '<li class="muted">' + T('近 14 天沒有身分異常紀錄。', 'No identity anomalies in the past 14 days.') + '</li>';

        if ((row.aliases || []).length) {
            $('idAliases').innerHTML = T('同一個船名也出現在這些 MMSI：', 'The same name is also broadcast by: ') +
                row.aliases.map(function (a) { return '<a class="mono" href="vessel.html?mmsi=' + esc(a) + '">' + esc(a) + '</a>'; }).join('、');
            show('idAliases', true);
        } else show('idAliases', false);

        var s = row.sanction;
        if (s) {
            var progs = (s.programs || []).map(function (p) {
                var d = s.program_dates && s.program_dates[p];
                return esc(p) + (d ? ' <small>(' + esc(d) + ')</small>' : '');
            }).join('、');
            $('sanctionBox').innerHTML = '<b>' + T('制裁名單比對', 'Sanctions match') + '</b>' +
                '<p>' + T('登記船名 ', 'Registered name ') + '<span class="mono">' + esc(s.name || '—') + '</span>' +
                (s.imo ? ' · IMO <span class="mono">' + esc(s.imo) + '</span>' : '') +
                (s.flag ? ' · ' + T('登記船籍 ', 'flag ') + esc(s.flag) : '') + '</p>' +
                '<p>' + T('名單：', 'Lists: ') + progs + ' · ' + T('比對方式：', 'matched by ') + (s.matched_by === 'imo' ? 'IMO' : T('船名（信度較低）', 'name (lower confidence)')) + '</p>' +
                (row.concealment ? '<p class="pink">' + T('AIS 廣播的船名與制裁名單登記不同 —— 可能在掩蓋身分。', 'The AIS name differs from the registered name — possible identity concealment.') + '</p>' : '');
            show('sanctionBox', true);
        } else show('sanctionBox', false);
    }

    function vlink(mmsi, name) {
        return '<a href="vessel.html?mmsi=' + esc(mmsi) + '">' + esc(name || mmsi) + '</a> <span class="mono muted">' + esc(mmsi) + '</span>';
    }

    function renderSts() {
        var row = state.row, list = (row && row.sts) || [];
        var gov = (row && row.gov) || {};
        show('secSts', list.length > 0 || (gov.formations || []).length > 0 || (gov.companions || []).length > 0);
        $('stsBody').innerHTML = list.map(function (e) {
            var cls = e.cls === 'suspicious' ? '<span class="tag pink">' + T('可疑', 'Suspicious') + '</span>'
                : e.cls === 'pair_trawling' ? '<span class="tag">' + T('雙拖', 'Pair trawling') + '</span>' : '<span class="tag">' + esc(e.cls || '—') + '</span>';
            return '<tr><td class="mono">' + fmtTime(e.first) + '</td><td class="num">' + (e.hours != null ? round(e.hours, 1) + ' h' : '—') + '</td>' +
                '<td>' + vlink(e.partner.mmsi, e.partner.name) + ' <small>' + esc(typeLabel(e.partner.type)) + '</small></td>' +
                '<td>' + cls + '</td>' +
                '<td><button type="button" class="linkish" data-fly="' + e.lat + ',' + e.lon + '">' + round(e.lat, 3) + ', ' + round(e.lon, 3) + '</button></td></tr>';
        }).join('');
        show('stsWrap', list.length > 0);

        var gl = [];
        (gov.formations || []).forEach(function (f) {
            gl.push('<li><b>' + T('公務船編隊', 'State-vessel formation') + '</b> ' + fmtTime(f.first) + ' → ' + fmtTime(f.last) +
                '（' + round(f.hours, 1) + ' h）' + (f.escorted_research ? ' <span class="tag pink">' + T('護航科考', 'Escorted survey') + '</span>' : '') +
                '<br>' + T('同行：', 'With: ') + f.members.map(function (m) { return vlink(m.mmsi, m.name); }).join('、') + '</li>');
        });
        (gov.companions || []).forEach(function (c) {
            gl.push('<li><b>' + T('伴航', 'Companion') + '</b> ' + T('跟著 ', 'followed ') + vlink(c.anchor.mmsi, c.anchor.name) + ' ' +
                fmtTime(c.first) + ' → ' + fmtTime(c.last) + '（' + round(c.hours, 1) + ' h，' + T('最近 ', 'closest ') + round(c.min_km, 1) + ' km，' +
                T('移動 ', 'travelled ') + round(c.travel_km, 0) + ' km' + (c.dark_h ? '，' + T('期間斷訊 ', 'AIS off for ') + round(c.dark_h, 1) + ' h' : '') + '）</li>');
        });
        $('govList').innerHTML = gl.join('');
        show('govWrap', gl.length > 0);
    }

    function renderSat() {
        var row = state.row, sat = (row && row.sat) || [], chips = (row && row.chips) || [];
        show('secSat', sat.length > 0 || chips.length > 0);
        $('satBody').innerHTML = sat.map(function (s) {
            return '<tr><td class="mono">' + esc(s.date) + '</td><td>' + (s.sensor === 'optical' ? 'Sentinel-2 ' + T('光學', 'optical') : 'Sentinel-1 ' + T('雷達', 'radar')) + '</td>' +
                '<td class="num">' + (s.km != null ? round(s.km, 2) + ' km' : '—') + '</td><td class="num">' + (s.dt_min != null ? s.dt_min + ' ' + T('分', 'min') : '—') + '</td>' +
                '<td><button type="button" class="linkish" data-fly="' + s.lat + ',' + s.lon + '">' + s.lat + ', ' + s.lon + '</button></td></tr>';
        }).join('');
        show('satWrap', sat.length > 0);
        $('chipGrid').innerHTML = chips.map(function (c) {
            var cap = (c.sensor === 'optical' ? 'Sentinel-2' : 'Sentinel-1') + ' · ' + esc(c.acquired ? fmtTime(c.acquired) : c.date) +
                (c.found ? (c.length_m ? ' · ' + T('目標長約 ', 'target ~') + Math.round(c.length_m) + ' m' : '') : ' · ' + T('未見目標', 'no target')) +
                (c.in_window ? '' : ' · ' + T('不在旁靠時窗內', 'outside the meeting window'));
            return '<figure><img loading="lazy" src="sts_chips/' + encodeURIComponent(c.img) + '" alt="' + esc(cap) + '"><figcaption>' + cap +
                (c.partner ? '<br>' + T('旁靠對象 ', 'Partner ') + '<a class="mono" href="vessel.html?mmsi=' + esc(c.partner) + '">' + esc(c.partner) + '</a>' : '') + '</figcaption></figure>';
        }).join('');
        show('chipWrap', chips.length > 0);
    }

    function renderWarnings() {
        var w = state.warnings, m = state.mmsi;
        if (!w) { show('secWarn', false); return; }
        var a = (w.alerts || []).filter(function (x) { return String(x.mmsi) === m; })[0];
        var u = (w.unexpected_entries || []).filter(function (x) { return String(x.mmsi) === m; })[0];
        show('secWarn', !!(a || u));
        var out = [];
        if (a) out.push('<p>' + T('依過去行為推估，這艘船在 6／12／24 小時內低速進入海纜 5 公里的機率為 ',
            'Based on past behaviour, the chance it slows below 5 kn within 5 km of a cable in the next 6 / 12 / 24 h is ') +
            '<b>' + Math.round(a.p6h * 100) + '% / ' + Math.round(a.p12h * 100) + '% / ' + Math.round(a.p24h * 100) + '%</b>' +
            T('（目前距海纜 ', ' (now ') + round(a.dist_km, 1) + ' km，' + round(a.sog, 1) + ' kn）。</p>');
        // 同一機率檔的實測命中率（cable_warning.py 每輪出題、24h 後用實際航跡對答案）
        var measured = (a && typeof CableWarnings !== 'undefined')
            ? CableWarnings.measuredSentence(w.validation, a.group, a.p12h) : null;
        if (measured) out.push('<p>' + esc(measured) + '</p>');
        // 「意外入區」的異常分數（prior_p）還沒有驗證過，只寫事實，不下「非常態」的判斷
        if (u) out.push('<p>' + T('它剛低速進入海纜 5 公里內；' + round(u.prior_hours_before, 0) + ' 小時前還在 ' + round(u.prior_dist_km, 0) + ' 公里外。',
            'It has just slowed within 5 km of a cable; ' + round(u.prior_hours_before, 0) + ' h earlier it was ' + round(u.prior_dist_km, 0) + ' km away.') + '</p>');
        out.push('<p class="note">' + T('預警模型尚在觀察期（shadow），未納入評分。更新 ', 'The warning model is in shadow mode and not part of the score. Updated ') + fmtTime(w.generated_at) + ' (UTC+8)</p>');
        $('warnBody').innerHTML = out.join('');
    }

    function renderCite() {
        var row = state.row;
        show('secCite', !!row);
        if (!row) return;
        var url = dossierUrl(row.mmsi);
        $('citeText').textContent = citation(row, url);
        $('citeLink').href = url;
        $('citeLink').textContent = url;
    }

    // ── 地圖 ──
    function initMap() {
        if (map || typeof L === 'undefined' || !$('map')) return;
        map = L.map('map', { center: [24.0, 120.8], zoom: 6, scrollWheelZoom: false });
        L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}', {
            maxNativeZoom: 16, maxZoom: 18, opacity: 0.9, attribution: 'Tiles &copy; Esri'
        }).addTo(map);
        L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Reference/MapServer/tile/{z}/{y}/{x}', {
            maxNativeZoom: 16, maxZoom: 18, opacity: 0.9
        }).addTo(map);
    }

    function drawMap() {
        initMap();
        if (!map) return;
        var bounds = [];
        (state.cables || []).forEach(function (c) {
            c.lines.forEach(function (pts) {
                L.polyline(pts, { color: '#' + (c.color || '00f5ff'), weight: 1.5, opacity: 0.55 })
                    .bindTooltip(esc(c.name)).addTo(map);
            });
        });
        var track = (state.route && state.route.track) || [];
        if (track.length) {
            var seg = [], segs = [];
            track.forEach(function (p, i) {
                if (i && Date.parse(p.t) - Date.parse(track[i - 1].t) > GAP_HOURS * 3600e3) { segs.push(seg); seg = []; }
                seg.push([p.lat, p.lon]);
                bounds.push([p.lat, p.lon]);
            });
            segs.push(seg);
            segs.forEach(function (s) {
                if (s.length > 1) L.polyline(s, { color: '#7fe3ff', weight: 2.5, opacity: 0.9 }).addTo(map);
            });
            (state.series || []).forEach(function (r, i) {
                if (!r.slow) return;
                var p = track[i];
                L.circleMarker([p.lat, p.lon], { radius: 3, color: '#ff4f8b', fillColor: '#ff4f8b', fillOpacity: 0.9, weight: 0 })
                    .bindTooltip(fmtTime(p.t) + ' · ' + round(r.kn, 1) + ' kn · ' + round(r.km, 2) + ' km').addTo(map);
            });
            var last = track[track.length - 1];
            L.circleMarker([last.lat, last.lon], { radius: 7, color: '#fff', weight: 2, fillColor: '#7fe3ff', fillOpacity: 1 })
                .bindTooltip(T('最後位置 ', 'Last position ') + fmtTime(last.t)).addTo(map);
        }
        var row = state.row;
        if (row) {
            ((row.cable && row.cable.events) || []).forEach(function (e) {
                if (e.lat == null) return;
                L.circle([e.lat, e.lon], { radius: 1500, color: '#ff4f8b', weight: 2, fillOpacity: 0.12 })
                    .bindPopup(T('海纜旁低速停留 ', 'Slow near cable ') + round(e.hours, 1) + ' h<br>' + fmtTime(e.start) + ' → ' + fmtTime(e.end)).addTo(map);
                bounds.push([e.lat, e.lon]);
            });
            (row.sts || []).forEach(function (e) {
                if (e.lat == null) return;
                L.circleMarker([e.lat, e.lon], { radius: 7, color: '#ffb020', weight: 2, fillColor: '#ffb020', fillOpacity: 0.5 })
                    .bindPopup(T('旁靠 ', 'Alongside ') + esc(e.partner.name || e.partner.mmsi) + '<br>' + fmtTime(e.first) + '（' + round(e.hours, 1) + ' h）').addTo(map);
                bounds.push([e.lat, e.lon]);
            });
            (row.sat || []).forEach(function (s) {
                if (s.lat == null) return;
                L.circleMarker([s.lat, s.lon], { radius: 6, color: '#f5f07a', weight: 2, fillOpacity: 0 })
                    .bindPopup((s.sensor === 'optical' ? 'Sentinel-2' : 'Sentinel-1') + ' · ' + esc(s.date)).addTo(map);
                bounds.push([s.lat, s.lon]);
            });
            if (!track.length && row.last && row.last.lat != null) {
                L.circleMarker([row.last.lat, row.last.lon], { radius: 7, color: '#fff', weight: 2, fillColor: '#7fe3ff', fillOpacity: 1 }).addTo(map);
                bounds.push([row.last.lat, row.last.lon]);
            }
        }
        if (bounds.length) map.fitBounds(bounds, { padding: [30, 30], maxZoom: 11 });
        show('mapEmpty', !track.length);
    }

    function flyTo(lat, lon) {
        if (!map || isNaN(lat) || isNaN(lon)) return;
        map.setView([lat, lon], 11);
        $('map').scrollIntoView({ behavior: 'smooth', block: 'center' });
    }

    // ── 距海纜時間序列 ──
    function drawChart() {
        var s = state.series || [];
        show('chartWrap', s.length > 1);
        if (chart) { chart.destroy(); chart = null; }
        if (s.length < 2) return;
        var near = s.filter(function (r) { return r.near; }).length;
        var slow = s.filter(function (r) { return r.slow; }).length;
        var ns = s.filter(function (r) { return r.km != null; });
        var minKm = ns.length ? Math.min.apply(null, ns.map(function (r) { return r.km; })) : null;
        var far = minKm == null || minKm > KM_AXIS_MAX;
        $('chartLede').textContent = far
            ? T('航跡 ' + s.length + ' 個定位點，全部離海纜 ' + (minKm == null ? '50' : Math.floor(minKm)) + ' 公里以上，所以不畫距離圖。',
                s.length + ' track positions, all more than ' + (minKm == null ? '50' : Math.floor(minKm)) + ' km from any cable, so no distance chart is drawn.')
            : T('航跡 ' + s.length + ' 個定位點，' + near + ' 個在海纜 5 公里內，其中 ' + slow + ' 個航速低於 5 節（粉紅點）。最接近海纜時 ' + round(minKm, 2) + ' 公里。',
                s.length + ' track positions, ' + near + ' within 5 km of a cable, ' + slow + ' of them below 5 kn (pink). Closest approach ' + round(minKm, 2) + ' km.');
        show('chartBox', !far);
        if (far || typeof Chart === 'undefined') return;
        var dist = withGaps(s, 'km'), spd = withGaps(s, 'kn');
        var slowAt = {};
        s.forEach(function (r) { if (r.slow) slowAt[r.t] = 1; });
        var slowColors = dist.map(function (p) { return slowAt[p.x] ? '#c8306f' : 'rgba(10,127,140,0)'; });
        chart = new Chart($('distChart'), {
            type: 'line',
            data: {
                datasets: [
                    { label: T('距最近海纜 (km)', 'Distance to nearest cable (km)'), data: dist, yAxisID: 'km', borderColor: '#0a7f8c', backgroundColor: '#0a7f8c',
                      borderWidth: 2, pointRadius: 3, pointBackgroundColor: slowColors, pointBorderWidth: 0, spanGaps: false, tension: 0 },
                    { label: T('航速 (節)', 'Speed (kn)'), data: spd, yAxisID: 'kn', borderColor: '#9fb3c2', borderWidth: 1, pointRadius: 0, spanGaps: false, tension: 0 },
                    { label: T('5 公里', '5 km'), data: [{ x: s[0].t, y: CABLE_KM }, { x: s[s.length - 1].t, y: CABLE_KM }], yAxisID: 'km',
                      borderColor: '#c8306f', borderDash: [6, 4], borderWidth: 1, pointRadius: 0 }
                ]
            },
            options: {
                responsive: true, maintainAspectRatio: false, animation: false, parsing: true,
                interaction: { mode: 'nearest', axis: 'x', intersect: false },
                scales: {
                    x: { type: 'linear', min: s[0].t, max: s[s.length - 1].t, ticks: { maxTicksLimit: 8, color: '#4d6a7d', callback: function (v) { return fmtTime(new Date(v).toISOString(), true).slice(5); } },
                         grid: { color: 'rgba(16,40,58,0.06)' } },
                    km: { position: 'left', min: 0, max: KM_AXIS_MAX, title: { display: true, text: 'km', color: '#4d6a7d' }, ticks: { color: '#4d6a7d' }, grid: { color: 'rgba(16,40,58,0.08)' } },
                    kn: { position: 'right', min: 0, suggestedMax: 15, title: { display: true, text: T('節', 'kn'), color: '#4d6a7d' }, ticks: { color: '#4d6a7d' }, grid: { display: false } }
                },
                plugins: {
                    legend: { labels: { color: '#10283a', boxWidth: 14 } },
                    tooltip: { callbacks: { title: function (items) { return items.length ? fmtTime(new Date(items[0].parsed.x).toISOString()) + ' (UTC+8)' : ''; } } }
                }
            }
        });
    }

    function renderAll() {
        if (!state.mmsi) { renderDirectory(); return; }
        show('dirView', false); show('dossierView', true);
        renderHero(); renderReasons(); renderIdentity(); renderSts(); renderSat(); renderWarnings(); renderCite();
        drawChart();
    }

    function downloadJson() {
        var row = state.row;
        if (!row) return;
        var blob = new Blob([JSON.stringify({
            source: 'Taiwan Gray Zone & Submarine Cable Monitor',
            url: dossierUrl(row.mmsi), retrieved_at: new Date().toISOString(), dossier: row
        }, null, 2)], { type: 'application/json' });
        var a = document.createElement('a');
        a.href = URL.createObjectURL(blob);
        a.download = 'vessel-dossier-' + row.mmsi + '.json';
        document.body.appendChild(a); a.click(); a.remove();
    }

    function copyCite() {
        var text = $('citeText').textContent;
        var done = function () { $('citeCopy').textContent = T('已複製', 'Copied'); setTimeout(function () { $('citeCopy').textContent = T('複製引用文字', 'Copy citation'); }, 1600); };
        if (navigator.clipboard) navigator.clipboard.writeText(text).then(done, function () {});
    }

    function wireDossier() {
        document.addEventListener('click', function (e) {
            var b = e.target.closest && e.target.closest('[data-fly]');
            if (!b) return;
            var p = b.getAttribute('data-fly').split(',');
            flyTo(+p[0], +p[1]);
        });
        $('citeCopy').addEventListener('click', copyCite);
        $('jsonDownload').addEventListener('click', downloadJson);
    }

    function loadDossier(mmsi) {
        var shard = getJSON('dossiers/' + shardOf(mmsi) + '.json').then(function (d) {
            return (d && d.vessels && d.vessels[mmsi]) || null;
        }).catch(function () { return null; });
        var cables = getJSON('taiwan_cables.json').catch(function () { return null; });
        var route = (typeof VesselRouteSource !== 'undefined') ? VesselRouteSource.load(mmsi) : Promise.resolve(null);
        var warnings = getJSON('cable_warnings.json').catch(function () { return null; });
        return Promise.all([shard, cables, route, warnings]).then(function (r) {
            state.row = r[0];
            state.cables = cableLines(r[1]);
            state.cableNames = {};
            state.cables.forEach(function (c) { state.cableNames[c.slug] = c.name; });
            state.route = r[2];
            state.warnings = r[3];
            var track = (state.route && state.route.track) || [];
            state.series = distanceSeries(track, state.cables);
            setStatus(state.row ? T('評估 ', 'Assessed ') + fmtTime(state.row.assessed_at) : T('無卷宗', 'No dossier'));
            renderAll();
            drawMap();
        });
    }

    function init() {
        state.mmsi = parseMmsi(location.search);
        if (state.mmsi) {
            wireDossier();
            loadDossier(state.mmsi);
        } else {
            wireDirectory();
            getJSON('dossiers/index.json').then(function (idx) {
                state.index = idx;
                setStatus(T('更新 ', 'Updated ') + fmtTime(idx.updated_at));
                renderDirectory();
            }).catch(function () {
                show('dirView', true);
                $('heroTitle').textContent = T('卷宗資料尚未產生', 'Dossier data is not available yet');
                setStatus(T('無資料', 'No data'));
            });
        }
        window.addEventListener('langchange', renderAll);
    }

    if (typeof document !== 'undefined' && document.addEventListener && !(typeof window !== 'undefined' && window.__DOSSIER_NO_AUTO_INIT__)) {
        if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
        else init();
    }

    return {
        parseMmsi: parseMmsi, shardOf: shardOf, cableLines: cableLines, pointSegKm: pointSegKm,
        nearestCable: nearestCable, distanceSeries: distanceSeries, withGaps: withGaps,
        leadSentence: leadSentence, citation: citation, identityCount: identityCount,
        filterIndex: filterIndex, fmtTime: fmtTime, esc: esc, typeLabel: typeLabel,
        prettifyFlag: prettifyFlag, imoValid: imoValid, primaryCable: primaryCable
    };
})();
