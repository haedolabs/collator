# Example

The example runs Collator on records written for it, one command per step, in the shape of research on a published archive. **Every name, date, case, and number in it is made up.** It makes its workspace in a new folder outside the repository and sends nothing anywhere. At the end it prints where the workspace and its pages are, and the command that opens it in a browser.

It takes an optional folder for its workspace. An [add-on](../docs/ADDONS.md) can bring examples of its own field. Every input was made by `examples/make_inputs.py`: the archive's coded data come from a fixed seed, and the corrected manuscript's figures are computed by the same analysis the example runs, so the two always agree.

## A re-analysis of a reincarnation case archive (`reincarnation-research/`)

```bash
examples/reincarnation-research/demo.sh
```

A made-up study reported forty children's cases; the researcher re-analyses the archive's coded data under a preregistration. The records:
- the published study (a PDF with printed page numbers), an earlier survey, and the bibliography that maps each key to its file and pages;
- the preregistration, the archive's coded data for forty cases, and the analysis script;
- case C-07: interview notes as a scanned image, read by OCR, and the memo of the identification, fenced as `identifying`, with a name in them listed as private;
- a manuscript, with problems, and its corrected version.

| Step | What it shows |
|---|---|
| 1–2 | A workspace; the study, the survey, and the bibliography |
| 3–4 | The preregistration sealed before the analysis, and the case's notes sealed before the identification. In real use, an outside timestamp attests each date |
| 5 | The analysis run with a receipt: its script and data before, its output after |
| 6–7 | The case, the child's statement (verified word for word in the OCR text, with when and by whom it was recorded), a figure from the output, and the timeline |
| 8 | The cases counted by how the previous personality died, each count naming its rows: 25 violent, 15 not |
| 9 | Where do the statements come from? Two rival explanations, what each predicts, what the analysis weighs on each, and the gaps |
| 10 | The first manuscript, stopped. **Fix:** a key not in the bibliography, the private name, a misquote of the study at the page cited, and a misquote of the child. **Look at:** 65%, r = −.41, and t = 2.95, which no number in the data rounds to (the study's 65% and −.41 are not reproduced by the archive's own data), and a figure on page 102 cited to page 103 |
| 11 | The corrected manuscript passes, every key followed to its page, with its citation map and a receipt |
| 12 | Ask, when the Local Models Hub has a model loaded; the fenced memo is kept out |
| 13 | Every receipt verified |
| 14 | The brief: the handling rules (the identifying fence, the private name counted and never shown), what waits on a person, and what the archive covers, with a known gap: no recordings before 2010 |

## What the example does not show

- **A real record of any size.**
- **A real outside timestamp.** The tests use a made-up time-stamping authority.
- **A real model, unless one is loaded.** Step 12 asks the Local Models Hub and says so when no model answers.
- **Whether any source is true.** Verified means the words are in the source at that place, nothing more.
