#!/bin/bash
# The divorce example: a person representing themselves in a made-up divorce keeps the case's records with
# their proof, totals the bank records, weighs both sides of the question a motion asks, checks the motion
# against what was said before and against the record, and keeps receipts. Every name, date, amount, case,
# and law here is made up.
#
#   examples/divorce-case/demo.sh [workspace folder]
#
# One command per step. The workspace and the pages it writes go in new folders outside the repository (a
# temporary one unless you name one); nothing is sent anywhere.
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
IN="$HERE/inputs"
COLLATOR="$HERE/../../bin/collator"
if python3 -I -c 'import sys; sys.path.insert(0, sys.argv[1]); from collator.rules import assistant_mode; sys.exit(not assistant_mode())' "$HERE/../.."; then
  echo "A person must run this example, in their own terminal: it weighs a clinic's note that is fenced from AI assistants. Nothing was made. An assistant can run examples/reincarnation-research/demo.sh." >&2
  exit 1
fi
WS="${1:-$(mktemp -d)/divorce-demo}"
OUT="$(dirname "$WS")/divorce-demo-pages"
mkdir -p "$OUT"
step() { echo; echo "== $*"; }
id_of() { "$COLLATOR" sources -w "$WS" | awk -v n="$1" '$NF == n || $4 == n {print $1; exit}'; }
first() { awk '{sub(/:$/, "", $1); print $1; exit}'; }

step "1. Make a workspace for the case"
"$COLLATOR" init "$WS" --profile court-matter --name "In re the Marriage of Pat Example and Sam Example (made up)"

step "2. Take in the records; the school's emails are about a child and the clinic's note is about health, so each is fenced"
"$COLLATOR" add "$IN/evidence" "$IN/law" "$IN/texts.txt" -w "$WS"
"$COLLATOR" add "$IN/school-emails.mbox" --fence minor -w "$WS"
"$COLLATOR" add "$IN/doctor-note.txt" --fence health -w "$WS"
"$COLLATOR" private add "Robin" -w "$WS"

step "3. Take in the tables: the documents with their Bates numbers, the exhibits, the bank ledger, and what must never be said again"
"$COLLATOR" add-table "$IN/documents.csv" --base "$IN" --why "the documents produced, with their Bates numbers" -w "$WS"
"$COLLATOR" add-table "$IN/exhibits.csv" --base "$IN" --why "the motion's exhibits" -w "$WS"
"$COLLATOR" add-table "$IN/bank.csv" --why "the bank ledger, January and February" -w "$WS"
"$COLLATOR" add-table "$IN/never-repeat.csv" --role never-repeat --why "a mistake once made, never to be repeated" -w "$WS"

step "4. Search: every hit carries its place, and the clinic's note is found and marked"
"$COLLATOR" find "hours a week" -w "$WS"

step "5. Keep the facts as records, each with the words it rests on"
ORDER=$(id_of order.pdf)
STATEMENT=$(id_of bank-statement.pdf)
LETTER=$(id_of employer-letter.txt)
TEXTS=$(id_of texts.txt)
"$COLLATOR" record add event --set date=2026-03-03 --set what="Hearing moved to March 3" \
  --quote "The hearing on the motion to modify support is moved to March 3, 2026" --at "$ORDER#p1" \
  --why "from the order of February 20" -w "$WS"
"$COLLATOR" record add deadline --set due=2026-03-01 --set what="Financial affidavits exchanged" --set basis="Order of February 20" --set status=open \
  --quote "exchange financial affidavits by March 1, 2026" --at "$ORDER#p1" \
  --why "from the order of February 20" -w "$WS"
"$COLLATOR" record add event --set date=2026-02-01 --set what="Hours reduced to 24 a week" \
  --quote "your schedule is reduced to 24 hours a week" --at "$LETTER#l3" --why "from the employer's letter" -w "$WS"
"$COLLATOR" record add figure --set label="February payroll deposit" --set value=744 --set unit=USD --set as_of=2026-02-06 \
  --quote "February 6 Payroll deposit \$744.00" --at "$STATEMENT#p2" --why "from the bank statement" -w "$WS"
"$COLLATOR" record add event --set date=2026-02-27 --set what="Pickup missed" \
  --quote "I can't make the 5 pm pickup today." --at "$TEXTS#l2" --why "from the text messages" -w "$WS"

step "6. The timeline: every line with its proof"
"$COLLATOR" timeline -w "$WS"

step "7. Total the bank ledger by category and month, each total naming its rows, with a receipt"
"$COLLATOR" total bank --sum amount --group category --month date --html "$OUT/bank-totals.html" --seal -w "$WS"

step "8. The question the motion asks: both sides' answers, what each must show, and what weighs on it"
ISSUE=$("$COLLATOR" issue add "Should child support be modified?" --why "the question the motion asks" -w "$WS" | first)
PAT=$("$COLLATOR" issue theory "$ISSUE" "Yes: Pat's income fell when a doctor reduced Pat's hours" --offered-by "Pat" --why "the motion's answer" -w "$WS" | first)
SAM=$("$COLLATOR" issue theory "$ISSUE" "No: the change is short and will be reviewed" --offered-by "Sam" --why "the other side's answer" -w "$WS" | first)
INCOME=$("$COLLATOR" issue part "$PAT" "Pat's income changed substantially" --why "what the statute asks" -w "$WS" | first)
CHOSEN=$("$COLLATOR" issue part "$PAT" "The change was not Pat's choice" --why "what the opinion asks" -w "$WS" | first)
SHORT=$("$COLLATOR" issue part "$SAM" "The change ends within weeks" --why "what Sam must show" -w "$WS" | first)
"$COLLATOR" weigh bank/T9 "$INCOME" for --why "the February payroll deposit is \$744, against \$1,240 in January" -w "$WS"
"$COLLATOR" weigh "$(id_of doctor-note.txt)" "$CHOSEN" for --why "a doctor ordered light duty" -w "$WS"
"$COLLATOR" weigh "$LETTER" "$SHORT" unclear --why "six weeks, and then a review: it may end, or not" -w "$WS"
"$COLLATOR" issue show "$ISSUE" --html "$OUT/issue.html" -w "$WS"

step "9. Check the financial affidavit filed in January, and seal it: what was said before"
"$COLLATOR" check "$IN/affidavit-2026-01-15.txt" --seal -w "$WS"

step "10. Check the first draft of the motion (it has problems on purpose)"
"$COLLATOR" check "$IN/motion-to-modify/draft-1.txt" -w "$WS" || echo "(The check stopped the draft, as it should.)"

step "11. Check the corrected draft, with its citation map, and keep a receipt of it"
"$COLLATOR" check "$IN/motion-to-modify/draft-2.txt" --seal -w "$WS"

step "12. Ask a local model, if the Local Models Hub has one loaded; each sentence of the answer is checked"
"$COLLATOR" ask "Why did Pat's pay fall, and since when?" -w "$WS" || echo "(Ask needs a local model loaded in the Local Models Hub; skipped.)"

step "13. Verify every receipt"
for RECEIPT in $("$COLLATOR" receipts -w "$WS" | awk '/^rct-/ {print $1}'); do
  "$COLLATOR" verify "$RECEIPT" -w "$WS"
done

step "14. Where things stand on February 25, 2026: what is due, the handling rules, what waits on Pat, and what the record covers"
HOURS=$("$COLLATOR" find "Hours reduced" --type event -w "$WS" | awk '/^1\./ {print $2; exit}')
"$COLLATOR" add --tag "$HOURS" core --why "the change the motion rests on" -w "$WS"
"$COLLATOR" gap add texts --end 2026-02-26 --reason "the phone's export starts on February 27" --why "the export's own first date" -w "$WS"
COLLATOR_TODAY=2026-02-25 "$COLLATOR" brief -w "$WS"

echo
echo "The workspace is at $WS, and its pages at $OUT"
echo "Open it in a browser with: $COLLATOR page -w $WS"
