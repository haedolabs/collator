# Check Images

Visible check attributes for reviewed image observations. This [package](package.json) asks for the check number, date, payee, payor, amount, memo, and account number without inferring unreadable fields. It applies the `financial` fence and reads check text by default.

Use `collator media add CAPTURES --subject ID --package check-images`, review the observations, and record reviewed items in Statement Ledger's `items` dataset. PDF pages require a separate image file before media intake.
