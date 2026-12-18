#!/bin/bash
# The reincarnation research example: a researcher re-analyses a made-up archive of children's cases that
# a made-up study published. The preregistration is sealed before the analysis runs and the interview notes
# before the identification, the analysis keeps a receipt, rival explanations are weighed, and the
# manuscript is checked against the study's pages and the data before it is submitted. Every case, name,
# and number here is made up.
#
#   examples/reincarnation-research/demo.sh [workspace folder]
#
# One command per step. The inputs are copied to a work folder first, so nothing is written into the
# repository; nothing is sent anywhere.
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
COLLATOR="$HERE/../../bin/collator"
WS="${1:-$(mktemp -d)/research-demo}"
WS="$(python3 -c 'from pathlib import Path; import sys; print(Path(sys.argv[1]).expanduser().resolve())' "$WS")"
WORK="$(dirname "$WS")/research-demo-work"
OUT="$(dirname "$WS")/research-demo-pages"
step() { echo; echo "== $*"; }
id_of() { "$COLLATOR" sources -w "$WS" | awk -v n="$1" '$NF == n || $4 == n {print $1; exit}'; }
first() { awk '{sub(/:$/, "", $1); print $1; exit}'; }
mkdir -p "$WORK" "$OUT"
cp -R "$HERE/inputs/." "$WORK/"
cd "$WORK"

step "1. Make a workspace for the archive"
"$COLLATOR" init "$WS" --profile research-archive --name "A re-analysis of a case archive (made up)"

step "2. Take in the published study, an earlier survey, and the bibliography that names them"
"$COLLATOR" add papers -w "$WS"
"$COLLATOR" add-table sources.csv --base . --why "the bibliography: each key, its file, and its printed pages" -w "$WS"

step "3. Seal the preregistration before the analysis runs"
"$COLLATOR" seal preregistration.txt --add --title "Preregistration, sealed before the analysis" -w "$WS"
echo "(In real use, add --timestamp with a time-stamping authority, so the date is attested by someone else.)"

step "4. Take in case C-07: the interview notes (a scan, read by OCR), sealed before the identification, and the identification memo, fenced as identifying"
"$COLLATOR" add case-C-07/notes-1987-03-02.png -w "$WS"
NOTES=$(id_of notes-1987-03-02.png)
"$COLLATOR" seal "$NOTES" --title "Case C-07 notes, sealed before identification" -w "$WS"
"$COLLATOR" add case-C-07/memo-identification.txt --fence identifying -w "$WS"
"$COLLATOR" private add "Ash" -w "$WS"

step "5. Run the preregistered analysis, and keep a receipt of its script, data, and output"
"$COLLATOR" run --title "The preregistered analysis" --output results.json -w "$WS" -- python3 analysis.py data/coded.csv results.json
"$COLLATOR" add results.json -w "$WS"
"$COLLATOR" add-table data/coded.csv --name coded --id case_id --why "the archive's coded cases" -w "$WS"
RESULTS=$(id_of results.json)
R=$(python3 -c "import json; print(json.load(open('results.json'))['r_violent_age'])")
python3 -c 'from pathlib import Path; import sys
p = Path("manuscript-2.md")
text = p.read_text()
marker = "@analysis2096"
if marker not in text:
    raise SystemExit("manuscript-2.md has no @analysis2096 citation to replace")
p.write_text(text.replace(marker, sys.argv[1]))' "$RESULTS"

step "6. Keep the case, the child's statement, and a figure as records"
CASE=$("$COLLATOR" record add case --set case_id=C-07 --set summary="Interview in March 1987" --why "from the notes" -w "$WS" | first)
"$COLLATOR" record add statement --set case="$CASE" --set said="Lived by the mill" \
  --set recorded_on=1987-03-02 --set recorded_by=interviewer --set relative_to_identification=before \
  --quote "The child said she lived by the mill" --at "$NOTES#p1" --why "from the interview notes" -w "$WS"
"$COLLATOR" record add figure --set label="r, a violent death and the age of first speaking" --set value="$R" \
  --quote "$R" --at "$RESULTS#json:/r_violent_age" --why "from the analysis output" -w "$WS"

step "7. The timeline of what was recorded, and when"
"$COLLATOR" timeline -w "$WS"

step "8. Count the cases by how the previous personality died, each count naming its rows"
"$COLLATOR" total coded --group violent_death --html "$OUT/coded-counts.html" -w "$WS"

step "9. Where do the children's statements come from? Rival explanations, what each predicts, and what weighs on it"
ISSUE=$("$COLLATOR" issue add "Where do the children's statements come from?" --why "the question the re-analysis weighs" -w "$WS" | first)
LIFE=$("$COLLATOR" issue theory "$ISSUE" "A previous life the child remembers" --offered-by "the original study" --why "the study's answer" -w "$WS" | first)
NORMAL=$("$COLLATOR" issue theory "$ISSUE" "Normal sources: the child heard about the family" --offered-by "the critics" --why "the usual rival" -w "$WS" | first)
EARLY=$("$COLLATOR" issue part "$LIFE" "A violent death goes with earlier speaking" --why "the study's claim" -w "$WS" | first)
BEFORE=$("$COLLATOR" issue part "$NORMAL" "Statements recorded before identification are verified less often than later ones" --why "what normal sources predict" -w "$WS" | first)
"$COLLATOR" weigh "$RESULTS#json:/r_violent_age" "$EARLY" for --why "r is below zero, though weaker than the study's" -w "$WS"
"$COLLATOR" weigh "$RESULTS#json:/welch_t" "$BEFORE" against --why "about as often before as after: t is near zero" -w "$WS"
"$COLLATOR" issue show "$ISSUE" --html "$OUT/issue.html" -w "$WS"

step "10. Check the first manuscript (it has problems on purpose)"
"$COLLATOR" check manuscript-1.md -w "$WS" || echo "(The check stopped the manuscript, as it should.)"

step "11. Check the corrected manuscript, with its citation map, and keep a receipt of it"
"$COLLATOR" check manuscript-2.md --seal -w "$WS"

step "12. Ask a local model, if the Local Models Hub has one loaded; each sentence of the answer is checked"
"$COLLATOR" ask "What did the child in case C-07 say, and was it recorded before the identification?" -w "$WS" || echo "(Ask needs a local model loaded in the Local Models Hub; skipped.)"

step "13. Verify every receipt"
for RECEIPT in $("$COLLATOR" receipts -w "$WS" | awk '/^rct-/ {print $1}'); do
  "$COLLATOR" verify "$RECEIPT" -w "$WS" --in "$WORK"
done

step "14. Where things stand: the handling rules, what waits on a person, and what the archive covers"
"$COLLATOR" gap add "interview recordings" --reason "the archive kept notes, not recordings, before 2010" --why "the archive's own note" -w "$WS"
"$COLLATOR" brief -w "$WS"

echo
echo "The workspace is at $WS, and its pages at $OUT"
echo "Open it in a browser with: $COLLATOR page -w $WS"
