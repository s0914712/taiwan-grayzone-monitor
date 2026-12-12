import generate_dashboard as gd


def test_repair_all_dark_entries():
    import generate_dashboard as gdm
    h = {
        # 壞掉前就看過：退回首次觀測值
        '2026-10-10': {'dark_vessels': 1864, 'total_detections': 1864, 'total_is_measured': True,
                       'first_dark': 807, 'first_total': 1911, 'revisions': 5},
        # 首次看到就是壞值：刪
        '2026-11-20': {'dark_vessels': 300, 'total_detections': 300, 'total_is_measured': True,
                       'first_dark': 300, 'first_total': 300, 'revisions': 0},
        # 正常日、小樣本日、舊格式假分母：不動
        '2026-09-01': {'dark_vessels': 300, 'total_detections': 900, 'total_is_measured': True},
        '2026-11-21': {'dark_vessels': 3, 'total_detections': 3, 'total_is_measured': True},
        '2026-05-01': {'dark_vessels': 58, 'total_detections': 58},
    }
    assert gdm.repair_all_dark_entries(h) == (1, 1)
    assert '2026-11-20' not in h
    assert (h['2026-10-10']['dark_vessels'], h['2026-10-10']['total_detections'],
            h['2026-10-10']['revisions']) == (807, 1911, 0)
    assert h['2026-09-01']['dark_vessels'] == 300 and '2026-11-21' in h and '2026-05-01' in h
    assert gdm.repair_all_dark_entries(h) == (0, 0)   # 冪等
