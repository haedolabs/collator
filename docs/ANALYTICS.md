# R analytics

Collator keeps the record, the fences, and the exact accounting. A statistical analysis is your own R script. The bridge does two jobs: it writes the rows of a package dataset into a new folder an R script can read, and it runs one script you have reviewed, keeping a receipt of what went in and what came out. There is no fixed menu of statistics. R is optional: nothing else in Collator needs it, and its tests run without it.

```sh
collator analytics export reading-list articles ~/Analyses/calm-1 --why "Study 1 ratings" -w ~/Studies/calm
collator analytics run ~/Scripts/mixed_model.R ~/Analyses/calm-1-run1 --analysis ~/Analyses/calm-1 \
    --r "conda run -n singing-r Rscript" --sha256 <the script's SHA-256 you reviewed>
collator analytics verify ~/Analyses/calm-1
collator analytics results ~/Analyses/calm-1-run1/results.csv
```

Python API: `collator.analytics` (`export_dataset`, `analysis_status`, `run_script`, `check_results`).

## Only reviewed scripts

A script runs as you. It can read and write whatever you can, use the network, and run other programs. The run folder, the working directory, and the receipt record what happened; they do not contain it. Process isolation is not a security sandbox. Read a script before it runs, bind the run to it with `--sha256`, and never run code you downloaded unread. Collator never runs a script by itself, never installs R or an R package, and never fetches anything.

## The analysis folder

`analytics export PACKAGE DATASET FOLDER` writes a new folder (it refuses one that exists, and one inside the workspace). Every bound original is first checked against its registered fingerprint and source identity, including when timestamps were preserved. The rows are the dataset's visible rows with export fences applied, as `package rows --for-export` returns them. Optional `--where`, `--since`, and `--until` work as they do there and are recorded.

| File | Holds |
|---|---|
| `data.csv` | One line per dataset row, in order of row ID. Nothing is aggregated. Every field is written as the cell has it (`0.1000` stays `0.1000`). A field with a `decimal` or `date` type also gets `FIELD__decimal` (the canonical decimal text, by the same grammar every Collator amount uses) and `FIELD__date` (ISO date, by the field's own format). An empty cell there means missing or unreadable, never zero. |
| `columns.csv` | Each column: role, field, type, date format, description, whether the package requires it, the unit field the package's reports use for it, and counts of missing, unmapped, and unreadable cells. |
| `provenance.csv` | Key and value: package and version, dataset, filters, fence boundaries, the counts below, `data_sha256`, whether the dataset requires originals, and `reconciliation = not checked`. |
| `issues.csv` | Rows that cannot be placed in `data.csv` (more cells than columns, or undated under a date filter), with their reasons. |
| `manifest.json` | All of the above in one place, with the log's position, each file's SHA-256, and a statement of what it does and does not show. |

Columns Collator adds start with `collator_`: `collator_row_id` (the stable ID, such as `ratings/t1`, the key for clustered models and a whole-listener bootstrap), `collator_table`, `collator_source`, `collator_origin` (the source and row, such as `src-1a2b3c4d5e6f#row:3`), and `collator_problems` (what the package's own checks found in the row). A row with problems stays in. A dataset field with one of these names, or one ending in `__decimal` or `__date` that collides, stops the export.

Counts in the manifest: `visible` (what the caller may see), `exported`, `withheld` (rows fenced from export), `not_exported` (listed in `issues.csv`), `filtered_out` (by `--where` and the dates), and `with_problems`. `visible = exported + filtered_out + not_exported`.

A fenced row never goes out silently. If any row is withheld, the export stops and writes nothing, unless you pass `--allow-withheld` to analyze the rest; the count is then in the manifest and `provenance.csv`. If nothing can be exported it stops. When an AI assistant exports, the fences that keep rows from it also apply, and the manifest says so (`boundaries`).

## Running a script

`analytics run SCRIPT RUN_FOLDER` needs a `.R` file and a run folder that does not exist yet.

- `--r COMMAND`: how R starts, as an argument list. The default is `Rscript`; `conda run -n singing-r Rscript` works. Collator first runs a small probe with it to record the R version, platform, RNG kind, library paths, locale, and installed package versions, and stops if R will not start.
- `--analysis FOLDER`: its files are checked against the manifest first. If any changed, nothing runs.
- `--workdir FOLDER`: an existing folder to run in (not inside the workspace). Without it, a new `work` folder in the run is used, and each `--input FILE` is copied in. A script that reads a fixed file name from its working directory, as a published replication script often does, needs that file there.
- `--sha256 HEX`: the run is refused unless the script has exactly this fingerprint. Assistant-mode runs require it. Script, input, analysis, helper, and startup-file hashes are checked again after the R probe and before the analysis script launches. A startup file may be a link, and is followed. Started as `Rscript`, R is told to read no startup file, its site file included.
- `--timeout SECONDS`, `--title`, `--by`, and `--args ...` (last: the rest goes to the script).

The script finds its places in the environment: `COLLATOR_ANALYSIS_DIR`, `COLLATOR_RESULTS` (a new `results.csv` in the run), `COLLATOR_SESSION` (a new `r-session.txt`), `COLLATOR_RUN_DIR`, and `COLLATOR_HELPER` (the folder with `collator.R`).

The run folder holds `run.json` (the exact argv, the working directory, times, exit status, every fingerprint before and after, the R information, the results check), `stdout.log`, `stderr.log`, `results.csv` and `r-session.txt` if the script wrote them, a copy of the script, and `receipt/`. The receipt is a standard Collator receipt (`collator verify`) of the script, inputs, helper, R startup files, and outputs. Its input entries carry the before-run hash and size, with an after hash only when the content changed, and say whether the file was `present`, `missing`, or could not be checked (`error`) afterward; it holds no absolute paths (`run.json` does, so keep it private).

A run ends `completed`, `failed`, or `timed_out`. A runner exception is recorded as `runner_error` (or `interrupted`), receipted as far as possible, and then raised again. The command exits 3 if any file it was given changed while it ran, 0 for a completed run that changed nothing in its working directory and whose files could all be checked again, and 1 otherwise. Collator snapshots the working directory's regular files before and after: new and rewritten files are fingerprinted, deletions are listed, and at most 500 output entries are sealed with an explicit truncation count. A failed after-snapshot or input fingerprint is an explicit error, not a clean bill and not a list of imaginary deletions.

## The result contract

A script may write `results.csv` with any of these columns; none is required, and extra columns are kept. A file with none of them is raw output and is valid. `analytics results FILE` (and every run) checks the ones present.

| Column | Meaning |
|---|---|
| `outcome`, `contrast` | What was measured, and the ordered contrast (`B - A`: the order is the sign). |
| `estimate`, `unit`, `lower`, `upper` | The value, its unit (an estimate with none is flagged), and its interval. |
| `interval_level`, `interval_method` | A proportion between 0 and 1 (an interval with none is flagged), and how it was made. |
| `n`, `exclusions` | Rows used, and rows left out, as counts. |
| `model`, `converged`, `fallback` | The model, whether it settled, and the simpler model used if it did not. |
| `multiplicity` | The correction applied. |
| `analysis_label` | `prespecified` or `exploratory`. |
| `seed`, `draws_attempted`, `draws_valid` | For simulation: the seed, and how many draws were tried and how many were usable. |

Problems (a lower bound above the upper, an interval level of 95, more valid draws than attempted) are reported and never make a run fail. Empty, `NA`, and `null` cells are missing; `NaN` is invalid, not missing. Numbers use ASCII digits and may use scientific notation. Counts must be whole and nonnegative (apart from the signed seed), so integral `1e+05` is valid while `1.5`, Unicode digits, and `1_000` are not.

## The R helper

`analytics/collator.R` is base R only. A script sources it from `COLLATOR_HELPER`.

| Function | Does |
|---|---|
| `collator_read()` | Reads the analysis folder. Decimal and date fields become numbers and dates; the cell's own text stays as `attr(x, "collator_raw")` and the canonical decimal text as `attr(x, "collator_decimal")`. Warns on unreadable cells and decimals over 15 significant digits, states that R conversion is not exact accounting or reconciliation, and tells you about withheld and unplaced rows. `convert = FALSE` leaves everything as text. Provenance is `attr(data, "collator")`. |
| `collator_unit_check(data, "value")` | Returns the one unit of a value, or stops: no declared unit field, a missing unit, or mixed units. |
| `collator_complete(data, vars)` | The rows with no missing or whitespace-only value in `vars`. It never drops quietly: it says how many and by which variable, and keeps the excluded IDs in `attr(, "collator_excluded")` and the count in `attr(, "collator_n_excluded")`. |
| `collator_result(...)`, `collator_write_result(x)` | One row of the contract, and a new CSV written atomically that never overwrites. |
| `collator_session()` | Writes R, platform, RNG, libraries, and `sessionInfo()` to a new file. It records no environment variables. |

A column's attributes do not survive every R subsetting. The row ID is a column, so provenance by row always does.

R numeric values use double precision and can lose significant digits. The raw and canonical decimal attributes preserve what Collator exported, but they do not make R arithmetic exact. Use Collator for accounting totals, exact reconciliation, and financial rounding; use R numeric conversion for statistical methods where that representation is appropriate.

## Acceptance cases

Each is something a run must get right. The tests cover them with a fake R and made-up ratings (`tests/test_analytics.py`); the helper has a test that runs real R when `COLLATOR_TEST_R` names its command.

1. **Authors' R replay.** A published `Analysis Code.R` reads `CORT_IT_open_data.csv` from its working directory and uses `dplyr` and `moments`. It is downloaded code: read it first. Then put the data file in a folder, run `analytics run "Analysis Code.R" RUN --workdir FOLDER --sha256 <reviewed>` (or `--input` to copy it into a fresh work folder), and compare the printed numbers with the paper. The receipt holds the script's and the data's fingerprints, the R and package versions, and the output. Collator installs nothing: a missing package fails the run, with the error in `stderr.log`.
2. **Ordinal mixed model.** Export the ratings, one row per rating, with listener and melody as fields. A script using `ordinal::clmm` reads `collator_read()` (the IDs are in `data`), fits the model, and writes one result row per coefficient: `model`, `converged`, and `fallback` (the intercepts-only model, if the full one did not settle), `multiplicity = holm`, `analysis_label = prespecified`. `conda run -n singing-r Rscript` is the command. Nothing is averaged per listener on the way.
3. **Whole-listener bootstrap.** Resample whole listeners (the dataset's listener field), not rows. Write `seed`, `draws_attempted`, and `draws_valid`, so a bootstrap that dropped unusable draws says so.
4. **Unit safety.** `collator_unit_check` stops on a value with no declared unit field, an empty unit, or two units. A result row with an estimate and no `unit` is flagged.
5. **Fences.** A fenced row stops the export unless `--allow-withheld`, and its ID and values appear nowhere in the folder; only the count does. A wholly fenced dataset exports nothing.
6. **Changed fingerprints.** An edited analysis folder refuses a run. A script, input, analysis, helper, or startup file that changes during the probe prevents the analysis script from launching. One that changes during a run is named in `inputs_changed` and in the receipt, with its before and after hashes, and the command exits 3. Working-directory rewrites and deletions are also listed. A wrong `--sha256` refuses the run before anything is made.

## What it does not do

It does not prove that the data are right, that a model suits them, or that a script did only what it says. It does not install R or packages, fetch data, or hold a workspace's record of an analysis: the receipt lives in the run folder, and you can seal or file it as you would any receipt. The helper is a convenience; a script that reads `data.csv` with any tool and writes any `results.csv` is just as valid.
