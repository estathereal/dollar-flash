# Daily Brief

每天早上 7:00（台北時間）自動抓取中英文 RSS，交給 Claude 精選並濃縮成英文標題＋摘要，發佈到 GitHub Pages。

## 運作方式

1. `scripts/build.py` 讀取 `feeds.json` 的來源，抓近 30 小時內、還沒看過的文章
2. 每個分類送一次給 Claude（`claude-opus-5-5`），挑出最多 10 則重點、合併重複報導、寫英文摘要
3. 結果存進 `docs/data/YYYY-MM-DD.json`；`docs/index.html` 讀這些 JSON 顯示
4. `.github/workflows/daily.yml` 每天排程執行並 commit 新資料

## 常用調整

- **增減新聞來源**：編輯 `feeds.json`
- **每類則數、時間範圍、模型**：改 `scripts/build.py` 開頭的常數
- **更新時間**：改 `daily.yml` 的 `cron`（UTC 時間）
- **手動跑一次**：GitHub → Actions → Daily news → Run workflow

## 本機測試

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python scripts/build.py --no-ai   # 不呼叫 Claude，只測抓取
python3 -m http.server 8765 --directory docs
```
