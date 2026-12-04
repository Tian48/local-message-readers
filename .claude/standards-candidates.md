# Standards candidates

| 分類 | 一句話 | 出處 |
|---|---|---|
| 規則 | 停用清理（patch `shutil.rmtree` 等）或模擬清理失敗的測試，暫存目錄一律經注入點（如 `mkdtemp_fn`）建在 `tmp_path` 下；建在真實 `%TEMP%` 會殘留，讓 WeChat smoke 的 no-leftovers 檢查失敗 | PR #51（`ea3117b`） |
