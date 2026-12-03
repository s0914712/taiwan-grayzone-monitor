# 暗船 SAR 取證報告 — 2026-12-03

## 1. 總覽

- 執行時間：2026-12-03（GitHub Actions cron 自動執行）
- 線上比對摘要：暗偵測 31491 筆、殘餘暗船 14106 筆、假暗船剔除率 55.2%
- 本輪測試：3 筆
- 成功：0 筆
- 找到亮目標：0 筆
- 失敗：3 筆

## 2. 結果總表

| 日期 | 座標 | 海域 | 法域 | 成像時刻 | 判定 | 估計長度 | 峰值比 |
|------|------|------|------|----------|------|----------|--------|
| 2026-11-29 | 23.38, 118.18 | southwest | eez | 10:16:49 | ❌ 失敗 | — | — |
| 2026-11-29 | 22.86, 117.52 | southwest | eez | 10:16:49 | ❌ 失敗 | — | — |
| 2026-11-29 | 22.79, 117.59 | southwest | eez | 10:16:49 | ❌ 失敗 | — | — |

## 3. 逐目標段落

### 2026-11-29 (23.38, 118.18)
❌ 失敗：crash: rasterio.errors.RasterioIOError: HTTP response code: 500

### 2026-11-29 (22.86, 117.52)
❌ 失敗：crash: botocore.exceptions.ClientError: An error occurred (500) when calling the ListObjectsV2 operation (reached max retries: 2): Internal Server Error

### 2026-11-29 (22.79, 117.59)
❌ 失敗：crash: rasterio.errors.RasterioIOError: Read failed. See previous exception for details.

## 4. 後續建議

- 累積統計：全歷史 974 筆（有效 969 筆），確認實體目標 124 筆（12.8%）

> 所有結果是研判線索，不是法律認定；無目標 ≠ 誤報（小型木殼漁船 RCS 低，SAR 可能拍不到）。
