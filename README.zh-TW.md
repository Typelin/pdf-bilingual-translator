<div align="center">

# PDF 雙語翻譯工具

把論文翻成**台灣繁體中文**，左右對照原文閱讀。想列印就下載原頁寬的譯文，想保留對照就把兩種語言存進同一份 PDF。

**[下載 Windows 版](https://github.com/Typelin/pdf-bilingual-translator/releases/latest)** · [English](README.md) · [使用說明](使用說明.md) · [授權](LICENSE)

Windows 10 / 11 x64 · 可攜式 · AGPL-3.0

</div>

![深色模式下左右對照英文論文與繁體中文譯文](docs/screenshots/reader-side-by-side-dark.png)

## 快速開始

1. 到 [Releases](https://github.com/Typelin/pdf-bilingual-translator/releases/latest) 下載 `pdf-bilingual-translator-v1.1.0-windows.zip`，整包解壓縮到可寫入的資料夾。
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
| 超長綜述論文（144 頁，`arXiv:2303.18223`） | 約 1 分鐘內 | 約 15–25 分鐘（實測 23 分鐘） | 約 74.3 萬 |

**開啟術語表**（同樣關閉思考、併發 8）：56 頁 FIPS 203 首批約 75 秒可讀、全部約 6.9 分鐘、約 23.7 萬 token（多 26%）；144 頁全部約 18 分鐘（1,074 秒）、約 106 萬 token，其中建術語表約 26.9 萬。兩次 144 頁實測在不同時段跑，總時間差異的原因還沒確認，不代表開術語表比較快。

> **速度提醒**：若模型支援思考強度，翻譯論文建議設為 **「關閉思考」**（開著高思考強度會讓耗時與輸出 token 增加 4–8 倍）。長論文翻到一半可隨時取消或關閉，下次接續只補翻剩下的頁面。

### 一份論文，兩種存法

**譯文 PDF** 保留原本頁寬，適合列印。**雙語 PDF** 把每頁加寬，左側原文、右側譯文，頁數和原稿相同。

![FIPS 203 名詞定義表的標楷體譯文，以及譯文 PDF 與雙語 PDF 下載選單](docs/screenshots/reader-export.png)

### 用手機接著讀

在可信任的網路上，從電腦開啟 **設定 → 手機連線**。手機連上同一個 Wi-Fi，掃描 QR Code 即可配對。閱讀期間請保持電腦和服務運作。配對裝置可以瀏覽書庫、匯入 PDF 和下載譯文。

<table>
<tr>
<td width="71%" valign="top">

**電腦書庫** · 從上次讀到的頁面繼續。

<img src="docs/screenshots/library-home.png" alt="書庫顯示最近閱讀、翻譯模型和用量" width="100%">
</td>
<td width="29%" valign="top">

**手機閱讀** · 只看譯文。

<img src="docs/screenshots/mobile-kai.png" alt="手機尺寸瀏覽器顯示 FIPS 203 的標楷體譯文" width="100%">
</td>
</tr>
</table>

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
