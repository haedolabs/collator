# First steps with Collator

[By Haedo Labs™.](https://haedolabs.com/)

Try a hearing notice and a small study. All the records are invented. Both exercises work offline with the Collator source folder and Python 3.9 or later. Open Terminal in that folder and run `python3 --version` to check.

## Run both checks automatically

```sh
python3 -m unittest discover -s tests -p test_acceptance.py -v
```

Expect two tests and `OK`. Each test creates its own workspace, finds a planted error, checks the correction, seals it and verifies the receipt after removing the working files outside the workspace. The tests remove their temporary folders when they finish.

## Walk through the same records

For a copy you can inspect, run the following blocks in order in one Terminal window. The first creates a fresh practice folder, with its own settings and cache. The settings apply only to these practice commands.

```sh
practice=$(mktemp -d)
echo "$practice"
practice_collator() {
  COLLATOR_CONFIG_DIR="$practice/settings" COLLATOR_CACHE_DIR="$practice/cache" \
    COLLATOR_AUTO=0 bin/collator "$@"
}
```

### Check a filing against a hearing notice

```sh
court="$practice/court"
practice_collator init "$court" --profile court-matter
printf 'Notice\nThe hearing moved to March 3, 2026.\n' > "$practice/notice.txt"
practice_collator add "$practice/notice.txt" -w "$court"
practice_collator find "hearing" -w "$court"
```

The line you want is `src-2b50b91a4c01#l2`. The first part identifies this exact file. The last part points to line 2. If you changed the notice, use the address from your search.

```sh
place='src-2b50b91a4c01#l2'
practice_collator record add event --set date=2026-03-03 --set 'what=Hearing moved' \
  --quote 'The hearing moved to March 3, 2026.' --at "$place" \
  --why 'Date on the notice' -w "$court"
practice_collator timeline --csv "$practice/events.csv" -w "$court"
cat "$practice/events.csv"
```

Look for a verified event on March 3 with the words and their address. Now change one word in the filing.

```sh
printf 'The notice says “The hearing returned to March 3, 2026.” [%s].\n' "$place" > "$practice/filing.txt"
practice_collator check "$practice/filing.txt" -w "$court"
```

The check should stop with **Fix before it leaves**. The date is right, but the notice says “moved”. Correct the quote and keep the report with the filing.

```sh
printf 'The notice says “The hearing moved to March 3, 2026.” [%s].\n' "$place" > "$practice/filing.txt"
practice_collator check "$practice/filing.txt" --seal -w "$court"
```

### Check a manuscript against a table

Seal the table before analysis. The first row says 37 participants and the second says 38.

```sh
study="$practice/study"
practice_collator init "$study" --profile research-archive
printf 'id,participants\nA,37\nB,38\n' > "$practice/counts.csv"
practice_collator seal "$practice/counts.csv" --add --title 'Enrollment before analysis' -w "$study"
practice_collator add-table "$practice/counts.csv" --why 'Enrollment by study' -w "$study"
printf 'The study enrolled 38 participants [counts/A].\n' > "$practice/paper.txt"
practice_collator check "$practice/paper.txt" -w "$study"
```

Look for a request to review **38 participants**. The number appears in the table, but the manuscript cites row A. This finding calls for a person to check the count. The command can finish successfully with that question open.

```sh
printf 'The study enrolled 37 participants [counts/A].\n' > "$practice/paper.txt"
practice_collator check "$practice/paper.txt" --seal -w "$study"
```

### Verify the three receipts

```sh
for workspace in "$court" "$study"; do
  for receipt in "$workspace"/receipts/rct-*; do
    practice_collator verify "$receipt" -w "$workspace"
  done
done
```

Expect one receipt for the filing, one for the original table and one for the manuscript. Each should report an intact seal and unchanged files. The receipts show which files still match the copies sealed here. Establishing when those files existed would require an independent timestamp. The checks cannot establish whether the notice or the study is true.

Run `open "$practice"` to inspect the files. The practice folder is temporary. Move it somewhere permanent if you want to keep it.
