# Validation notes

[繁體中文](validation.zh-TW.md) · [Back to README](../README.md)

How each repair was measured, what the results were and what is still uncovered. Unless noted, figures come from development builds before 1.1.0; the accent figures come from 1.1.1. Full numbers and image hashes are in [measurements.json](screenshots/acceptance/measurements.json).

## Test documents

- **First acceptance run**: 20 public PDFs, 124 pages. Eleven arXiv papers plus a Python cheat sheet, IRS form, SEC bulletins, FDA and WHO documents, and CDC tables. Compared page by page, all 20 failed, with 357 defects: 52 blocking, 147 major and 158 minor.
- **Development set**: adds a FIPS 203 excerpt, IRS tax instructions, *Rust vs. C for Python Libraries* and *NePO*, for 24 documents and 174 pages, all translated live.
- **Held-out set**: *Attention Is All You Need*, *Identity Mappings in Deep Residual Networks* and *BERT*, 46 pages, translated last. `78.781.9` turned up in the BERT paper; the page was translated again after the fix.
- **Offline regression**: the translations of those 27 documents, 220 pages, used to compare output before and after code changes.

The 357 defects have not been recounted by hand to the same standard, so there is no "percentage fixed" figure.

## Main results

| Item | Test | Result |
| --- | --- | --- |
| Adjacent scores | BERT p. 7, 42 scores in two tables, compared in 5 outputs | All values and their order match; 78.7 and 81.9 are 6.55 pt apart |
| Table rules | 60 tables rerun offline | Alerts for text crossing a rule: 37 → 0 |
| Caption position | Three tables on one page, 4 fonts | Within 0.001 pt of each table's center |
| Superscript spacing | Distance between the starts of ℝ and its superscript H | 7.879 pt, same as the source |
| Accent matching | 50 older translations, 367 pages | 37 hats fixed on 13 pages; a second run changed nothing |
| Algorithms | *A Note on Robust Biarc Computation* p. 10, 4 boxes | All 1,072 characters matched; largest shift 0.03 pt |
| Citation links | 4 fonts × 3 citations × 3 positions | 36/36 reach the right page; 1.0.0 scored 0/3 per font in the translation |
| Copying code | Same Python passage, same Chromium build | 1.0.0 output does not parse; `ast.parse` accepts the fixed output |

The 5 outputs are the translated PDF, the right side of the bilingual PDF, and the DFKai-SB, Microsoft JhengHei and PMingLiU versions. They are not five separate translations.

## Paper tests for 1.1.3

Eight public papers, 169 pages, translated in full with deepseek-v4.1-flash.

| Paper | Pages | Focus |
| --- | ---: | --- |
| [GPT-3](https://arxiv.org/abs/2005.14165) | 75 | Long document, resuming, retranslating selected pages |
| [ResNet](https://arxiv.org/abs/1512.03385) | 12 | Two columns, architecture diagrams, dense tables |
| [DDPM](https://arxiv.org/abs/2006.11239) | 25 | Dense equations, numbered derivations |
| [APOGEE](https://arxiv.org/abs/1606.01762) | 35 | Table across pages, scientific units, vector plots |
| One paper each in finance, electronics, physics and software engineering | 22 | Conditional probabilities, circuit diagrams, dense vector plots, charts |

| Check | Result |
| --- | --- |
| Source links | All targets kept: 398 in GPT-3, 735 in ResNet, DDPM and APOGEE, 166 in the other four |
| Source side of the bilingual PDF | The 94 pages outside GPT-3 render the same as the original |
| Table across pages | APOGEE Table 2: text and order match in all 50 rows of 8 columns |
| Resuming | GPT-3 resumed at page 33; the first 32 pages did not change |
| Retranslating selected pages | Only page 27 of GPT-3 changed; the other 74 pages did not |
| Changing fonts and exporting | Two pages of the physics paper with dense vector plots: 17.57 s → 11.34 s (one sample, measured once each) |

## Offline regression

The same 220 pages before and after the last round of layout fixes:

| Check | Before | After |
| --- | --- | --- |
| Chinese glyph collisions (149,835 glyphs) | 2 | 0 |
| Shifted table headers | 1 | 0 |
| Numbers in the wrong column | 5 | 0 |
| Overlapping cell alerts | 3 | 2 |

Of 1,310 candidate numbers, 1,256 matched, 40 were ambiguous and 14 had no match. All 1,606 internal links have a target, but they were not all clicked.

## Image comparisons

Three-part images show the source, an earlier output and a later output, from left to right.

- Math: [before reflow](screenshots/acceptance/math-before.png), [transposes](screenshots/acceptance/math-r15.png), [scientific notation](screenshots/acceptance/notation-before-after.png), [subscripts and size](screenshots/acceptance/subscript.png), [algorithms](screenshots/acceptance/algorithms.png)
- Tables: [spanning cells](screenshots/acceptance/table-before-after.png), [two-level headers](screenshots/acceptance/headers.png), [units and short labels](screenshots/acceptance/units.png), [two leaderboards](screenshots/acceptance/table-live.png), heatmap [before](screenshots/acceptance/ax03-before.png) and [after](screenshots/acceptance/ax03-live.png)
- Text and links: [multi-column paper](screenshots/acceptance/columns.png), [split English word](screenshots/acceptance/cholesky.png), [citations in tables](screenshots/acceptance/citation-r15.png), [W-9 form](screenshots/acceptance/form.png), [legal index](screenshots/acceptance/legal.png)
- Reader: [search and navigation](screenshots/acceptance/reader-search.png), [code source page](screenshots/acceptance/code-reader.png), [phone size](screenshots/acceptance/reader-mobile.png), [first start](screenshots/acceptance/first-start.png)

## Automated tests and installation

- 1.1.3: 528 Python tests, 522 passed and 6 skipped because optional samples were missing. The 15 batching checks and 9 Node copy tests also passed.
- 1.1.3 interface compared with 1.1.2: screenshots of the home page, settings and reader are pixel-identical at 1280 × 800 and 390 × 844. Only the text and button labels in the translation dialog changed.
- Updating from 1.1.2 to 1.1.3 was tested in an isolated folder with the 1.1.2 updater. The backup of the old version, the 75-page library document and the hash of its source were correct. The test used a candidate ZIP built before the release.
- 1.1.2: 489 Python tests, 483 passed and 6 skipped because optional samples were missing. The 15 batching checks and 9 Node copy tests also passed.
- 1.1.2 layout compared with 1.1.1 on 79 pages of three sample files: text moved on 4 pages, all from the citation comma and table name fixes; title boxes on some pages end 1–4 pt higher. The translations were mock data, so this covers layout only.
- 1.1.1: 459 Python tests, 453 passed and 6 skipped because optional samples were missing (30 are skipped in a clean checkout without the test PDFs). All 9 Node copy tests passed.
- Installing into a new folder took 60.54 s for 136 packages and 182 asset files. Your time depends on your connection.
- Updating from 1.1.1 to 1.1.2 in the app was tested in an isolated folder with a local update feed. Download, verification, replacement and restart succeeded, the library document was kept, and every program file matched the ZIP. The test used a candidate ZIP built before the release.
- Updating from 1.1.0 to 1.1.1 in the app: the tab reconnected by itself, and the library documents had the same hashes as before the update.
- The phone layout was tested in a browser emulating 390 × 844, not on a physical phone.

## Not covered

- The 169 pages where no table was detected don't count as passing the table checks.
- Of 3,311 characters in 9 algorithm boxes, 3,053 were matched.
- The offline run still raises alerts for small text, scripts, empty parentheses and stray glyphs.
- A sentence that spans two lines in a table cell can be split before translation. One known case is the HOLD pin on page 6 of the MR60BHA2 datasheet, where 1.1.1 still adds a redundant 「此裝置」 ("this device").
- The comma after a citation belongs to the original citation mark. When the translation changes the word order, it can end up in the middle of a clause.
- A longer translated name in a narrow table cell is set smaller, and the subscript of an inline formula can wrap to the start of the next line.
- Fractions already scrambled before 1.1.1 can't be restored by reopening the document. Translate those pages again.
- The 1.1.3 fixes for fraction bars, radicals and Å depend on recognizable TeX fonts and separate strokes. They don't cover every math font or scanned images.
- These tests check layout and interaction. They don't evaluate the meaning of the translation.
