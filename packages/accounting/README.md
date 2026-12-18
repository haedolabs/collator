# Accounting

Look up individual transactions, trace spending to source rows, and compare dated balances. This [package](package.json) reads structured statement exports and existing Collator tables. It does not turn a scanned statement into booked transactions.

## Use an existing ledger

From the Collator checkout, install into the intended workspace:

```sh
bin/collator package install packages/accounting -w ~/Studies/finances
```

Inside that workspace, attach one or more tables. Here `checking_ledger` is an existing table, `Posted` its date column, and the account and currency are known constants:

```sh
collator package bind accounting transactions checking_ledger \
  --map date=Posted --set account=Checking --set currency=USD --why "Use the checking ledger"
collator package rows accounting transactions --where 'payee~market' --since 2026-01-01
collator package report accounting transactions monthly --originals "$INVENTORY_ID" --details
collator package report accounting transactions affidavit --where owner=Joint --until 2026-06-30 --ledger-only
```

To start from a bank CSV instead, use `collator package import accounting transactions ./statement.csv --set account=Checking --set currency=USD --why "Statement export"`. Source files stay unchanged. `package describe accounting --json` gives the column names and aliases. Use `collator trace TABLE/KEY` on a result's row ID; its source locator identifies the entry in the imported file.

An ordinary report groups copies, identifies the current issued edition where the original documents establish one, and compares entries by account, currency, and transaction ID when available. A receipt and a statement can support the same payment without counting it twice. `--details` shows the document register during discovery. A reconciled total still requires a [registered inventory of originals](../../docs/PACKAGES.md#reconcile-a-report-to-originals); `INVENTORY_ID` is its source ID. `--ledger-only` shows provisional sums from the working tables. When a comparison does not pass, `--provisional` shows the same sums with the part of each that agrees with an original entry, and lists the original entries no row accounts for.

## What the reports show

- **`monthly`**: inflows, outflows, and net by account, currency, and month. This includes transfers. A deposit is not necessarily income.
- **`categories`**: monthly movement by assigned category. **`affidavit`**: monthly movement by assigned affidavit line (`fa_line` is accepted) and transaction kind. Both exclude explicitly marked `transfer` and `internal transfer` entries. Blank categories and lines remain visible as unassigned.
- **`parties`**: amounts by recorded owner, account, and currency. Collator does not infer ownership or assign an affidavit line.
- **`balances/as_of`**: the latest recorded balance per distinct account and currency through a date, grouped by recorded owner and kind (such as asset or liability). Earlier snapshots are not added to the latest one. Use a distinct account ID per asset or debt. Signs are as recorded; assets and liabilities remain separate.

```sh
collator package import accounting balances ./balances.csv --set currency=USD --why "Dated statement balances"
collator package report accounting balances as_of --until 2026-06-30 --ledger-only --details
```

Amounts may be signed (`-12.50`, `(12.50)`, or `12.50-`), or split into nonnegative `credit` and `debit` columns. A cell with two readings, such as `1.234,56` or `(-5)`, is reported, never read. Map these according to the statement's sign convention. Dates accept `YYYY-MM-DD` or month/day/four-digit year. Currency is explicit; no exchange rate is assumed. Unreadable amounts, conflicting signs, repeated bank transaction IDs within an account and currency, and tied latest balances are reported with their rows. Without a stable transaction ID, overlapping exports cannot be reliably deduplicated by appearance alone.

Installing creates a `financial` fence if the workspace lacks one. New financial imports are searchable by the person and closed to models, assistants, and exports by default. Binding a table preserves its own fences; the accounting view also respects the financial fence. The CLI reads the rows locally. `collator ask --tools` can use the reports within the model's permissions. `--for-export --json` applies export permissions for downstream data. Removing the package preserves the records and their protection.
