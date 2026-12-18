# Two examples: a divorce, and a reincarnation re-analysis

Each example runs Collator on records written for it, one command per step. They have the shape of the two jobs Collator was built for: a divorce handled without a lawyer, and a re-analysis of a published archive of children's reincarnation cases. **Every name, date, amount, case, law, and number in them is made up.** An example makes its workspace in a new folder outside the repository and sends nothing anywhere. At the end it prints where the workspace and its pages are, and the command that opens it in a browser.

```bash
examples/divorce-case/demo.sh
examples/reincarnation-research/demo.sh
```

Run the divorce example in your own terminal: it uses a clinic's note that is fenced from AI assistants, so it stops at the start when an assistant runs it. An assistant can run the other.

Each takes an optional folder for its workspace. Every input was made by `examples/make_inputs.py`: the archive's coded data come from a fixed seed, and the corrected manuscript's figures are computed by the same analysis the example runs, so the two always agree.

## A divorce (`divorce-case/`)

In re the Marriage of Pat Example and Sam Example: Pat asks the court to lower child support after a doctor cut Pat's hours. The records:
- an order moving a hearing, a bank statement (PDFs), and the employer's letter, each with Bates numbers in a document list, and three of them as the motion's exhibits;
- the bank ledger, a list of what must never be said again, and text messages;
- the school's email about the child, fenced as `minor`, with the child's name listed as private, and a clinic's note, fenced as `health`;
- a financial affidavit filed in January, and a made-up statute and opinion standing in for the law a filing cites.

| Step | What it shows |
|---|---|
| 1–3 | A workspace; the records taken in unchanged, the child's email and the clinic's note fenced; the tables |
| 4 | A search, with every hit's exact place, and the clinic's note found and marked `[health]` |
| 5–6 | Five records (the hearing, a deadline, the cut in hours, a payroll deposit, a missed pickup), each verified word for word, and the timeline |
| 7 | The bank ledger totaled by category and month, each total naming its rows, with a receipt: income $2,480 in January, $1,488 in February |
| 8 | The question the motion asks, each side's answer, what each must show, what weighs on it, and the gaps |
| 9 | The January affidavit checked and sealed: what was said before |
| 10 | The first draft of the motion, stopped. **Fix:** a Bates number in no document's range, an exhibit not listed, a case not in the record, a phrase never to repeat, a quote from the child's fenced email, the child's name, and a misquote of the order. **Look at:** a subsection the statute lacks, the change from what the affidavit said, and figures not at the places cited |
| 11 | The corrected draft passes, every citation followed to its page, with its citation map and a receipt |
| 12 | Ask, when the Local Models Hub has a model loaded: an answer from the records, each sentence checked; the clinic's note is kept out |
| 13 | Every receipt verified |
| 14 | The brief, as on February 25, 2026: the affidavits due in four days, the handling rules (the fences, the phrase never to repeat, one private term, counted and never shown), the change in hours marked core, and what the record covers, with the gap before the texts begin |

## A re-analysis of a reincarnation case archive (`reincarnation-research/`)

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

## What the examples do not show

- **A real record of any size.**
- **A real outside timestamp.** The tests use a made-up time-stamping authority.
- **A real model, unless one is loaded.** Step 12 asks the Local Models Hub and says so when no model answers.
- **Whether any source is true.** Verified means the words are in the source at that place, nothing more.
