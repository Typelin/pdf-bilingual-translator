<div align="center">

# PDF Bilingual Translator

Read a paper in **Traditional Chinese (Taiwan)** alongside the original. Keep both versions in a single PDF or export the translation at the original page width.

**[Download for Windows](https://github.com/Typelin/pdf-bilingual-translator/releases/latest)** · [繁體中文](README.zh-TW.md) · [User guide (中文)](使用說明.md) · [License](LICENSE)

Windows 10 / 11 x64 · Portable · AGPL-3.0

</div>

![A technical paper and its Traditional Chinese translation in the dark, side-by-side reader](docs/screenshots/reader-side-by-side-dark.png)

## Quick start

1. Download `pdf-bilingual-translator-v1.1.0-windows.zip` from [Releases](https://github.com/Typelin/pdf-bilingual-translator/releases/latest) and extract the entire archive to a writable folder.
2. Double-click **`啟動翻譯工具.bat`**. The first launch installs a private Python 3.12 environment and downloads the layout model, fonts and supporting assets. The assets alone are about 350 MB. You do not need Python or PowerShell 7 installed.
3. Choose a translation service in the browser. Drop in a PDF with selectable text. Try two pages first to check terminology and layout before translating a long paper.
4. When finished, use **設定 → 關閉服務** or **`關閉翻譯工具.bat`**. Closing the browser tab leaves the service running.

**Updating.** From 1.1.0 on, a notice appears in the top bar when a new release is out. Open it to read the changelog and choose **下載並更新**. The app verifies the SHA-256 published by GitHub, backs up the program files and restores them if the new version does not start. To move from 1.0.x, update by hand once: run `關閉翻譯工具.bat` in the old folder, copy everything in the new ZIP over it, and keep `data` and `runtime`. The library, settings and API keys carry over, nothing needs to be translated again, and the runtime is not downloaded again. See [CHANGELOG.md](CHANGELOG.md).

**Where your text goes.** Your library, layout processing and PDF export stay on the PC. A remote provider receives text for translation, including through the free Google option. For private material, use a model running locally and check the endpoint before translating.

## Choosing a service

| Option | Setup | What to expect |
| --- | --- | --- |
| Google 渠道 | No key | Quick to try. Technical terms may need review and requests can be rate-limited. |
| OpenAI, Gemini, Claude, DeepSeek | Choose a preset and enter your API key | Search the model list where supported and test the connection. Provider charges may apply. |
| OpenAI-compatible service | Enter the base URL and model | The endpoint should support Chat Completions. Model discovery uses the models endpoint. |
| LM Studio or Ollama | Start a local model server | Translation runs on your hardware when the selected model is local. |

Keys are stored in Windows Credential Manager. Remove saved profiles before uninstalling if you want to clear their credentials. Deleting the app folder also removes the library inside it.

## Reading and exporting

The first two pages appear as soon as their batch finishes. Later batches grow to 4, 8 and then 16 pages. If you cancel, completed batches stay available. Resume with the same service, model and source language, leaving the cache enabled.

- Press **Ctrl+F** to search text in both versions with bilingual paired highlighting. Navigate via the outline, thumbnails, clickable in-document citations, or the page picker (with First / Middle / Last shortcuts on 11+ page PDFs).
- Switch between side-by-side, stacked, original-only and translation-only views.
- Choose the original style, DFKai-SB (標楷體), Microsoft JhengHei or PMingLiU when available. Changing font reflows the PDF locally without another translation request. Large files take longer on the first switch.
- The optional glossary is off by default. It can improve consistency but adds time and tokens. Check important terms against the source.

### Translation speed (measured examples)

Actual times depend on the chosen model's throughput, provider load, reasoning-effort setting, and local CPU layout analysis. Measured with an OpenAI-compatible LLM API (**reasoning off**, glossary off, concurrency 8):

| Document length | First 2 pages readable | Full document | Approx. token usage |
| --- | --- | --- | --- |
| Short paper (3–7 pages, e.g. IEEE / PhysRev) | ~15–25 s | ~30–60 s | ~7K–13K |
| Medium spec (56 pages, NIST FIPS 203) | ~48 s | ~6.4 min | ~187K |
| Long survey paper (144 pages, `arXiv:2303.18223`) | ~1 min | ~15–25 min (measured 23 min) | ~743K |

**With the glossary on** (same settings): the 56-page FIPS 203 was readable after ~75 s and finished in ~6.9 min with ~237K tokens (+26%). The 144-page paper finished in ~18 min (1,074 s) with ~1.06M tokens, ~269K of them for building the glossary. The two 144-page runs were at different times and the cause of the time difference is not confirmed; the glossary does not make translation faster.

> **Tip:** When your model supports reasoning effort, keep it set to **Off (`關閉思考`)** for paper translation—high reasoning effort can increase runtime and output tokens by 4–8×. You can cancel long papers anytime and resume only the remaining pages later.

### Two ways to keep the translation

Choose **譯文 PDF** for printing at the original width, or **雙語 PDF** for one wide page per source page with the translation on the right.

![FIPS 203 definitions in DFKai-SB, with the download menu showing both PDF formats](docs/screenshots/reader-export.png)

### Read on your phone

On the PC, enable **設定 → 手機連線** on a trusted network. Connect your phone to the same Wi-Fi and scan the QR code. Keep the PC and the service running. Paired devices can browse the library, upload PDFs and download results.

<table>
<tr>
<td width="71%" valign="top">

**Desktop library** · Resume a paper at the last page you read.

<img src="docs/screenshots/library-home.png" alt="Library with recent papers, pages, models and usage" width="100%">
</td>
<td width="29%" valign="top">

**Phone** · Translation only.

<img src="docs/screenshots/mobile-kai.png" alt="Traditional Chinese definitions from FIPS 203 in a phone-sized browser" width="100%">
</td>
</tr>
</table>

### Paired bilingual search

Search for **`key`** and step through matches with **Enter**. The orange highlights show the current English term and **金鑰** together. Other matches appear in yellow. Pairing uses an existing document glossary or a small built-in vocabulary and nearby text on the same page. It makes no additional API requests. A match depends on the wording and layout.

![Searching for key in FIPS 203 highlights key and 金鑰 on the same row](docs/screenshots/paired-search-preview.png)

### Hardware datasheet tables

Beyond academic papers, the translator handles structured hardware datasheets as well. Shown below is page 6 (31-row pin definition table) of the Seeed Studio MR60BHA2 60GHz mmWave module specification (13 pages translated in ~46.5 s, ~19.8K tokens with reasoning off), preserving grid borders, pin identifiers, and Traditional Chinese notes side by side.

![Seeed Studio MR60BHA2 datasheet page 6 pinout table translated side by side](docs/screenshots/datasheet-mr60bha2.png)

<details>
<summary>More screenshots — search, translation progress and API setup</summary>

![Searching the original and translated PDFs](docs/screenshots/reader-side-by-side-light.png)
![Early reading while later batches translate](docs/screenshots/reader-streaming-progress.png)
![Choosing a provider and testing a model](docs/screenshots/setup-api-presets.png)

</details>

## Known limits

- Use PDFs with a text layer. Image-only scans need OCR first.
- Ruled pseudocode blocks with numbered steps (`1:`, `2:`) are kept as printed; only their description line is translated. Inline equations in body text can still shift from their original position.
- Check dense borderless tables, rotated labels, inline code, equations and citations against the original. If a model omits a citation marker during translation, no misaligned hotspot is placed on the translated side.
- Export produces PDFs. There is no Word export or PDF/A certification.

## Development

```powershell
git clone https://github.com/Typelin/pdf-bilingual-translator.git
cd pdf-bilingual-translator
.\啟動翻譯工具.bat
```

After the launcher finishes, run the regression suites from the repository root.

```powershell
$python = ".\runtime\venv\Scripts\python.exe"
foreach ($suite in "test_regressions", "test_batching", "test_glossary", "test_downloads") {
    & $python -I -X utf8 ".\tests\$suite.py"
    if ($LASTEXITCODE -ne 0) { throw "$suite failed" }
}
```

The [API smoke test](tests/api_smoke.py) uses a separate running app with an empty `PDF_TRANSLATOR_DATA` directory, the [mock API](tests/mock_openai.py), and a PDF with a table of contents and at least 12 pages. It also calls the free Google service. Use a public sample. See the script header for the four arguments.

### Code map

- [app_main.py](app/app_main.py) serves the browser UI. [library.py](app/library.py) manages the library, queue and resume state.
- [batching.py](app/batching.py) groups paragraphs for translation. [terms.py](app/terms.py) prepares optional glossaries.
- [pdf_style.py](app/pdf_style.py) handles fonts and PDF navigation. [pdf_merge.py](app/pdf_merge.py) assembles page batches and exports both formats.
- [reader.js](app/static/reader.js) renders pages. [search.py](app/search.py) locates text and returns highlight coordinates.

When reporting a layout issue, include the app version, page number, font, and a public sample or a redacted screenshot. Keep private documents and credentials out of reports.

## License and acknowledgments

Released under the [GNU Affero General Public License v3.0](LICENSE). Screenshots include excerpts from [NIST FIPS 203](https://doi.org/10.6028/NIST.FIPS.203) and the Seeed Studio MR60BHA2 technical specification. The Chinese translations are machine-generated examples.

- [**PDFMathTranslate-next**](https://github.com/PDFMathTranslate/PDFMathTranslate-next) & [**BabelDOC**](https://github.com/funstory-ai/BabelDOC) (AGPL-3.0) — PDF layout analysis, formula detection, and translation pipeline
- [**PDF.js**](https://github.com/mozilla/pdf.js) (Apache-2.0) — browser-native PDF rendering and text layer
- [**Fontsource Noto Sans TC & IBM Plex Sans**](https://fontsource.org/) (SIL OFL 1.1) — UI typography
- [**PyMuPDF**](https://github.com/pymupdf/PyMuPDF), [**uHarfBuzz**](https://github.com/harfbuzz/uharfbuzz), [**fontTools**](https://github.com/fonttools/fonttools), and [**FastAPI**](https://fastapi.tiangolo.com/)
