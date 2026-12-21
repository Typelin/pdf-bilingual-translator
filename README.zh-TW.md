<div align="center">

# PDF Bilingual Translator｜PDF 雙語翻譯工具

**輕巧可攜、可接入 API 的開源 PDF 雙語翻譯工具**<br>把學術論文與技術文件變成可搜尋、可點引用、可複製程式碼的原文／繁中對照閱讀體驗；支援自帶 API、本機模型及免金鑰 Google 渠道。

**[下載 Windows 版](https://github.com/Typelin/pdf-bilingual-translator/releases/latest)** · [English](README.md) · [使用說明](使用說明.md) · [授權](LICENSE)

Windows 10 / 11 x64 · 可攜式下載包約 7.1 MB* · AGPL-3.0 · [v1.1.1](https://github.com/Typelin/pdf-bilingual-translator/releases/tag/v1.1.1)

**目前譯為臺灣繁體中文（zh-TW）**，未來計畫支援自行指定目標語言。

<sub>*首次啟動會在程式資料夾下載獨立執行環境與約 350 MB 的版面模型、字型及相關資源；完整安裝後資料夾約 1.5 GB，不必另外安裝 Python。</sub>

</div>

![深色模式下左右對照英文論文與繁體中文譯文](docs/screenshots/reader-side-by-side-dark.png)

## 不只是接上翻譯引擎：把 PDF 修到讀得懂，也取得出來

本專案以 PDFMathTranslate-next／BabelDOC 作為版面分析與翻譯基礎；**引擎的輸出不是我們工作的終點**。公式會被壓住、表格數字會黏成一串、繁中重排後表題會跑離表格、畫面上的程式縮排也可能在複製時消失。為了讓論文真的能讀、能查、能引用、能用，我在引擎流程旁實作原生 PDF 修補與閱讀器工程，逐項找出失效的幾何條件，再用可重現的文件和量測驗收。

| 我另外處理的層次 | 不是「看起來差不多」：怎麼驗 |
| --- | --- |
| **數學排版** | 將原數學字形當成帶身分的原子群組穿過譯文排版，再依字形與繪圖障礙調整；驗證上標、括號、轉置符號及公式字元數。ℝ 與上標 H 的起點間距修回 **7.879 pt**，和原稿一致。 |
| **表格幾何與數值** | 依原稿橫線、欄界與儲存格空間修補跨欄、列高與數字邊界，不用整頁中心代替欄中心；一組 60 張表的越線警報從 **37 降到 0**。修正表 IV–VI 表題後，以四種字型重跑，中心誤差皆 **<0.001 pt**，標題區以外像素不變。 |
| **可用的文字與引用** | 讓連結點擊框隨實際重排後的文字移動；同例測 4 字型 × 3 引用 × 3 個 PDF 視圖，**36/36** 都指向正確頁面。閱讀器複製程式碼時依頁面字元位置還原縮排；同版 Chromium 的複製結果通過 Python 語法解析。 |

這些修補都不是只畫在截圖上的效果：結果會寫回一般 PDF 文字層，因此也能搜尋、選取、點連結、複製及匯出。1.1.1 也會依原稿的變數次序，修正跨行後分離的 β̂、τ̂ 與特定大寫變數帽號。無框線表格及位置受原稿限制的部分行內公式，仍列為需核對的邊界，不把引擎的所有輸出包裝成已解決。

你可以直接沿著程式看這些修補怎麼做：[數學群組識別與還原](app/formula_groups.py)、[公式還原](app/formula_restore.py)、[儲存格幾何求解](app/table_cells.py)、[PDF 字型、版面與連結修整](app/pdf_style.py)、[複製時還原程式碼縮排](app/code_spaces.py)。底層 PDFMathTranslate-next／BabelDOC 提供分析與翻譯管線；本專案是在其輸出周圍另外實作、量測與驗證上述閱讀品質修補。

<a id="繁中實翻範例"></a>
## 繁中實翻範例

左邊是英文原文，右邊是標楷體繁中譯文。這四張圖沿用既有譯文，以 v1.1.0 重發版的排版修正重新匯出。點圖可看寬 3,840 像素的原圖。

**已安裝 v1.1.0？** 可到「設定 → 軟體更新」檢查 v1.1.1。更新後重新開啟文件，即可套用行內公式的帽號修正，無須重新翻譯。

### 程式碼與縮排

[![FIPS 203 演算法 9、10 程式碼左右對照](docs/screenshots/examples/code-side-by-side.png)](docs/screenshots/examples/code-side-by-side.png)

**FIPS 203，PDF 第 35 頁（印刷第 26 頁）：** 演算法 9、10 的 29 個行號與巢狀縮排左右對齊，開頭的說明句翻成繁中。

### 多行數學

[![多行數學左右對照：殘差平方和、估計量與公式編號](docs/screenshots/examples/math-multiline-side-by-side.png)](docs/screenshots/examples/math-multiline-side-by-side.png)

**主成分迴歸，第 3 頁：** 多行公式保留向量、轉置、分數線與公式編號，周圍說明翻成繁中。

### 文內數學

[![文內數學左右對照：NTT、帽號、上下標與繁中文句](docs/screenshots/examples/math-inline-side-by-side.png)](docs/screenshots/examples/math-inline-side-by-side.png)

**FIPS 203，PDF 第 18 頁：** 文內的 `NTT`、`NTT⁻¹`、帽號、上下標與公式編號維持在句子正確位置；標題中的 `NTT` 保持黑色，正文引用仍是藍色。

### 表格

[![技術表格左右對照：欄位、排名、數字與繁中表頭](docs/screenshots/examples/table-side-by-side.png)](docs/screenshots/examples/table-side-by-side.png)

**技術論文，第 6 頁：** 表 IV 橫跨兩欄，表 V、VI 各占一欄。中文表題分別對準各自的表格中央。

## 為什麼值得打開一篇論文來試

- **先翻先讀，不必等整篇**：前兩頁完成就能開始讀；長文件可以取消後從已完成批次接續。
- **不綁單一模型或帳號**：填入自己的 API 與模型、連接 OpenAI 相容端點，或使用 LM Studio／Ollama 本機模型；也有免金鑰 Google 渠道可先試。API 費用依服務商計算。
- **不只生成另一份譯文 PDF**：閱讀器能原文／譯文並排或上下對照，搜尋兩種語言、同步標亮詞句，並從引用連結跳到來源頁。
- **重排版也能留在本機做**：原稿風格、標楷體、微軟正黑體或新細明體可以切換；不必為了換字體再次呼叫翻譯服務。
- **把程式、公式、數字讀清楚再複製**：實測多行數學與行號演算法；對程式複製結果用語法檢查驗收，也量測數值和引用。密集無框線表格與個別公式仍建議對照原文。
- **兩種 PDF 帶走**：可下載原寬譯文，也可下載左英文、右繁中的加寬雙語 PDF。

### 有數據的實作，不靠功能清單撐場

短論文實測約 15–25 秒即可讀前兩頁、30–60 秒完成；56 頁 FIPS 203 前兩頁約 48 秒可讀、全篇約 6.4 分鐘。數據會隨模型、服務商負載和本機硬體而變化，長文件的 token／費用也會增加；README 下方列出條件與限制。Windows 首次安裝目前已實跑乾淨 ZIP，下載並驗證 182 個版面資源後由 Chrome 開啟設定頁。

來源：[NIST FIPS 203](https://csrc.nist.gov/pubs/fips/203/final)、[A Note on the Variance in Principal Component Regression](https://arxiv.org/abs/2301.01543)、[技術論文表 IV–VI](https://arxiv.org/abs/2612.18528)。另見 [R17 驗收量測資料](docs/screenshots/acceptance/measurements.json)。

## 工程前後對照：程式碼、公式、表格與引用

我做這個開源工具，是想一邊讀繁中譯文，一邊直接用裡面的程式、公式和數據。初版已經可以左右對照。後來我發現，**畫面上看得到縮排，不代表貼上後還有縮排**。這成了我驗收 PDF 的方式：把它複製出來、逐欄讀回，再點一次引用。

**同一段 Python，貼上後還能通過語法檢查嗎？** 自動化測試在同一版 Chromium 開啟同一份 [Prwatech Python 速查表譯文](docs/screenshots/acceptance/code-reader.png)，從第 2 頁的 `class Student:` 選到 `asha.average()`，透過隔離剪貼簿按 Ctrl+C、Ctrl+V。兩次只更換閱讀器。

| v1.0.0 · 貼上後 | R17 · 貼上後 |
| --- | --- |
| [![初版：程式全部靠左](docs/screenshots/acceptance/v100-paste.png)](docs/screenshots/acceptance/v100-paste.png) | [![R17：縮排與空行保留](docs/screenshots/acceptance/r17-paste.png)](docs/screenshots/acceptance/r17-paste.png) |
| 8 行非空白程式全部靠左，Python 語法解析失敗。 | **4 格、8 格縮排和兩個空行保留**，`ast.parse` 通過。 |

新版依 PDF 字元位置重建程式碼縮排，判斷不明時仍用瀏覽器原生複製。[9 項複製測試](tests/test_r13_reader_copy.mjs)涵蓋行號、空行、部分選取，以及不能誤刪的數字。這裡只驗證語法，沒有執行貼上的程式。

### 一眼看出差別：公式、表格與引用

點圖放大。下表標出每張圖的來源：**只有明標 v1.0.0 的圖才是初版**。R15 至 R17 是 v1.1.0 發布前的開發輪次，量測保留當時的版本識別。正式版另修正舊排版快取更新及混合語言文件的續翻判斷。

| 讀者遇到的問題 | 修正前 | 修正後或重測 |
| --- | --- | --- |
| **公式**<br>基底壓住上標 | [![ℝ 與 H 重疊](docs/screenshots/acceptance/math-after.png)](docs/screenshots/acceptance/math-after.png)<br>舊版重排後，ℝ 向右移，壓住上標 H。 | [![上標 H 清楚可辨](docs/screenshots/acceptance/formula-live.png)](docs/screenshots/acceptance/formula-live.png)<br>R17：兩字起點相距 **7.879 pt**，與原稿一致。 |
| **排行榜**<br>兩欄讀成一個數 | [![早期實翻：`78.781.9`。](docs/screenshots/acceptance/scores-old.png)](docs/screenshots/acceptance/scores-old.png)<br>早期實翻：`78.781.9`。 | [![R17：`78.7` 和 `81.9` 相隔 **6.55 pt**，可分別擷取。](docs/screenshots/acceptance/scores-live.png)](docs/screenshots/acceptance/scores-live.png)<br>R17：`78.7` 和 `81.9` 相隔 **6.55 pt**，可分別擷取。 |
| **彩色表格**<br>色塊遮住尾字 | [![色塊蓋住列名尾端](docs/screenshots/acceptance/ax03-before.png)](docs/screenshots/acceptance/ax03-before.png)<br>舊譯文回放仍讀成 `CrossAttentionFusion1460`。 | [![列名與數字分開](docs/screenshots/acceptance/ax03-live.png)](docs/screenshots/acceptance/ax03-live.png)<br>R17 重翻第 6 頁未重現。列名到色塊相隔 **10.39 pt**，五種輸出的局部像素都與原稿一致。 |
| **引用**<br>文字和可點區錯位 | [![綠框是引用文字，紅框是可點區](docs/screenshots/acceptance/v100-broken-reference.png)](docs/screenshots/acceptance/v100-broken-reference.png)<br>v1.0.0：FIPS 203 譯文的綠框與紅框錯位，每種字體 **0/3** 命中。 | [![紅框對準引用文字](docs/screenshots/acceptance/citation-fixed.png)](docs/screenshots/acceptance/citation-fixed.png)<br>同例本機修正後，4 種字體 × 3 個引用 × 3 個位置（譯文、雙語左欄與右欄），**36/36** 指向第 50 頁。 |

### 我們拿哪些文件測？

最初的 **20 份公開 PDF、124 頁**，包括 11 篇 arXiv 論文與 9 份實務文件。論文涵蓋 Rust／CUDA、數值幾何、生物資訊、統計、量化金融、計量經濟、工程影像、凝態物理、天文、資安與軟體工程。實務文件包括 Python 教材、IRS 表單、SEC 公告、FDA／WHO 衛教及 CDC 統計表。

R13 加入 FIPS 203 節選與 3 份補測樣本，實翻 **24 份、174 頁**，再翻 3 份保留到最後才測的論文（46 頁）。R17 用這 **27 份、220 頁**的舊譯文做離線回歸，另選 **3 份文件的 5 頁重新實翻**。

[查看實驗數據、原始 20 份文件出處及截圖指紋](docs/screenshots/acceptance/measurements.json)

<details>
<summary><b>展開逐項圖證：從虛擬碼、科學記號到跨欄表頭</b></summary>

| 圖證 | 改了什麼，怎麼驗 |
| --- | --- |
| [演算法框](docs/screenshots/acceptance/algorithms.png) | R15，ax02 第 10 頁：保護行號、縮排、分數與矩陣。4 框 **1,072/1,072** 個非空白字元配對，最大位移 0.03 pt。 |
| [向量轉置](docs/screenshots/acceptance/math-r15.png) | 括號與上標一起換行。R15 的兩組轉置 T 未拆行；第 2、4 頁指定公式區在 216 dpi 比對，最大像素差 0。 |
| [科學記號](docs/screenshots/acceptance/notation-before-after.png) | 將小數點、乘號與指數當一組。R15 的 supp03 第 6 頁保留 `1.19×10⁻²`、`8.10×10⁻²`、`79,399`，新增空括號 0。 |
| [英文斷字](docs/screenshots/acceptance/cholesky.png) | R15 把 `Cholesky` 的最後一個 `y` 擠到行尾。R16 重翻同一段，單字保持完整。 |
| [跨欄儲存格](docs/screenshots/acceptance/table-before-after.png) | R15：還原跨欄 (E) 置中與末列位置。離線檢查同一批 60 張表，越線警報由 37 降至 0。 |
| [下標與字級](docs/screenshots/acceptance/subscript.png) | R15：5 列 init b_g 回到同一左邊界，字級一致為 5.98 pt。 |
| [表內引用](docs/screenshots/acceptance/citation-r15.png) | 重排後同步移動點擊框。R15 的 sealed-01 第 10 頁，14 個內部連結沒有空目標。 |
| [兩層表頭](docs/screenshots/acceptance/headers.png) | R17 的 supp03 第 7 頁，5 處 T2T 都落在兩條橫線之間，沒有壓線。 |
| [單位與短欄名](docs/screenshots/acceptance/units.png) | R17 的 supp03 第 11 頁，表 5 的 SG 位於最右欄，與相鄰欄名分開。 |
| [兩張排行榜](docs/screenshots/acceptance/table-live.png) | R17：兩表共 26 + 16 個分數，五版逐一比對數字與順序，最大邊界差小於 0.000062 pt。 |
| [搜尋與跳轉](docs/screenshots/acceptance/reader-search.png) | R17：第 6 頁原文及譯文各 4 筆。分別複製貼上列名、1460 和「平衡準確率」；點引用從 6 到 7，再點目錄到 2。 |

三聯圖依序為原稿、較早輸出、後續輸出。另見早期 [多欄論文](docs/screenshots/acceptance/columns.png)、[W-9 表單](docs/screenshots/acceptance/form.png)與[法律索引](docs/screenshots/acceptance/legal.png)的局部對照。公式可另比對[舊重排前](docs/screenshots/acceptance/math-before.png)與上表的舊重排後。

</details>

<details>
<summary><b>測試方法、未覆蓋範圍與開發手記</b></summary>

- **12/18 初版修正紀錄**：排隊與執行中的服務設定都禁止刪除；損壞 PDF 曾在 4 次拒收後留下 4 個目錄，改為先在暫存區驗證，修後抽查沒有新增殘檔。144 頁舊譯文重建導覽，115 個書籤對位；2,437 個具名引用有 2,435 個匹配，兩個譯文缺號處只保留原文連結。
- **R15**：4 份 7 頁實翻。**R17**：sealed-03 第 5、7 頁 125.4 秒，supp03 第 7、11 頁 133.1 秒，ax03 第 6 頁 88.8 秒。五版是譯文、雙語右欄、標楷體、微軟正黑體與新細明體，並非五次重翻。
- **R17 離線對照**：用同一批輸入和檢查器與重建的 `e7b1fb01` 比較。149,835 個中日韓字形碰撞 2→0，表頭錯位 1→0，數字錯欄 5→0，格內重疊警報 3→2。215 頁內容流相同，另 5 頁非空白字形順序與數量不變。1,606 個內部連結沒有空目標，不代表全部實點。
- 偵測到 66 張表，169 頁未偵測到表格，不計為驗表通過。1,310 個數值候選中，1,256 已核對、40 有歧義、14 未匹配。9 個演算法框配對 3,053/3,311 字元。回放仍有小字、上下標、空括號、子圖與落單字形警報；這些數字不衡量翻譯語意。
- **自動化**：447 項 Python、9 項 Node 通過。[全新資料夾安裝](docs/screenshots/acceptance/first-start.png)耗時 60.54 秒，136 個套件、182 個資源檔。另以 [390 × 844 模擬瀏覽器](docs/screenshots/acceptance/reader-mobile.png)解碼配對並讀到第 6 頁，未測實體手機。

</details>

## 快速開始

1. 到 [Releases](https://github.com/Typelin/pdf-bilingual-translator/releases/latest) 下載已發布的 Windows ZIP，整包解壓縮到可寫入的資料夾。
2. 雙擊 **`啟動翻譯工具.bat`**。首次啟動會安裝獨立的 Python 3.12 環境和套件，另下載約 350 MB 的版面模型、字型與相關資源。電腦不必預裝 Python 或 PowerShell 7。
3. 瀏覽器開啟後，選擇翻譯服務，拖入一份可以選取文字的 PDF。建議先翻兩頁，確認用詞與排版再翻整份。
4. 用完後按 **設定 → 關閉服務**，或雙擊 **`關閉翻譯工具.bat`**。只關閉網頁分頁，服務仍會在背景執行。

**更新**：1.1.0 起，有新版時右上角會出現提示，點開看更新內容，按「下載並更新」即可。程式會核對 SHA-256、備份舊版，新版沒起來就自動還原。從 1.0.x 升級請手動一次：先執行舊資料夾的 `關閉翻譯工具.bat`，把新 ZIP 的全部內容複製蓋過舊資料夾，保留 `data` 和 `runtime`。書庫、設定和金鑰都會沿用，不用重翻，也不會重新下載執行環境。詳見[使用說明](使用說明.md#升級到新版)與[更新日誌](CHANGELOG.md)。

**文件內容會送到哪裡？** 書庫、版面分析和 PDF 匯出都在電腦上處理。使用雲端 API 或免費 Google 渠道時，程式會把待翻譯文字送到所選服務。若文件不能外傳，請使用在自己電腦上執行的模型，並先核對服務網址。

## 如何選擇翻譯服務

| 服務 | 設定方式 | 使用前注意 |
| --- | --- | --- |
| Google 渠道 | 免金鑰 | 適合先試用，專業詞彙需要核對，大量請求可能遇到限流。 |
| OpenAI、Gemini、Claude、DeepSeek | 選擇服務商並填入 API 金鑰 | 服務支援時可列出與搜尋模型，再測試連線。費用依服務商計算。 |
| OpenAI 相容服務 | 填入 API 網址與模型 | 需要支援 Chat Completions，模型清單由服務端提供。 |
| LM Studio、Ollama | 先在電腦啟動本機模型 | 選用本機模型時，翻譯速度取決於電腦硬體。 |

金鑰存於 Windows 認證管理員。若要解除安裝並清除金鑰，請先在設定移除服務組。刪除工具資料夾也會刪除其中的書庫，請先備份。

## 閱讀與匯出

第一批兩頁翻完就能讀，後續每批翻 4、8、16 頁，之後維持每批 16 頁。取消時會保留已完成的批次。要接續翻譯，請沿用相同服務組、模型與原文語言，並保留快取。

- **搜尋與導覽**　按 **Ctrl+F** 搜尋原文和譯文，支援雙語對應詞同步標亮；可從目錄、縮圖、內文引用連結或頁碼輸入框跳頁（11 頁以上提供首頁／中間頁／末頁快捷選單）。
- **閱讀模式**　可切換左右對照、上下對照、只看原文或只看譯文。
- **譯文字體**　可選原稿風格、標楷體、微軟正黑體或新細明體，依電腦已安裝的字型而定。換字體會在本機重新排版，不會再次呼叫翻譯 API。長文件首次切換需要較多時間。
- **術語表**　預設關閉。開啟可協助統一用詞，也會增加等待時間與 token 用量。重要用詞仍需核對原文。

### 翻譯速度參考（實測數據）

實際耗時取決於所選 API 模型的回應速度、尖峰負載、是否關閉思考強度，以及本機 CPU 跑版面辨識的速度。以下為使用 OpenAI 相容 API（**關閉思考**、預設不開術語表、併發 8）的實測參考：

| 文件規模 | 首兩頁可開始閱讀 | 整份完成耗時 | 參考 Token 用量 |
| --- | --- | --- | --- |
| 短論文（3–7 頁，如 IEEE／PhysRev） | 約 15–25 秒 | 約 30–60 秒 | 約 0.7–1.3 萬 |
| 中型標準文件（56 頁，NIST FIPS 203） | 約 48 秒 | 約 6.4 分鐘 | 約 18.7 萬 |
| 超長綜述論文（144 頁，`arXiv:2303.18223`） | 81 秒 | 1,389.5 秒（約 23 分 10 秒） | 742,668 |

**開啟術語表**（同樣關閉思考、併發 8）：56 頁 FIPS 203 首批約 75 秒可讀、全部約 6.9 分鐘、約 23.7 萬 token（多 26%）；144 頁全部約 18 分鐘（1,074 秒）、約 106 萬 token，其中建術語表約 26.9 萬。兩次 144 頁實測在不同時段跑，總時間差異的原因還沒確認，不代表開術語表比較快。

> **速度提醒**：若模型支援思考強度，翻譯論文建議設為 **「關閉思考」**（開著高思考強度會讓耗時與輸出 token 增加 4–8 倍）。長論文翻到一半可隨時取消或關閉，下次接續只補翻剩下的頁面。

### 一份論文，兩種存法

**譯文 PDF** 保留原本頁寬，適合列印。**雙語 PDF** 把每頁加寬，左側原文、右側譯文，頁數和原稿相同。

![FIPS 203 名詞定義表的標楷體譯文，以及譯文 PDF 與雙語 PDF 下載選單](docs/screenshots/reader-export.png)

**手機接續閱讀**：在可信任的同一個 Wi-Fi 下，從電腦「設定 → 手機連線」掃碼配對，閱讀期間保持服務開啟。

### 雙語對照搜尋

輸入 **`key`**，左側英文和右側的**金鑰**會一起標亮。按 **Enter** 前往下一組，橘色表示目前對照的詞，黃色表示其他命中位置。搜尋會參考文件已有的術語表或內建常用詞，再比對同頁的文字位置，不會額外呼叫 API。實際能否配對取決於譯文用詞與排版。

![在 FIPS 203 搜尋 key，原文與同一列的金鑰同步以橘色標示](docs/screenshots/paired-search-preview.png)

### 硬體 Datasheet 規格表對照

除了學術論文，也能直接翻譯硬體感測器規格書。下圖為 Seeed Studio MR60BHA2 60GHz 毫米波模組技術規格書（13 頁，關閉思考實測約 46.5 秒、約 1.98 萬 token）第 6 頁接腳定義表，左右對照保留 31 列完整表格格線、接腳代號與繁中說明。

![Seeed Studio MR60BHA2 硬體規格書第 6 頁 31 列接腳定義表左右對照](docs/screenshots/datasheet-mr60bha2.png)

<details>
<summary>更多畫面 — 全文搜尋、翻譯進度與服務設定</summary>

![在原文和譯文中搜尋文字](docs/screenshots/reader-side-by-side-light.png)
![翻譯進行時查看進度與縮圖](docs/screenshots/reader-streaming-progress.png)
![選擇服務商與測試模型連線](docs/screenshots/setup-api-presets.png)

</details>

## 已知限制

- 請使用含文字層的 PDF。純圖片掃描檔需要先做 OCR。
- 有橫線框和 `1:`、`2:` 行號的演算法虛擬碼會照原樣保留，只翻說明句。內文行內公式的位置偶爾會跟原稿不同，請對照原文。
- 無框線密集表格、旋轉標註、行內程式碼、公式與引文請對照原文檢查。若翻譯模型省略了某處引用編號，譯文側不會留下錯位點擊區，可切回原文側點擊。
- 僅提供 PDF 匯出，未提供 Word 匯出或 PDF/A 認證。

## 從原始碼執行

```powershell
git clone https://github.com/Typelin/pdf-bilingual-translator.git
cd pdf-bilingual-translator
.\啟動翻譯工具.bat
```

啟動完成後，可從專案根目錄執行回歸測試。

```powershell
$python = ".\runtime\venv\Scripts\python.exe"
foreach ($suite in "test_regressions", "test_batching", "test_glossary", "test_downloads") {
    & $python -I -X utf8 ".\tests\$suite.py"
    if ($LASTEXITCODE -ne 0) { throw "$suite failed" }
}
```

[API 整合測試](tests/api_smoke.py) 需要另外啟動使用空白 `PDF_TRANSLATOR_DATA` 目錄的服務、[模擬 API](tests/mock_openai.py)，以及一份有目錄且至少 12 頁的 PDF。測試也會呼叫免費 Google 渠道，請使用公開樣本。四個必要參數請見測試檔開頭。

### 程式導覽

- [app_main.py](app/app_main.py) 提供網頁服務，[library.py](app/library.py) 管理書庫、排隊和續翻。
- [batching.py](app/batching.py) 合併段落送出翻譯，[terms.py](app/terms.py) 處理選用術語表。
- [pdf_style.py](app/pdf_style.py) 處理字型和 PDF 導覽，[pdf_merge.py](app/pdf_merge.py) 合併分批譯文並匯出兩種格式。
- [reader.js](app/static/reader.js) 顯示頁面，[search.py](app/search.py) 提供搜尋和標亮位置。

回報排版問題時，請附上版本、頁碼、字體和可公開的樣本或已遮蔽個資的截圖。請勿附上私人文件或金鑰。

## 授權與致謝

本專案採用 [GNU Affero General Public License v3.0](LICENSE)。部分截圖摘自 [NIST FIPS 203](https://doi.org/10.6028/NIST.FIPS.203) 與 Seeed Studio MR60BHA2 技術規格書，中文譯文為機器翻譯示例。

- [**PDFMathTranslate-next**](https://github.com/PDFMathTranslate/PDFMathTranslate-next) 與 [**BabelDOC**](https://github.com/funstory-ai/BabelDOC)（AGPL-3.0）— PDF 版面分析、公式辨識與翻譯管線
- [**PDF.js**](https://github.com/mozilla/pdf.js)（Apache-2.0）— 瀏覽器端 PDF 渲染與文字選取層
- [**Fontsource Noto Sans TC 與 IBM Plex Sans**](https://fontsource.org/)（SIL OFL 1.1）— 介面字體
- [**PyMuPDF**](https://github.com/pymupdf/PyMuPDF)、[**uHarfBuzz**](https://github.com/harfbuzz/uharfbuzz)、[**fontTools**](https://github.com/fonttools/fonttools) 與 [**FastAPI**](https://fastapi.tiangolo.com/)
