# 暗船 SAR 取證報告 — 2026-12-09

## 1. 總覽

- 執行時間：2026-12-09（GitHub Actions cron 自動執行）
- 線上比對摘要：暗偵測 32160 筆、殘餘暗船 14577 筆、假暗船剔除率 54.7%
- 本輪測試：3 筆
- 成功：0 筆
- 找到亮目標：0 筆
- 失敗：3 筆

## 2. 結果總表

| 日期 | 座標 | 海域 | 法域 | 成像時刻 | 判定 | 估計長度 | 峰值比 |
|------|------|------|------|----------|------|----------|--------|
| 2026-11-09 | 22.3, 119.76 | southwest | eez | 21:52:08 | ❌ 失敗 | — | — |
| 2026-11-09 | 22.35, 119.5 | southwest | eez | 21:52:08 | ❌ 失敗 | — | — |
| 2026-11-09 | 23.17, 119.82 | southwest | internal_waters | 21:52:08 | ❌ 失敗 | — | — |

## 3. 逐目標段落

### 2026-11-09 (22.3, 119.76)
❌ 失敗：crash: botocore.exceptions.ClientError: An error occurred (403) when calling the ListObjectsV2 operation: Forbidden

### 2026-11-09 (22.35, 119.5)
❌ 失敗：crash: botocore.exceptions.ClientError: An error occurred (403) when calling the ListObjectsV2 operation: Forbidden

### 2026-11-09 (23.17, 119.82)
❌ 失敗：crash: botocore.exceptions.ClientError: An error occurred (500) when calling the ListObjectsV2 operation (reached max retries: 2): Internal Server Error

## 4. 後續建議

- 累積統計：全歷史 1010 筆（有效 1002 筆），確認實體目標 130 筆（13.0%）

> 所有結果是研判線索，不是法律認定；無目標 ≠ 誤報（小型木殼漁船 RCS 低，SAR 可能拍不到）。
