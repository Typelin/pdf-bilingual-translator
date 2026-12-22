<div align="center">

# PDF 雙語翻譯工具

**左邊英文原稿，右邊繁體中文，表格、公式、引用和程式碼都能照常使用。**

<a href="https://github.com/Typelin/pdf-bilingual-translator/releases/latest"><img src="https://img.shields.io/badge/%E4%B8%8B%E8%BC%89%20Windows%20%E7%89%88-4c6fff?style=for-the-badge&amp;logo=data%3Aimage%2Fsvg%2Bxml%3Bbase64%2CPHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCA0NDggNTEyIj48cGF0aCBmaWxsPSIjZmZmIiBkPSJtMCA5My43bDE4My42LTI1LjN2MTc3LjRIMHptMCAzMjQuNmwxODMuNiAyNS4zVjI2OC40SDB6bTIwMy44IDI4TDQ0OCA0ODBWMjY4LjRIMjAzLjh6bTAtMzgwLjZ2MTgwLjFINDQ4VjMyeiIvPjwvc3ZnPg%3D%3D" alt="下載 Windows 版"></a>

<a href="https://github.com/Typelin/pdf-bilingual-translator/releases/latest"><img src="https://img.shields.io/github/v/release/Typelin/pdf-bilingual-translator?style=flat&amp;label=%E7%89%88%E6%9C%AC&amp;color=4c6fff&amp;logo=github&amp;logoColor=white" alt="版本"></a>
<a href="#快速開始"><img src="https://img.shields.io/badge/Windows-10%20%7C%2011%20x64-0078d4?style=flat&amp;logo=data%3Aimage%2Fsvg%2Bxml%3Bbase64%2CPHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCA0NDggNTEyIj48cGF0aCBmaWxsPSIjZmZmIiBkPSJtMCA5My43bDE4My42LTI1LjN2MTc3LjRIMHptMCAzMjQuNmwxODMuNiAyNS4zVjI2OC40SDB6bTIwMy44IDI4TDQ0OCA0ODBWMjY4LjRIMjAzLjh6bTAtMzgwLjZ2MTgwLjFINDQ4VjMyeiIvPjwvc3ZnPg%3D%3D" alt="Windows 10 | 11 x64"></a>
<p>
<img src="https://img.shields.io/badge/Python-3.12-3776ab?style=flat&amp;logo=python&amp;logoColor=white" alt="Python 3.12">
</p>
<a href="LICENSE"><img src="https://img.shields.io/badge/%E6%8E%88%E6%AC%8A-AGPL--3.0-2ea44f?style=flat&amp;logo=gnu&amp;logoColor=white" alt="AGPL-3.0"></a>

[使用說明](使用說明.md) · [開發文章](https://typelin.me/posts/pdf-bilingual-translator/) · [更新日誌](CHANGELOG.md) · [English](README.md)

</div>

![閱讀器左右對照英文論文與繁體中文譯文](docs/screenshots/reader-side-by-side-dark.png)

把英文論文或技術文件拖進來，前兩頁翻完就能開始讀。書庫和排版都在自己的電腦上處理，翻譯可以接自己的 API、本機模型，或免金鑰的 Google 渠道。目前譯為臺灣繁體中文。

## 為什麼不直接用翻譯引擎

BERT 論文的排行榜有兩個相鄰的分數：78.7 和 81.9。早期版本的譯文把它們擠成了 `78.781.9`。數字沒翻錯，讀者卻會讀到錯的資料。

本專案以 [PDFMathTranslate-next](https://github.com/PDFMathTranslate/PDFMathTranslate-next) 和 [BabelDOC](https://github.com/funstory-ai/BabelDOC) 處理版面分析與翻譯，再針對中文重排後會壞掉的地方，另外實作修補。

| 問題 | 修正前 | 修正後 |
| --- | --- | --- |
| **表格**<br>相鄰數字黏在一起 | <img src="docs/screenshots/acceptance/scores-old.png" alt="修正前：78.781.9" width="340"> | <img src="docs/screenshots/acceptance/scores-live.png" alt="修正後：78.7 與 81.9 分開" width="340"> |
| **數學式**<br>底字壓住上標 | <img src="docs/screenshots/acceptance/math-after.png" alt="修正前：ℝ 壓住 H" width="340"> | <img src="docs/screenshots/acceptance/formula-live.png" alt="修正後：恢復原稿間距" width="340"> |
| **帽號**<br>β̂ 的帽號脫落 | <img src="docs/screenshots/acceptance/hat-before.png" alt="修正前：帽號離開 β" width="340"> | <img src="docs/screenshots/acceptance/hat-after.png" alt="修正後：帽號回到 β 上方" width="340"> |
| **引用**<br>紅框是可點範圍 | <img src="docs/screenshots/acceptance/citation-before-detail.png" alt="修正前：可點範圍偏離編號" width="340"> | <img src="docs/screenshots/acceptance/citation-after-detail.png" alt="修正後：可點範圍對準編號" width="340"> |
| **程式碼**<br>複製後貼上 | <img src="docs/screenshots/acceptance/v100-paste.png" alt="修正前：縮排消失" width="340"> | <img src="docs/screenshots/acceptance/r17-paste.png" alt="修正後：保留縮排與空行" width="340"> |

量測方法、測試文件和剩下的缺口都寫在[驗證紀錄](docs/validation.zh-TW.md)。

## 實際翻譯範例

左邊是原稿，右邊是工具輸出的譯文。點圖可以看大圖。

**表格**：三張表的欄位、數字與表題左右對齊。[看整頁](docs/screenshots/examples/table-side-by-side.png)

[![論文表格左右對照](docs/screenshots/examples/table-detail.png)](docs/screenshots/examples/table-detail.png)

**多行數學**：保留分數、求和、轉置與公式編號。

[![多行數學左右對照](docs/screenshots/examples/math-multiline-side-by-side.png)](docs/screenshots/examples/math-multiline-side-by-side.png)

**行內數學**：帽號、上下標和引用連結跟著中文句子走。

[![行內數學左右對照](docs/screenshots/examples/math-inline-side-by-side.png)](docs/screenshots/examples/math-inline-side-by-side.png)

**演算法**：保留行號與巢狀縮排，只翻開頭說明。

[![演算法左右對照](docs/screenshots/examples/code-side-by-side.png)](docs/screenshots/examples/code-side-by-side.png)

<sub>來源：[arXiv:2612.18528](https://arxiv.org/abs/2612.18528)、[arXiv:2301.01543](https://arxiv.org/abs/2301.01543)、[NIST FIPS 203](https://csrc.nist.gov/pubs/fips/203/final)。</sub>

## 功能

<table>
<tr>
<td width="25%" align="center" valign="top"><img src="docs/icons/read.svg" width="36" alt=""><br><b>邊翻邊讀</b><br><sub>前兩頁好了就能讀，可中斷接續</sub></td>
<td width="25%" align="center" valign="top"><img src="docs/icons/search.svg" width="36" alt=""><br><b>雙語搜尋</b><br><sub>搜英文，中文一起標亮</sub></td>
<td width="25%" align="center" valign="top"><img src="docs/icons/layout.svg" width="36" alt=""><br><b>四種閱讀方式</b><br><sub>左右、上下、原文、譯文</sub></td>
<td width="25%" align="center" valign="top"><img src="docs/icons/service.svg" width="36" alt=""><br><b>服務自己選</b><br><sub>雲端 API、本機模型或免金鑰渠道</sub></td>
</tr>
<tr>
<td width="25%" align="center" valign="top"><img src="docs/icons/font.svg" width="36" alt=""><br><b>換字型不必重翻</b><br><sub>三種中文字型，在本機重排</sub></td>
<td width="25%" align="center" valign="top"><img src="docs/icons/export.svg" width="36" alt=""><br><b>兩種 PDF</b><br><sub>原寬譯文，或左英右中的雙語版</sub></td>
<td width="25%" align="center" valign="top"><img src="docs/icons/phone.svg" width="36" alt=""><br><b>手機接續閱讀</b><br><sub>同一個 Wi-Fi 下掃碼配對</sub></td>
<td width="25%" align="center" valign="top"><img src="docs/icons/update.svg" width="36" alt=""><br><b>程式內更新</b><br><sub>核對檔案，失敗自動還原</sub></td>
</tr>
</table>

![搜尋 key 時，原文與譯文的「金鑰」同步標亮](docs/screenshots/paired-search-preview.png)

<details>
<summary>更多畫面：書庫、翻譯進度、服務設定、匯出</summary>

![書庫首頁](docs/screenshots/library-home.png)
![翻譯進行中](docs/screenshots/reader-streaming-progress.png)
![翻譯服務設定](docs/screenshots/setup-api-presets.png)
![下載譯文 PDF 或雙語 PDF](docs/screenshots/reader-export.png)

</details>

## 快速開始

1. 到 [Releases](https://github.com/Typelin/pdf-bilingual-translator/releases/latest) 下載 ZIP（約 7.1 MB），整包解壓到可寫入的資料夾。
2. 雙擊 **`啟動翻譯工具.bat`**。第一次啟動會下載執行環境、版面模型和字型，裝好約占 1.5 GB，不必另外安裝 Python。
3. 在瀏覽器選擇翻譯服務，拖入可以選取文字的 PDF。建議先翻兩頁，確認用詞和排版。
4. 用完按「設定 → 關閉服務」，或雙擊 **`關閉翻譯工具.bat`**。只關分頁的話，服務仍在背景執行。

從 1.0.x 升級需要手動覆蓋一次，步驟見[使用說明](使用說明.md#升級到新版)。1.1.0 之後可以在程式內更新。

### 選擇翻譯服務

<p>
<img src="https://img.shields.io/badge/OpenAI-412991?style=flat&amp;logo=data%3Aimage%2Fsvg%2Bxml%3Bbase64%2CPHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAyNCAyNCI%2BPHBhdGggZmlsbD0iI2ZmZiIgZD0iTTIyLjI4MiA5LjgyMWE2IDYgMCAwIDAtLjUxNi00LjkxYTYuMDUgNi4wNSAwIDAgMC02LjUxLTIuOUE2LjA2NSA2LjA2NSAwIDAgMCA0Ljk4MSA0LjE4YTYgNiAwIDAgMC0zLjk5OCAyLjlhNi4wNSA2LjA1IDAgMCAwIC43NDMgNy4wOTdhNS45OCA1Ljk4IDAgMCAwIC41MSA0LjkxMWE2LjA1IDYuMDUgMCAwIDAgNi41MTUgMi45QTYgNiAwIDAgMCAxMy4yNiAyNGE2LjA2IDYuMDYgMCAwIDAgNS43NzItNC4yMDZhNiA2IDAgMCAwIDMuOTk3LTIuOWE2LjA2IDYuMDYgMCAwIDAtLjc0Ny03LjA3M00xMy4yNiAyMi40M2E0LjQ4IDQuNDggMCAwIDEtMi44NzYtMS4wNGwuMTQxLS4wODFsNC43NzktMi43NThhLjguOCAwIDAgMCAuMzkyLS42ODF2LTYuNzM3bDIuMDIgMS4xNjhhLjA3LjA3IDAgMCAxIC4wMzguMDUydjUuNTgzYTQuNTA0IDQuNTA0IDAgMCAxLTQuNDk0IDQuNDk0TTMuNiAxOC4zMDRhNC40NyA0LjQ3IDAgMCAxLS41MzUtMy4wMTRsLjE0Mi4wODVsNC43ODMgMi43NTlhLjc3Ljc3IDAgMCAwIC43OCAwbDUuODQzLTMuMzY5djIuMzMyYS4wOC4wOCAwIDAgMS0uMDMzLjA2Mkw5Ljc0IDE5Ljk1YTQuNSA0LjUgMCAwIDEtNi4xNC0xLjY0Nk0yLjM0IDcuODk2YTQuNSA0LjUgMCAwIDEgMi4zNjYtMS45NzNWMTEuNmEuNzcuNzcgMCAwIDAgLjM4OC42NzdsNS44MTUgMy4zNTRsLTIuMDIgMS4xNjhhLjA4LjA4IDAgMCAxLS4wNzEgMGwtNC44My0yLjc4NkE0LjUwNCA0LjUwNCAwIDAgMSAyLjM0IDcuODcyem0xNi41OTcgMy44NTVsLTUuODMzLTMuMzg3TDE1LjExOSA3LjJhLjA4LjA4IDAgMCAxIC4wNzEgMGw0LjgzIDIuNzkxYTQuNDk0IDQuNDk0IDAgMCAxLS42NzYgOC4xMDV2LTUuNjc4YS43OS43OSAwIDAgMC0uNDA3LS42NjdtMi4wMS0zLjAyM2wtLjE0MS0uMDg1bC00Ljc3NC0yLjc4MmEuNzguNzggMCAwIDAtLjc4NSAwTDkuNDA5IDkuMjNWNi44OTdhLjA3LjA3IDAgMCAxIC4wMjgtLjA2MWw0LjgzLTIuNzg3YTQuNSA0LjUgMCAwIDEgNi42OCA0LjY2em0tMTIuNjQgNC4xMzVsLTIuMDItMS4xNjRhLjA4LjA4IDAgMCAxLS4wMzgtLjA1N1Y2LjA3NWE0LjUgNC41IDAgMCAxIDcuMzc1LTMuNDUzbC0uMTQyLjA4TDguNzA0IDUuNDZhLjguOCAwIDAgMC0uMzkzLjY4MXptMS4wOTctMi4zNjVsMi42MDItMS41bDIuNjA3IDEuNXYyLjk5OWwtMi41OTcgMS41bC0yLjYwNy0xLjVaIi8%2BPC9zdmc%2B" alt="OpenAI">
<img src="https://img.shields.io/badge/Gemini-4285f4?style=flat&amp;logo=googlegemini&amp;logoColor=white" alt="Gemini">
<img src="https://img.shields.io/badge/Claude-d97757?style=flat&amp;logo=claude&amp;logoColor=white" alt="Claude">
<img src="https://img.shields.io/badge/DeepSeek-4d6bfe?style=flat&amp;logo=deepseek&amp;logoColor=white" alt="DeepSeek">
<img src="https://img.shields.io/badge/Ollama-333333?style=flat&amp;logo=ollama&amp;logoColor=white" alt="Ollama">
<img src="https://img.shields.io/badge/LM%20Studio-4f46e5?style=flat&amp;logo=lmstudio&amp;logoColor=white" alt="LM Studio">
<img src="https://img.shields.io/badge/Google%20%E6%B8%A0%E9%81%93-34a853?style=flat&amp;logo=google&amp;logoColor=white" alt="Google 渠道">
</p>

| 服務 | 需要準備 | 適合 |
| --- | --- | --- |
| Google 渠道 | 不需要 | 先試用。專業詞彙要核對，請求太多會被限流 |
| OpenAI、Gemini、Claude、DeepSeek | API 金鑰 | 重視譯文品質，費用由服務商計算 |
| OpenAI 相容服務 | 網址與模型名稱 | 自架或第三方端點 |
| LM Studio、Ollama | 先啟動本機模型 | 文件不能外傳 |

> [!IMPORTANT]
> 使用雲端服務時，待翻譯的文字會送到該服務商。文件不能外傳時，請改用在自己電腦上執行的模型。API 金鑰存在 Windows 認證管理員，不會寫進設定檔。

### 速度參考

使用 OpenAI 相容 API、關閉思考、不建術語表、併發 8 的實測結果。實際速度依模型、服務商負載和電腦而定。

| 文件 | 前兩頁可讀 | 全部完成 | Token |
| --- | --- | --- | --- |
| 短論文，3–7 頁 | 15–25 秒 | 30–60 秒 | 0.7–1.3 萬 |
| NIST FIPS 203，56 頁 | 約 48 秒 | 約 6.4 分鐘 | 約 18.7 萬 |
| 綜述論文，144 頁 | 81 秒 | 約 23 分鐘 | 約 74.3 萬 |

模型支援思考強度時，建議關閉。實測開高思考會讓耗時和輸出 token 增加 4–8 倍。

## 運作方式

<p>
<img src="https://img.shields.io/badge/FastAPI-009688?style=flat&amp;logo=fastapi&amp;logoColor=white" alt="FastAPI">
<img src="https://img.shields.io/badge/PDF.js-e66000?style=flat&amp;logo=mozilla&amp;logoColor=white" alt="PDF.js">
<img src="https://img.shields.io/badge/JavaScript-b59f00?style=flat&amp;logo=javascript&amp;logoColor=white" alt="JavaScript">
<img src="https://img.shields.io/badge/PyMuPDF-3776ab?style=flat&amp;logo=python&amp;logoColor=white" alt="PyMuPDF">
<img src="https://img.shields.io/badge/BabelDOC-6e40c9?style=flat&amp;logo=github&amp;logoColor=white" alt="BabelDOC">
</p>

```mermaid
flowchart LR
    A[英文 PDF] --> B[修正版面框<br>保護公式與程式碼]
    B --> C[PDFMathTranslate-next<br>BabelDOC]
    C <--> D[雲端 API<br>或本機模型]
    C --> E[修補表格、數學式<br>字型與引用連結]
    E --> F[雙語閱讀器]
    E --> G[譯文 PDF<br>雙語 PDF]
```

| 模組 | 負責 |
| --- | --- |
| [layout_fix.py](app/layout_fix.py) | 送翻前修正版面辨識框 |
| [formula_groups.py](app/formula_groups.py)、[formula_restore.py](app/formula_restore.py) | 將整組數學式以占位字形送進排版，再還原原稿字形 |
| [table_cells.py](app/table_cells.py) | 依框線與欄界計算儲存格範圍 |
| [reflow.py](app/reflow.py)、[pdf_style.py](app/pdf_style.py) | 重排中文，修正帽號、字型、書籤與連結 |
| [code_spaces.py](app/code_spaces.py)、[reader.js](app/static/reader.js) | 還原程式碼空格，處理閱讀與複製 |
| [library.py](app/library.py)、[batching.py](app/batching.py) | 書庫、分批、排隊與續翻 |

修補時依據原稿的字形順序、字型和幾何位置，不針對個別論文寫規則。判斷不出唯一答案時保留引擎的輸出。

## 已知限制

- 純圖片的掃描檔要先做 OCR。
- 無框線的密集表格、旋轉文字和部分行內公式仍可能移位，重要內容請對照原稿。
- 儲存格裡的句子如果跨兩行，可能被分開翻譯，出現重複或多餘的字。
- 有框線和行號的演算法會照原樣保留，只翻說明句。
- 只能匯出 PDF，沒有 Word 匯出。
- 譯文由模型產生，排版測試不代表語意正確。

## 開發

```powershell
git clone https://github.com/Typelin/pdf-bilingual-translator.git
cd pdf-bilingual-translator
.\啟動翻譯工具.bat
```

啟動完成後，在專案根目錄執行測試：

```powershell
.\runtime\venv\Scripts\python.exe -I -B -X utf8 -m unittest discover -s tests
node --test tests/test_r13_reader_copy.mjs
```

部分回歸測試需要未隨專案散布的 PDF，找不到檔案時會略過。[API 整合測試](tests/api_smoke.py)要另外啟動服務和[模擬 API](tests/mock_openai.py)，參數寫在檔案開頭。

回報排版問題時，請到 [Issues](https://github.com/Typelin/pdf-bilingual-translator/issues) 附上版本、頁碼、字型，以及可以公開的樣本。請勿附上私人文件或金鑰。

**接下來**：自選目標語言、跨行儲存格合併翻譯、更穩定的無框線表格。

## 授權與致謝

採用 [AGPL-3.0](LICENSE) 授權。感謝這些專案：

- [PDFMathTranslate-next](https://github.com/PDFMathTranslate/PDFMathTranslate-next)、[BabelDOC](https://github.com/funstory-ai/BabelDOC)：版面分析、公式辨識與翻譯流程
- [PDF.js](https://github.com/mozilla/pdf.js)：瀏覽器內的 PDF 顯示
- [PyMuPDF](https://github.com/pymupdf/PyMuPDF)、[uHarfBuzz](https://github.com/harfbuzz/uharfbuzz)、[fontTools](https://github.com/fonttools/fonttools)、[FastAPI](https://fastapi.tiangolo.com/)
- [Noto Sans TC、IBM Plex Sans](https://fontsource.org/)：介面字型
- [Material Symbols](https://github.com/google/material-design-icons)：README 圖示

截圖摘自公開論文與技術文件，中文為機器翻譯示例。
