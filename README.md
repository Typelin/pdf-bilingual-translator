<div align="center">

# PDF Bilingual Translator｜PDF 雙語翻譯工具

**Read papers and technical PDFs side by side.** Search both languages, follow citations and export the original and translation in one PDF.<br>**開源 PDF 雙語閱讀器**：並排閱讀論文與技術文件，搜尋原文和譯文、點選引用，匯出雙語 PDF。

**[Download for Windows](https://github.com/Typelin/pdf-bilingual-translator/releases/latest)** · [繁體中文](README.zh-TW.md) · [User guide (中文)](使用說明.md) · [License](LICENSE)

Windows 10 / 11 x64 · Portable · AGPL-3.0 · [v1.1.0](https://github.com/Typelin/pdf-bilingual-translator/releases/tag/v1.1.0)

**Now: Traditional Chinese (Taiwan, zh-TW).** Planned: choose the target language.<br>**目前譯為臺灣繁體中文（zh-TW）**，未來計畫支援自行指定目標語言。

</div>

![A technical paper and its Traditional Chinese translation in the dark, side-by-side reader](docs/screenshots/reader-side-by-side-dark.png)

<a id="real-zh-tw-samples"></a>
## Real zh-TW translation samples

Here are larger crops from real translated PDFs, rather than UI mock text. They show the parts that are easiest to lose in a PDF workflow: algorithm frames, indentation, inline math, superscripts, equations, and table columns. **R17 was the development replay that led to v1.1.0; these images are evidence from those actual outputs, not claims that every historical PDF was translated again after release.** Open the collage or any crop at full size.

[![Traditional Chinese translation showcase: algorithms, Python, equations and a results table](docs/screenshots/translation-showcase.png)](docs/screenshots/translation-showcase.png)

| Real output | What to look at |
| --- | --- |
| [![Algorithms 9 and 10](docs/screenshots/examples/algorithms-9-10.png)](docs/screenshots/examples/algorithms-9-10.png) | **FIPS 203, p. 26:** algorithm frames remain code-like; line numbers, nested loops, arrows, hats and subscripts stay aligned while the explanatory sentences become Traditional Chinese. |
| [![Python class and indentation](docs/screenshots/examples/python.png)](docs/screenshots/examples/python.png) | **Prwatech Python Cheat Sheet, p. 2:** `class`, `def`, `return`, blank lines and 4/8-space indentation remain selectable code on both sides. |
| [![Inline formulas](docs/screenshots/examples/inline-math.png)](docs/screenshots/examples/inline-math.png) | **FIPS 203:** inline `NTT`, `NTT⁻¹`, hats and equation references stay attached to the surrounding Chinese sentence. |
| [![Displayed equations](docs/screenshots/examples/equations.png)](docs/screenshots/examples/equations.png) | **Principal-component regression, p. 3:** displayed equations keep bold vectors, transposes, fractions and equation numbers while the surrounding prose is translated. |
| [![Translated results table](docs/screenshots/examples/results.png)](docs/screenshots/examples/results.png) | **Technical paper, p. 6:** table headers, ranks, decimal values and bold best scores remain in separate columns. |

Source documents: [NIST FIPS 203](https://csrc.nist.gov/pubs/fips/203/final), [Prwatech Python Cheat Sheet](https://prwatech.in/wp-content/uploads/2026/10/prwatech-python-cheat-sheet.pdf), [A Note on the Variance in Principal Component Regression](https://arxiv.org/abs/2301.01543), [the ax03 technical paper](https://arxiv.org/abs/2612.18528), and the [R17 acceptance measurements with source URLs and hashes](docs/screenshots/acceptance/measurements.json).

## From v1.0.0 to v1.1.0: code, equations, tables and citations

I built this open-source reader so I could work with a paper’s code, equations and data while reading it in Traditional Chinese. The first release could show two pages side by side. Then I noticed that **indentation visible on the page could disappear on paste**. That changed how I test a PDF: copy the code, extract the numbers and follow the citations.

**Does pasted Python still parse?** An automated Chromium test selected `class Student:` through `asha.average()` on page 2 of the same translated [Prwatech Python cheat sheet](docs/screenshots/acceptance/code-reader.png). It used Ctrl+C and Ctrl+V with an isolated clipboard. Only the reader changed.

| v1.0.0 · pasted text | R17 · pasted text |
| --- | --- |
| [![All code starts at column one](docs/screenshots/acceptance/v100-paste.png)](docs/screenshots/acceptance/v100-paste.png) | [![Nested indentation and blank lines survive](docs/screenshots/acceptance/r17-paste.png)](docs/screenshots/acceptance/r17-paste.png) |
| All 8 nonblank lines start in column one. Python rejects the syntax. | **4- and 8-space indents and two blank lines survive.** `ast.parse` accepts the result. |

The reader uses glyph positions to recover indentation and falls back to native copy when uncertain. [Nine copy tests](tests/test_r13_reader_copy.mjs) cover line numbers, blank lines, partial selections and numbers that must not be dropped. This comparison checks syntax without running the pasted code.

### Before and after: equations, tables and citations

Open any crop at full size. **Only images marked v1.0.0 come from the initial release.** R15–R17 are development rounds leading up to v1.1.0. Measurements retain their original build identifiers. The release also refreshes old layout caches and fixes resume behavior for mixed-language documents.

| What went wrong | Before | Fix or retest |
| --- | --- | --- |
| **Math**<br>Overprinted exponent | [![H overlaps ℝ](docs/screenshots/acceptance/math-after.png)](docs/screenshots/acceptance/math-after.png)<br>Earlier reflow pushed ℝ into the superscript H. | [![H is clear of ℝ](docs/screenshots/acceptance/formula-live.png)](docs/screenshots/acceptance/formula-live.png)<br>R17: the glyphs start **7.879 pt** apart, matching the source. |
| **Scores**<br>Two columns, one token | [![Earlier translation: `78.781.9`.](docs/screenshots/acceptance/scores-old.png)](docs/screenshots/acceptance/scores-old.png)<br>Earlier translation: `78.781.9`. | [![R17: `78.7` and `81.9` extract separately, **6.55 pt** apart.](docs/screenshots/acceptance/scores-live.png)](docs/screenshots/acceptance/scores-live.png)<br>R17: `78.7` and `81.9` extract separately, **6.55 pt** apart. |
| **Heatmap**<br>Clipped row label | [![The first cell covers the end of the label](docs/screenshots/acceptance/ax03-before.png)](docs/screenshots/acceptance/ax03-before.png)<br>Replaying the old translation still yields `CrossAttentionFusion1460`. | [![Row label and score are separate](docs/screenshots/acceptance/ax03-live.png)](docs/screenshots/acceptance/ax03-live.png)<br>On a fresh R17 translation of page 6, the label ends **10.39 pt** before the cell. All five crops match the source pixels. |
| **Citations**<br>Misplaced hotspots | [![Dec 18 v1.0.0 review: green text boxes, red hotspots. **0/3** translated hits per font.](docs/screenshots/acceptance/v100-broken-reference.png)](docs/screenshots/acceptance/v100-broken-reference.png)<br>Dec 18 v1.0.0 review: green text boxes, red hotspots. **0/3** translated hits per font. | [![Local fix, same case: 4 fonts × 3 citations × 3 views. **36/36** target page 50.](docs/screenshots/acceptance/citation-fixed.png)](docs/screenshots/acceptance/citation-fixed.png)<br>Local fix, same case: 4 fonts × 3 citations × 3 views. **36/36** target page 50. |

### What did we test?

The first **20 public PDFs (124 pages)** included 11 arXiv papers on Rust/CUDA, numerical geometry, bioinformatics, statistics, quantitative finance, econometrics, imaging, condensed matter, astronomy, security and software engineering. The other nine were a Python guide, an IRS form, SEC bulletins, FDA and WHO fact sheets, and CDC statistical reports.

R13 translated **24 PDFs (174 pages)** including a FIPS 203 excerpt and three additional samples, then three held-out papers (46 pages). R17 replayed **27 PDFs (220 pages) offline** and freshly translated **five selected pages across three PDFs**.

[Measurements, sources for the first 20 PDFs and screenshot hashes](docs/screenshots/acceptance/measurements.json)

<details>
<summary><b>More comparisons: pseudocode, scientific notation and grouped headers</b></summary>

| Evidence | What changed and how we checked it |
| --- | --- |
| [Pseudocode](docs/screenshots/acceptance/algorithms.png) | R15, ax02 p. 10: all **1,072/1,072** non-space characters across four blocks matched. Maximum drift: 0.03 pt. |
| [Transposes](docs/screenshots/acceptance/math-r15.png) | R15 kept both transpose marks with their parentheses. Selected equation regions on pp. 2 and 4 had zero pixel difference at 216 dpi. |
| [Scientific notation](docs/screenshots/acceptance/notation-before-after.png) | Grouping decimal points, multipliers and exponents preserved `1.19×10⁻²`, `8.10×10⁻²` and `79,399` on supp03 p. 6 in R15. No new empty parentheses. |
| [Broken words](docs/screenshots/acceptance/cholesky.png) | R15 separated the final `y` from `Cholesky`. The word stayed intact when R16 translated the same passage again. |
| [Spanning cells](docs/screenshots/acceptance/table-before-after.png) | R15 recentered row (E) and restored the final row. Border alerts fell from 37 to 0 across 60 tables in that round’s offline replay. |
| [Subscripts](docs/screenshots/acceptance/subscript.png) | R15 aligned five init b_g rows to one left edge at 5.98 pt. |
| [References in tables](docs/screenshots/acceptance/citation-r15.png) | Link rectangles move with the text. R15, sealed-01 p. 10: zero empty targets among 14 internal links. |
| [Grouped headers](docs/screenshots/acceptance/headers.png) | R17, supp03 p. 7: all five T2T labels fit between the horizontal rules. |
| [Units and labels](docs/screenshots/acceptance/units.png) | R17, supp03 p. 11: SG appears in the rightmost column of Table 5, separate from the neighboring heading. |
| [Two score tables](docs/screenshots/acceptance/table-live.png) | R17: 26 + 16 scores matched in value and order in five outputs. Maximum edge difference below 0.000062 pt. |
| [Search and navigation](docs/screenshots/acceptance/reader-search.png) | R17: four hits per side on p. 6. Label, 1460 and 平衡準確率 pasted separately. Citation click: 6 → 7. Outline click: → 2. |

Triptychs show source, earlier output and later output. See historical examples of [columns](docs/screenshots/acceptance/columns.png), a [W-9 form](docs/screenshots/acceptance/form.png), a [legal index](docs/screenshots/acceptance/legal.png) and the [equation before the faulty reflow](docs/screenshots/acceptance/math-before.png).

</details>

<details>
<summary><b>Methods, remaining gaps and development notes</b></summary>

- **Dec 18 fixes:** queued and active jobs now protect their profiles from deletion. Four rejected PDFs had left four directories; staging validation left no new residue in the retest. Rebuilding navigation on a 144-page translation matched 115 bookmarks and 2,435 of 2,437 named citations. Two missing markers kept only their source-side links.
- **R15:** four documents, seven freshly translated pages. **R17:** sealed-03 pp. 5/7 in 125.4 s, supp03 pp. 7/11 in 133.1 s and ax03 p. 6 in 88.8 s. Five outputs means translation, bilingual right side and three alternate fonts, not five translation requests.
- **R17 offline comparison:** same inputs and checker as the reconstructed `e7b1fb01` baseline. Across 149,835 CJK glyphs, collisions fell 2→0; header shifts 1→0, numeric shifts 5→0 and cell-overlap alerts 3→2. Page streams matched on 215 pages. The other five retained non-space glyph counts and order. No empty targets among 1,606 internal links; not all were clicked.
- The checker found 66 tables. The 169 pages with no detected table are not verified tables. Of 1,310 numeric candidates, 1,256 matched, 40 were ambiguous and 14 unmatched. Nine algorithm boxes matched 3,053/3,311 characters. Small type, scripts, parentheses, subfigure labels and orphan glyphs still raised alerts. These tests do not measure translation accuracy.
- **Automation:** 447 Python and 9 Node tests passed. [Fresh-folder setup](docs/screenshots/acceptance/first-start.png) took 60.54 s for 136 packages and 182 assets. A [390 × 844 emulated browser](docs/screenshots/acceptance/reader-mobile.png) paired via the decoded QR and opened p. 6. No physical phone test.

</details>

## Quick start

1. Download the latest published Windows ZIP from [Releases](https://github.com/Typelin/pdf-bilingual-translator/releases) and extract the entire archive to a writable folder.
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
| Long survey paper (144 pages, `arXiv:2303.18223`) | 81 s | 1,389.5 s (23 min 10 s) | 742,668 |

**With the glossary on** (same settings): the 56-page FIPS 203 was readable after ~75 s and finished in ~6.9 min with ~237K tokens (+26%). The 144-page paper finished in ~18 min (1,074 s) with ~1.06M tokens, ~269K of them for building the glossary. The two 144-page runs were at different times and the cause of the time difference is not confirmed; the glossary does not make translation faster.

> **Tip:** When your model supports reasoning effort, keep it set to **Off (`關閉思考`)** for paper translation—high reasoning effort can increase runtime and output tokens by 4–8×. You can cancel long papers anytime and resume only the remaining pages later.

### Two ways to keep the translation

Choose **譯文 PDF** for printing at the original width, or **雙語 PDF** for one wide page per source page with the translation on the right.

![FIPS 203 definitions in DFKai-SB, with the download menu showing both PDF formats](docs/screenshots/reader-export.png)

**Read on your phone:** On the same trusted Wi-Fi, scan the QR under Settings → Mobile connection on the PC. Keep the service running.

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
