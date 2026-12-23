<div align="center">

# PDF Bilingual Translator

### PDF 雙語翻譯工具

**English on the left, Traditional Chinese on the right, with tables, equations, citations and code that still work.**

<a href="https://github.com/Typelin/pdf-bilingual-translator/releases/latest"><img src="https://img.shields.io/badge/Download%20for%20Windows-4c6fff?style=for-the-badge&amp;logo=data%3Aimage%2Fsvg%2Bxml%3Bbase64%2CPHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCA0NDggNTEyIj48cGF0aCBmaWxsPSIjZmZmIiBkPSJtMCA5My43bDE4My42LTI1LjN2MTc3LjRIMHptMCAzMjQuNmwxODMuNiAyNS4zVjI2OC40SDB6bTIwMy44IDI4TDQ0OCA0ODBWMjY4LjRIMjAzLjh6bTAtMzgwLjZ2MTgwLjFINDQ4VjMyeiIvPjwvc3ZnPg%3D%3D" alt="Download for Windows"></a>

<a href="https://github.com/Typelin/pdf-bilingual-translator/releases/latest"><img src="https://img.shields.io/github/v/release/Typelin/pdf-bilingual-translator?style=flat&amp;label=release&amp;color=4c6fff&amp;logo=github&amp;logoColor=white" alt="release"></a>
<a href="#quick-start"><img src="https://img.shields.io/badge/Windows-10%20%7C%2011%20x64-0078d4?style=flat&amp;logo=data%3Aimage%2Fsvg%2Bxml%3Bbase64%2CPHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCA0NDggNTEyIj48cGF0aCBmaWxsPSIjZmZmIiBkPSJtMCA5My43bDE4My42LTI1LjN2MTc3LjRIMHptMCAzMjQuNmwxODMuNiAyNS4zVjI2OC40SDB6bTIwMy44IDI4TDQ0OCA0ODBWMjY4LjRIMjAzLjh6bTAtMzgwLjZ2MTgwLjFINDQ4VjMyeiIvPjwvc3ZnPg%3D%3D" alt="Windows 10 | 11 x64"></a>
<img src="https://img.shields.io/badge/Python-3.12-3776ab?style=flat&amp;logo=python&amp;logoColor=white" alt="Python 3.12">
<a href="LICENSE"><img src="https://img.shields.io/badge/license-AGPL--3.0-2ea44f?style=flat&amp;logo=gnu&amp;logoColor=white" alt="AGPL-3.0"></a>

[繁體中文](README.zh-TW.md) · [User guide (Chinese)](使用說明.md) · [Dev story (Chinese)](https://typelin.me/posts/pdf-bilingual-translator/) · [Changelog (Chinese)](CHANGELOG.md)

</div>

![An English paper beside its Traditional Chinese translation in the reader](docs/screenshots/reader-side-by-side-dark.png)

Drop in an English paper or technical document and start reading as soon as the first two pages are done. The library and page layout stay on your PC. Translate with your own API, a local model, or the key-free Google option. The output language is currently Traditional Chinese (Taiwan), and the app interface is in Chinese.

## Why not use the translation engine directly?

One row of the BERT leaderboard has two neighboring scores, 78.7 and 81.9. An early build squeezed them into `78.781.9`. Neither number was mistranslated, but the reader would still get the wrong data.

[PDFMathTranslate-next](https://github.com/PDFMathTranslate/PDFMathTranslate-next) and [BabelDOC](https://github.com/funstory-ai/BabelDOC) handle layout analysis and translation. This project adds repairs for what breaks when the text is reflowed in Chinese.

| Problem | Before | After |
| --- | --- | --- |
| **Tables**<br>Adjacent scores merge | <img src="docs/screenshots/acceptance/scores-old.png" alt="Before: 78.781.9" width="340"> | <img src="docs/screenshots/acceptance/scores-live.png" alt="After: 78.7 and 81.9 are separate" width="340"> |
| **Equations**<br>Base covers its superscript | <img src="docs/screenshots/acceptance/math-after.png" alt="Before: ℝ covers H" width="340"> | <img src="docs/screenshots/acceptance/formula-live.png" alt="After: source spacing restored" width="340"> |
| **Accents**<br>The hat falls off β̂ | <img src="docs/screenshots/acceptance/hat-before.png" alt="Before: the hat is detached from β" width="340"> | <img src="docs/screenshots/acceptance/hat-after.png" alt="After: the hat is back above β" width="340"> |
| **Citations**<br>Red boxes are clickable | <img src="docs/screenshots/acceptance/citation-before-detail.png" alt="Before: the clickable area misses the marker" width="340"> | <img src="docs/screenshots/acceptance/citation-after-detail.png" alt="After: the clickable area matches the marker" width="340"> |
| **Code**<br>Copied, then pasted | <img src="docs/screenshots/acceptance/v100-paste.png" alt="Before: indentation is lost" width="340"> | <img src="docs/screenshots/acceptance/r17-paste.png" alt="After: indentation and blank lines survive" width="340"> |

The [validation notes](docs/validation.md) cover the methods, test documents and remaining gaps.

## Sample output

The source is on the left and the tool's output is on the right. Click an image to enlarge it.

**Tables**: columns, numbers and captions line up across three tables. [See the full page](docs/screenshots/examples/table-side-by-side.png)

[![Tables from a paper, side by side](docs/screenshots/examples/table-detail.png)](docs/screenshots/examples/table-detail.png)

**Displayed equations**: fractions, sums, transposes and equation numbers are kept.

[![Displayed equations, side by side](docs/screenshots/examples/math-multiline-side-by-side.png)](docs/screenshots/examples/math-multiline-side-by-side.png)

**Inline math**: hats, scripts and reference links move with the Chinese sentence.

[![Inline math, side by side](docs/screenshots/examples/math-inline-side-by-side.png)](docs/screenshots/examples/math-inline-side-by-side.png)

**Algorithms**: line numbers and nesting are kept; only the opening description is translated.

[![Algorithms, side by side](docs/screenshots/examples/code-side-by-side.png)](docs/screenshots/examples/code-side-by-side.png)

<sub>Sources: [arXiv:2612.18528](https://arxiv.org/abs/2612.18528), [arXiv:2301.01543](https://arxiv.org/abs/2301.01543), [NIST FIPS 203](https://csrc.nist.gov/pubs/fips/203/final).</sub>

## Features

<table>
<tr>
<td width="25%" align="center" valign="top"><img src="docs/icons/read.svg" width="36" alt=""><br><b>Read as it translates</b><br><sub>Start after two pages; cancel and resume</sub></td>
<td width="25%" align="center" valign="top"><img src="docs/icons/search.svg" width="36" alt=""><br><b>Bilingual search</b><br><sub>Search in English, see the Chinese match</sub></td>
<td width="25%" align="center" valign="top"><img src="docs/icons/layout.svg" width="36" alt=""><br><b>Four reading modes</b><br><sub>Side by side, stacked, source or translation</sub></td>
<td width="25%" align="center" valign="top"><img src="docs/icons/service.svg" width="36" alt=""><br><b>Your choice of service</b><br><sub>Cloud API, local model or key-free option</sub></td>
</tr>
<tr>
<td width="25%" align="center" valign="top"><img src="docs/icons/font.svg" width="36" alt=""><br><b>Change fonts freely</b><br><sub>New layout on your PC, no retranslation</sub></td>
<td width="25%" align="center" valign="top"><img src="docs/icons/export.svg" width="36" alt=""><br><b>Two PDF exports</b><br><sub>Original width, or both languages per page</sub></td>
<td width="25%" align="center" valign="top"><img src="docs/icons/phone.svg" width="36" alt=""><br><b>Continue on your phone</b><br><sub>Pair by QR code on the same Wi-Fi</sub></td>
<td width="25%" align="center" valign="top"><img src="docs/icons/update.svg" width="36" alt=""><br><b>In-app updates</b><br><sub>SHA-256 check and automatic rollback</sub></td>
</tr>
</table>

![Searching for key highlights the matching Chinese term](docs/screenshots/paired-search-preview.png)

<details>
<summary>More screens: library, progress, service setup, export</summary>

![Library](docs/screenshots/library-home.png)
![Translation in progress](docs/screenshots/reader-streaming-progress.png)
![Translation service setup](docs/screenshots/setup-api-presets.png)
![Downloading the translated or bilingual PDF](docs/screenshots/reader-export.png)

</details>

## Quick start

1. Download the ZIP (about 7.1 MB) from [Releases](https://github.com/Typelin/pdf-bilingual-translator/releases/latest) and extract all of it to a writable folder.
2. Double-click **`啟動翻譯工具.bat`** (start). The first launch downloads the runtime, layout model and fonts, about 1.5 GB once installed. You don't need to install Python.
3. Choose a translation service in the browser and drop in a PDF with selectable text. Try two pages first to check terms and layout.
4. When you finish, choose **設定 → 關閉服務** (Settings → Stop service) or double-click **`關閉翻譯工具.bat`** (stop). Closing the tab leaves the service running.

Upgrading from 1.0.x takes one manual copy, described in the [user guide](使用說明.md#升級到新版). From 1.1.0 on, you can update inside the app.

### Choose a translation service

<p>
<img src="https://img.shields.io/badge/OpenAI-412991?style=flat&amp;logo=data%3Aimage%2Fsvg%2Bxml%3Bbase64%2CPHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAyNCAyNCI%2BPHBhdGggZmlsbD0iI2ZmZiIgZD0iTTIyLjI4MiA5LjgyMWE2IDYgMCAwIDAtLjUxNi00LjkxYTYuMDUgNi4wNSAwIDAgMC02LjUxLTIuOUE2LjA2NSA2LjA2NSAwIDAgMCA0Ljk4MSA0LjE4YTYgNiAwIDAgMC0zLjk5OCAyLjlhNi4wNSA2LjA1IDAgMCAwIC43NDMgNy4wOTdhNS45OCA1Ljk4IDAgMCAwIC41MSA0LjkxMWE2LjA1IDYuMDUgMCAwIDAgNi41MTUgMi45QTYgNiAwIDAgMCAxMy4yNiAyNGE2LjA2IDYuMDYgMCAwIDAgNS43NzItNC4yMDZhNiA2IDAgMCAwIDMuOTk3LTIuOWE2LjA2IDYuMDYgMCAwIDAtLjc0Ny03LjA3M00xMy4yNiAyMi40M2E0LjQ4IDQuNDggMCAwIDEtMi44NzYtMS4wNGwuMTQxLS4wODFsNC43NzktMi43NThhLjguOCAwIDAgMCAuMzkyLS42ODF2LTYuNzM3bDIuMDIgMS4xNjhhLjA3LjA3IDAgMCAxIC4wMzguMDUydjUuNTgzYTQuNTA0IDQuNTA0IDAgMCAxLTQuNDk0IDQuNDk0TTMuNiAxOC4zMDRhNC40NyA0LjQ3IDAgMCAxLS41MzUtMy4wMTRsLjE0Mi4wODVsNC43ODMgMi43NTlhLjc3Ljc3IDAgMCAwIC43OCAwbDUuODQzLTMuMzY5djIuMzMyYS4wOC4wOCAwIDAgMS0uMDMzLjA2Mkw5Ljc0IDE5Ljk1YTQuNSA0LjUgMCAwIDEtNi4xNC0xLjY0Nk0yLjM0IDcuODk2YTQuNSA0LjUgMCAwIDEgMi4zNjYtMS45NzNWMTEuNmEuNzcuNzcgMCAwIDAgLjM4OC42NzdsNS44MTUgMy4zNTRsLTIuMDIgMS4xNjhhLjA4LjA4IDAgMCAxLS4wNzEgMGwtNC44My0yLjc4NkE0LjUwNCA0LjUwNCAwIDAgMSAyLjM0IDcuODcyem0xNi41OTcgMy44NTVsLTUuODMzLTMuMzg3TDE1LjExOSA3LjJhLjA4LjA4IDAgMCAxIC4wNzEgMGw0LjgzIDIuNzkxYTQuNDk0IDQuNDk0IDAgMCAxLS42NzYgOC4xMDV2LTUuNjc4YS43OS43OSAwIDAgMC0uNDA3LS42NjdtMi4wMS0zLjAyM2wtLjE0MS0uMDg1bC00Ljc3NC0yLjc4MmEuNzguNzggMCAwIDAtLjc4NSAwTDkuNDA5IDkuMjNWNi44OTdhLjA3LjA3IDAgMCAxIC4wMjgtLjA2MWw0LjgzLTIuNzg3YTQuNSA0LjUgMCAwIDEgNi42OCA0LjY2em0tMTIuNjQgNC4xMzVsLTIuMDItMS4xNjRhLjA4LjA4IDAgMCAxLS4wMzgtLjA1N1Y2LjA3NWE0LjUgNC41IDAgMCAxIDcuMzc1LTMuNDUzbC0uMTQyLjA4TDguNzA0IDUuNDZhLjguOCAwIDAgMC0uMzkzLjY4MXptMS4wOTctMi4zNjVsMi42MDItMS41bDIuNjA3IDEuNXYyLjk5OWwtMi41OTcgMS41bC0yLjYwNy0xLjVaIi8%2BPC9zdmc%2B" alt="OpenAI">
<img src="https://img.shields.io/badge/Gemini-4285f4?style=flat&amp;logo=googlegemini&amp;logoColor=white" alt="Gemini">
<img src="https://img.shields.io/badge/Claude-d97757?style=flat&amp;logo=claude&amp;logoColor=white" alt="Claude">
<img src="https://img.shields.io/badge/DeepSeek-4d6bfe?style=flat&amp;logo=deepseek&amp;logoColor=white" alt="DeepSeek">
<img src="https://img.shields.io/badge/Ollama-333333?style=flat&amp;logo=ollama&amp;logoColor=white" alt="Ollama">
<img src="https://img.shields.io/badge/LM%20Studio-4f46e5?style=flat&amp;logo=lmstudio&amp;logoColor=white" alt="LM Studio">
<img src="https://img.shields.io/badge/Google%20option-34a853?style=flat&amp;logo=google&amp;logoColor=white" alt="Google option">
</p>

| Service | What you need | Good for |
| --- | --- | --- |
| Google option | Nothing | A first try. Check technical terms; heavy use may be rate-limited |
| OpenAI, Gemini, Claude, DeepSeek | API key | Better translations, billed by the provider |
| OpenAI-compatible service | URL and model name | Self-hosted or third-party endpoints |
| LM Studio, Ollama | A running local model | Documents that can't leave your PC |

> [!IMPORTANT]
> Cloud services receive the text being translated. For documents that can't be shared, use a model running on your own PC. API keys are stored in Windows Credential Manager, not in the settings file.

### Speed

Measured with an OpenAI-compatible API, thinking off, no glossary and a concurrency of 8. Your results depend on the model, provider load and PC.

| Document | First two pages | Complete | Tokens |
| --- | --- | --- | --- |
| Short paper, 3–7 pages | 15–25 s | 30–60 s | 7K–13K |
| NIST FIPS 203, 56 pages | about 48 s | about 6.4 min | about 187K |
| Survey paper, 144 pages | 81 s | about 23 min | about 743K |

If your model has a thinking setting, turn it off. High thinking took 4–8 times as long and used 4–8 times the output tokens in our tests.

## How it works

<p>
<img src="https://img.shields.io/badge/FastAPI-009688?style=flat&amp;logo=fastapi&amp;logoColor=white" alt="FastAPI">
<img src="https://img.shields.io/badge/PDF.js-e66000?style=flat&amp;logo=mozilla&amp;logoColor=white" alt="PDF.js">
<img src="https://img.shields.io/badge/JavaScript-b59f00?style=flat&amp;logo=javascript&amp;logoColor=white" alt="JavaScript">
<img src="https://img.shields.io/badge/PyMuPDF-3776ab?style=flat&amp;logo=python&amp;logoColor=white" alt="PyMuPDF">
<img src="https://img.shields.io/badge/BabelDOC-6e40c9?style=flat&amp;logo=github&amp;logoColor=white" alt="BabelDOC">
</p>

```mermaid
flowchart LR
    A[English PDF] --> B[Correct layout boxes<br>Protect math and code]
    B --> C[PDFMathTranslate-next<br>BabelDOC]
    C <--> D[Cloud API<br>or local model]
    C --> E[Repair tables, math,<br>fonts and links]
    E --> F[Bilingual reader]
    E --> G[Translated PDF<br>Bilingual PDF]
```

| Module | Role |
| --- | --- |
| [layout_fix.py](app/layout_fix.py) | Corrects layout boxes before translation |
| [formula_groups.py](app/formula_groups.py), [formula_restore.py](app/formula_restore.py) | Send each math group through layout as placeholder glyphs, then restore the source glyphs |
| [table_cells.py](app/table_cells.py) | Works out cell bounds from rules and column gaps |
| [reflow.py](app/reflow.py), [pdf_style.py](app/pdf_style.py) | Reflow Chinese text; fix accents, fonts, bookmarks and links |
| [code_spaces.py](app/code_spaces.py), [reader.js](app/static/reader.js) | Restore code spacing; handle reading and copying |
| [library.py](app/library.py), [batching.py](app/batching.py) | Library, batches, queue and resume |

Repairs rely on the source's glyph order, fonts and geometry, with no rules for individual papers. When there is no single clear answer, the engine's output is left alone.

## Known limits

- Image-only scans need OCR first.
- Dense tables without rules, rotated text and some inline equations can still shift. Check important content against the source.
- A sentence that spans two lines in a table cell may be translated in two parts, leaving repeated or extra words.
- Ruled algorithms with line numbers are kept as printed; only their description is translated.
- Export is PDF only. There is no Word export.
- Translations come from a model. The layout tests don't measure whether the meaning is right.

## Development

```powershell
git clone https://github.com/Typelin/pdf-bilingual-translator.git
cd pdf-bilingual-translator
.\啟動翻譯工具.bat
```

Once it has started, run the tests from the project root:

```powershell
.\runtime\venv\Scripts\python.exe -I -B -X utf8 -m unittest discover -s tests
node --test tests/test_r13_reader_copy.mjs
```

Some regression tests need PDFs that aren't distributed with the project and are skipped without them. The [API integration test](tests/api_smoke.py) needs a separate running service and the [mock API](tests/mock_openai.py); its arguments are listed at the top of the file.

To report a layout problem, open an [issue](https://github.com/Typelin/pdf-bilingual-translator/issues) with the version, page number, font and a sample you can share publicly. Please leave out private documents and keys.

**Next**: selectable target languages, joining multi-line table cells before translation, and more reliable tables without rules.

## License and credits

Released under [AGPL-3.0](LICENSE). Thanks to:

- [PDFMathTranslate-next](https://github.com/PDFMathTranslate/PDFMathTranslate-next) and [BabelDOC](https://github.com/funstory-ai/BabelDOC): layout analysis, formula detection and translation
- [PDF.js](https://github.com/mozilla/pdf.js): PDF display in the browser
- [PyMuPDF](https://github.com/pymupdf/PyMuPDF), [uHarfBuzz](https://github.com/harfbuzz/uharfbuzz), [fontTools](https://github.com/fonttools/fonttools) and [FastAPI](https://fastapi.tiangolo.com/)
- [Noto Sans TC and IBM Plex Sans](https://fontsource.org/): interface fonts
- [Material Symbols](https://github.com/google/material-design-icons): README icons

Screenshots contain excerpts from public papers and technical documents. The Chinese text is machine-translated.
