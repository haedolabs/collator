# Packages

A package adds record types, datasets, reports, visual labels, or document formats to a workspace. Each is a folder here with a `package.json` and a README. A package holds no code: Collator checks its declarations before installing it, and a workspace keeps the exact version it installed.

Every package below ships with Collator and is tested with it. None is active until a workspace installs it.

## Install one

In the page, open **Plugins**, choose a workspace, and turn the package on. Or, from the Collator folder:

```sh
bin/collator package available
bin/collator package install packages/accounting -w ~/Studies/finances
```

Install what a package needs first. A package from elsewhere installs the same way from its own folder; run `bin/collator package check <folder>` before installing it. `package remove` turns a package off and keeps its data. How to write one: [the package language](../docs/PACKAGES.md) and [document formats](../docs/FORMATS.md).

## Accounting and statements

The base for financial records, and what builds on it.

| Package | Version | Needs | What it adds |
|---|---|---|---|
| [accounting](accounting/README.md) | 1.1.0 | nothing | Statement entries, cash movement, spending categories, financial affidavit lines, and dated assets and liabilities. |
| [statement-ledger](statement-ledger/README.md) | 0.6.0 | accounting 1.1.0 | Entities, accounts, and statement periods for bank and card records. |
| [financial-chronology](financial-chronology/README.md) | 0.3.0 | accounting 1.1.0 | Reusable, source-backed financial items, events, positions, allocations, obligations, claims, and scenarios. |
| [divorce-finance](divorce-finance/README.md) | 0.3.0 | accounting 1.1.0, financial-chronology 0.3.0 | Marital classification and division semantics layered on the generic Financial Chronology package. |

## Statement and export formats

Each reads one institution's statements or exports into Accounting. They hold only document formats: line patterns and the printed totals each statement must reconcile to.

| Package | Version | Needs | What it adds |
|---|---|---|---|
| [amazon-order-records](amazon-order-records/README.md) | 1.1.0 | accounting 1.1.0 | Amazon order and item history formats. |
| [american-express-statements](american-express-statements/README.md) | 1.2.0 | accounting 1.1.0 | American Express statement and activity formats. |
| [apple-card-statements](apple-card-statements/README.md) | 1.3.0 | accounting 1.1.0 | Apple Card statement and export formats. |
| [bank-of-america-statements](bank-of-america-statements/README.md) | 1.1.0 | accounting 1.1.0 | Bank of America statement and activity formats. |
| [cash-app-statements](cash-app-statements/README.md) | 1.1.0 | accounting 1.1.0 | Cash App statement and complete-history formats. |
| [chase-amazon-rewards-statements](chase-amazon-rewards-statements/README.md) | 1.1.0 | accounting 1.1.0 | Historical Chase Amazon Rewards statement formats. |
| [chase-checking-statements](chase-checking-statements/README.md) | 1.1.0 | accounting 1.1.0 | Chase checking statement formats. |
| [chase-prime-visa-statements](chase-prime-visa-statements/README.md) | 1.2.0 | accounting 1.1.0 | Chase Prime Visa statement formats. |
| [citi-simplicity-statements](citi-simplicity-statements/README.md) | 1.2.0 | accounting 1.1.0 | Citi Simplicity statement formats. |
| [coinbase-statements](coinbase-statements/README.md) | 1.1.0 | accounting 1.1.0 | Coinbase statement formats. |
| [forbright-statements](forbright-statements/README.md) | 1.1.0 | accounting 1.1.0 | Forbright statement formats. |
| [paypal-statements](paypal-statements/README.md) | 1.1.0 | accounting 1.1.0 | PayPal statement and transaction-history formats. |
| [rocket-mortgage-statements](rocket-mortgage-statements/README.md) | 1.1.0 | accounting 1.1.0 | Rocket Mortgage statement formats. |
| [schwab-statements](schwab-statements/README.md) | 1.2.0 | accounting 1.1.0 | Charles Schwab statement and balance formats. |
| [td-ameritrade-statements](td-ameritrade-statements/README.md) | 1.1.0 | accounting 1.1.0 | TD Ameritrade statement formats. |
| [usbank-statements](usbank-statements/README.md) | 1.1.0 | accounting 1.1.0 | U.S. Bank statement and activity export formats. |
| [venmo-statements](venmo-statements/README.md) | 1.1.0 | accounting 1.1.0 | Venmo statement and transaction-history formats. |
| [voya-retirement-statements](voya-retirement-statements/README.md) | 1.1.0 | accounting 1.1.0 | Voya retirement statement formats. |
| [wells-fargo-statements](wells-fargo-statements/README.md) | 1.1.0 | accounting 1.1.0 | Wells Fargo checking statement formats. |
| [xerox-payroll](xerox-payroll/README.md) | 1.0.0 | accounting 1.1.0 | Xerox and ADP earnings-statement formats. |

## Photographs

Labels and measurements for reviewed photographs.

| Package | Version | Needs | What it adds |
|---|---|---|---|
| [check-images](check-images/README.md) | 0.1.0 | nothing | Visible check attributes for reviewed image observations. |
| [dermatology](dermatology/README.md) | 2.3.0 | nothing | Measure visible follicle patterns across photographs and describe skin and detached material. |
