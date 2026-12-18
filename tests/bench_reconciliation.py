"""Compare a full source-to-publication report with independent integer sums. Made-up files only.

Run from the checkout: PYTHONPATH=. python3 tests/bench_reconciliation.py
"""
import csv
import json
import tempfile
import time
from collections import Counter
from decimal import Decimal
from pathlib import Path
from statistics import median

from _helpers import TempCache
from collator import ROOT, package_reports, package_tables, packages, reconciliation, sources, workspace


def measure(run, check):
    times = []
    for i in range(4):
        start = time.perf_counter()
        result = run()
        elapsed = time.perf_counter() - start
        check(result)
        if i:
            times.append(elapsed)
    return median(times)


def benchmark(root, n):
    ws = workspace.init(root / "workspace", "research-archive")
    packages.install(ws, ROOT / "packages/accounting")

    def register(path):
        return sources.add_paths(ws, [path]).added[0]["id"]

    bank, book, publication = (root / name for name in ("activity.csv", "assigned.csv", "publication.csv"))
    cents = Counter()
    with bank.open("w", newline="") as a, book.open("w", newline="") as b:
        src, dst = csv.writer(a), csv.writer(b)
        src.writerow(["Date", "Account", "Signed amount", "Currency", "Transaction ID"])
        dst.writerow(["id", "Date", "Account", "Assigned", "Currency", "Transaction ID", "affidavit_line", "source", "locator"])
        for i in range(1, n + 1):
            day, line, ident = f"2090-04-{1 + i % 30:02}", "Section " + str(i % 9), "item-" + str(i)
            v = (-1 if i % 3 == 0 else 1) * (1000 + i * 19 % 10007)
            cents[line] += v
            row = [day, "Sample", str(Decimal(v).scaleb(-2)), "USD", ident]
            src.writerow(row)
            dst.writerow([str(i), *row, line, bank.name, "row:" + str(i)])
    sid = register(bank)
    package_tables.import_table(ws, "accounting", "transactions", book, table="book", mapping={"amount": "Assigned"}, why="fictional compilation")
    with publication.open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["Month", "Unit", "Section", "Kind", "Net"])
        for line, amount in cents.items():
            writer.writerow(["2090-04", "USD", line, "", Decimal(amount).scaleb(-2)])
    pub = register(publication)
    window = {"since": "2090-04-01", "until": "2090-04-30"}
    plan = {"schema_version": 1, "package": {"id": "accounting", "version": "1.1.0"}, "dataset": "transactions", "report": "affidavit", **window,
            "coverage": {"sample": {"account": "Sample", "currency": "USD"}}, "sources": [{"source": sid, "series": "sample", **window}],
            "assign_from_table": ["affidavit_line"], "publication": {"source": pub, "month": "Month", "unit": "Unit", "net": "Net",
                                                                    "by": {"affidavit_line": "Section", "kind": "Kind"}}}
    inv = root / "inventory.json"
    inv.write_text(json.dumps(plan))
    iid = register(inv)

    def report():
        return package_reports.query(ws, "accounting", "transactions", "affidavit", **window)

    def discovered(result):
        search = result["reconciliation"]["discovery"]
        assert not result["groups"] and search["row_counts"] == {"at_citation": n}
        assert search["candidate_places_in_window"] == n

    def matched(result):
        check = result["reconciliation"]
        assert check["matched"] == n and check["publication"]["matched"] == len(cents)
        assert {g["by"]["affidavit_line"]: Decimal(g["net"]) * 100 for g in result["groups"]} == dict(cents)
        assert all(g["published_at"].startswith(pub + "#") and all(row["original"]["at"].startswith(sid + "#") and row["assignments"]
                   for row in g["rows"]) for g in result["groups"])

    discovery = measure(report, discovered)
    reconciliation.use_inventory(ws, "accounting", "transactions", "affidavit", iid, "Independent original and separate publication")
    strict = measure(report, matched)
    print(f"{n:,} original entries, {len(cents)} published groups; warm medians of three reports: "
          f"candidate search {discovery:.2f} s; original, assignment, grouping, and publication check {strict:.2f} s.")


if __name__ == "__main__":
    with TempCache(), tempfile.TemporaryDirectory() as tmp:
        benchmark(Path(tmp), 10000)
