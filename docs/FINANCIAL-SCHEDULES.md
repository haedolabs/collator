# Financial schedules

`financial-schedule` arranges one existing Financial Chronology projection for a local work product. It does not select new inputs or calculate replacement totals.

```sh
collator financial-schedule '{"as_of":"2090-06-30","currency":"USD","position":"position-order","selected":{"values":[],"classifications":["class-camera"],"milestones":[]}}' --json -w /path/to/invented-workspace
```

The request is the same object accepted by `financial_chronology.project`. Its `boundary` and `for_export` rules apply before the projection and schedule are assembled. A generated schedule has schema `factualfilings.financial-schedule/0.1` and contains:

- exact account values, projection totals, net totals, positions, allocations, remainders, actual transfers, payment applications and coverage, obligation periods, and claim amounts;
- stable row IDs and structured references from each total to its contributing rows;
- account and obligation-period coverage, dataset coverage, reconciliation status, explicit exclusions, and known gaps;
- exact decimal strings or null, with value and review states kept separately; and
- a separate `evidence_appendix` with schema `factualfilings.financial-evidence-appendix/0.1`, native locators, source fingerprints, record revisions, and the schedule rows using each entry.

`complete` requires no known gaps and every applicable originals reconciliation to match. `provisional` retains exact supplied values while identifying incomplete, unresolved, withheld, or unreconciled inputs. `blocked` identifies a blocked reconciliation and retains its findings. None is a filing, service, acceptance, or legal-sufficiency record.

All financial arithmetic remains in the selected projection and its Collator calculators. The schedule does not infer owners, classifications, allocations, equal splits, currency conversions, or complete coverage. Credits and claims remain separate from actual differences. Withheld rows contribute counts only; their identities and values are not added to the appendix.

`collator.financial_schedule.build(projection)` is the pure adapter for an already obtained projection. `schedule(ws, request)` performs the single projection read and then builds the schedule. Factual Filings owns HTML and CSV presentation.
