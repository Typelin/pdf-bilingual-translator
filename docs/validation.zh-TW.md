# 驗證紀錄

[English](validation.md) · [回到 README](../README.zh-TW.md)

這裡整理各項修補的量測方式、結果和尚未涵蓋的範圍。除非另外註明，數據來自 1.1.0 發布前的開發版本；帽號修正的數據來自 1.1.1。完整數字與圖片指紋在 [measurements.json](screenshots/acceptance/measurements.json)。

## 測試文件

- **首次驗收**：20 份公開 PDF，124 頁。11 篇 arXiv 論文，加上 Python 教材、IRS 表單、SEC 公告、FDA 與 WHO 文件、CDC 統計表。逐頁對照後 20 份都不合格，共記錄 357 個缺陷：嚴重 52、主要 147、輕微 158。
- **開發回歸**：加入 FIPS 203 節選、IRS 稅務說明、*Rust vs. C for Python Libraries* 和 *NePO*，共 24 份、174 頁，全部實際翻譯。
- **保留樣本**：*Attention Is All You Need*、*Identity Mappings in Deep Residual Networks* 和 *BERT*，共 46 頁，於最後階段才翻譯。`78.781.9` 就是在 BERT 論文裡發現的，修正後重新翻譯該頁確認。
- **離線回歸**：上述 27 份、220 頁的譯文，用來比較程式改動前後的差異。

357 個缺陷沒有用同一套人工標準重新計數，因此不提供修正比例。

## 主要結果

| 項目 | 測試方式 | 結果 |
| --- | --- | --- |
| 相鄰分數 | BERT 論文第 7 頁，兩張表 42 個分數，比對 5 種輸出 | 數值與順序全部一致；78.7 與 81.9 相隔 6.55 pt |
| 表格框線 | 60 張表格離線重跑 | 文字越線警報 37 → 0 |
| 表題位置 | 同頁三張表，4 種字型 | 與表格中心的誤差都小於 0.001 pt |
| 上標間距 | ℝ 與上標 H 的起點距離 | 7.879 pt，與原稿一致 |
| 帽號配對 | 50 份舊譯文，367 頁 | 修正 13 頁上的 37 個帽號；重跑第二次沒有變動 |
| 演算法 | *A Note on Robust Biarc Computation* 第 10 頁，4 個演算法框 | 1,072 個字元全部配對，最大位移 0.03 pt |
| 引用連結 | 4 種字型 × 3 個引用 × 3 個位置 | 36/36 跳到正確頁；1.0.0 的譯文每種字型 0/3 |
| 複製程式碼 | 同一版 Chromium 複製同一段 Python | 1.0.0 無法解析；修正後 `ast.parse` 通過 |

「5 種輸出」是譯文 PDF、雙語 PDF 右欄，以及標楷體、微軟正黑體、新細明體版本，並非翻譯五次。

## 1.1.3 論文實測

8 篇公開論文全文翻譯，共 169 頁，使用 deepseek-v4.1-flash。

| 論文 | 頁數 | 測試重點 |
| --- | ---: | --- |
| [GPT-3](https://arxiv.org/abs/2005.14165) | 75 | 長文件、中斷接續、指定頁重翻 |
| [ResNet](https://arxiv.org/abs/1512.03385) | 12 | 雙欄、架構圖、密集表格 |
| [DDPM](https://arxiv.org/abs/2006.11239) | 25 | 密集公式、連續推導 |
| [APOGEE](https://arxiv.org/abs/1606.01762) | 35 | 跨頁表格、科學單位、向量圖 |
| 金融數學、電子工程、物理學、軟體工程各一篇 | 22 | 條件機率公式、電路圖、密集向量圖、統計圖 |

| 檢查項目 | 結果 |
| --- | --- |
| 原稿連結 | GPT-3 的 398 個、ResNet／DDPM／APOGEE 的 735 個、其餘四篇的 166 個，目標全部保留 |
| 雙語 PDF 的原文側 | GPT-3 以外的 94 頁，逐頁渲染與原稿相同 |
| 跨頁表格 | APOGEE 表 2 的 50 列、每列 8 欄，文字與順序一致 |
| 中斷接續 | GPT-3 從第 33 頁接續，前 32 頁渲染結果不變 |
| 指定頁重翻 | GPT-3 只重翻第 27 頁，其他 74 頁不變 |
| 換字型與匯出 | 物理學論文中向量圖密集的 2 頁，17.57 秒 → 11.34 秒（單一樣本，各量一次） |

## 離線回歸比較

用同一批 220 頁輸入比較最後一輪排版修正前後：

| 檢查項目 | 修正前 | 修正後 |
| --- | --- | --- |
| 中文字形碰撞（149,835 字） | 2 | 0 |
| 表頭錯位 | 1 | 0 |
| 數字錯欄 | 5 | 0 |
| 儲存格重疊警報 | 3 | 2 |

1,310 個數值候選中，1,256 個核對一致，40 個有歧義，14 個找不到對應。1,606 個內部連結都有目標，但沒有逐一點擊。

## 圖片對照

三聯圖由左到右是原稿、較早的輸出、後來的輸出。

- 數學：[重排前](screenshots/acceptance/math-before.png)、[向量轉置](screenshots/acceptance/math-r15.png)、[科學記號](screenshots/acceptance/notation-before-after.png)、[下標與字級](screenshots/acceptance/subscript.png)、[演算法](screenshots/acceptance/algorithms.png)
- 表格：[跨欄儲存格](screenshots/acceptance/table-before-after.png)、[兩層表頭](screenshots/acceptance/headers.png)、[單位與短欄名](screenshots/acceptance/units.png)、[兩張排行榜](screenshots/acceptance/table-live.png)、[彩色表格修正前](screenshots/acceptance/ax03-before.png)與[修正後](screenshots/acceptance/ax03-live.png)
- 文字與連結：[多欄論文](screenshots/acceptance/columns.png)、[英文斷字](screenshots/acceptance/cholesky.png)、[表內引用](screenshots/acceptance/citation-r15.png)、[W-9 表單](screenshots/acceptance/form.png)、[法律索引](screenshots/acceptance/legal.png)
- 閱讀器：[搜尋與跳轉](screenshots/acceptance/reader-search.png)、[程式碼來源頁](screenshots/acceptance/code-reader.png)、[手機尺寸](screenshots/acceptance/reader-mobile.png)、[首次啟動](screenshots/acceptance/first-start.png)

## 自動化與安裝

- 1.1.3：528 項 Python 測試，522 項通過，6 項因缺少選用樣本而略過；另有 15 項批次測試與 9 項 Node 複製測試全部通過。
- 1.1.3 與 1.1.2 的介面比對：首頁、設定與閱讀器在 1280 × 800 和 390 × 844 的截圖逐像素相同，翻譯對話框僅文字與按鈕名稱改變。
- 1.1.2 更新到 1.1.3：在隔離資料夾以 1.1.2 的更新程式實測，舊版備份、75 頁書庫文件與原稿雜湊值均正確。測試用的是發布前的候選 ZIP。
- 1.1.2：489 項 Python 測試，483 項通過，6 項因缺少選用樣本而略過；另有 15 項批次測試與 9 項 Node 複製測試全部通過。
- 1.1.2 與 1.1.1 的排版比對：3 份樣本共 79 頁，部分頁面的標題框底部收回 1–4 pt，4 頁的文字位置改變，都是引用逗號或表格名稱的修正。翻譯內容使用模擬資料，只驗證排版。
- 1.1.1：459 項 Python 測試，453 項通過，6 項因缺少選用樣本而略過（只有原始碼、沒有測試 PDF 時略過 30 項）；9 項 Node 複製測試全部通過。
- 全新資料夾安裝耗時 60.54 秒，包含 136 個套件和 182 個資源檔。實際時間依網速而定。
- 1.1.1 在程式內更新到 1.1.2：在隔離資料夾用本機更新來源實測，下載、驗證、換版與重啟都成功，書庫文件保留，程式檔與 ZIP 逐檔相同。測試用的是發布前的候選 ZIP。
- 1.1.0 在程式內更新到 1.1.1：分頁自動重新連線，書庫文件的雜湊值與更新前相同。
- 手機介面以 390 × 844 的模擬瀏覽器測試，未於實體手機測試。

## 尚未涵蓋

- 沒有偵測到表格的 169 頁，不算通過表格檢查。
- 9 個演算法框共 3,311 個字元，配對到 3,053 個。
- 離線回歸仍有小字、上下標、空括號和落單字形的警報。
- 儲存格內跨行的句子可能被拆開翻譯。已知案例是 MR60BHA2 規格書第 6 頁的 HOLD 接腳說明，1.1.1 仍會多出「此裝置」。
- 引用後的逗號屬於原文的引用標記。譯文語序改變時，逗號可能落在句子中間，例如「Espnet 工具包 [30]，訓練」。
- 窄儲存格放不下較長的譯名時，字級會縮小；行內公式的下標可能在換行時落到下一行開頭。
- 1.1.1 之前已經打亂的分式，重開文件無法還原，需要重新翻譯該頁。
- 1.1.3 的分數線、根號與 Å 修正依賴可辨識的 TeX 字型和獨立線段，不涵蓋所有公式字型或掃描圖片。
- 這些測試只檢查排版和操作，不評估翻譯語意。
