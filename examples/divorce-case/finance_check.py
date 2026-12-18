#!/usr/bin/env python3
"""Run the invented Divorce Finance lifecycle through the real packages and projection engine."""
import json
import os
from decimal import Decimal
from pathlib import Path
import tempfile

from collator import ROOT, financial_chronology, package_tables, packages, workspace


FIXTURE = ROOT / "examples/divorce-case/finance_lifecycle.json"
KEYS = {
    "balances": "balance", "transactions": "transaction_id", "items": "item", "milestones": "milestone",
    "classifications": "decision", "positions": "position", "allocations": "allocation", "transfers": "transfer",
    "obligation_terms": "term", "charges": "charge", "payment_allocations": "allocation", "claims": "claim",
    "claim_amounts": "entry", "credit_adjustments": "credit",
}


def expect(condition, message):
    if not condition:
        raise AssertionError(message)


def amount(rows, empty=None, **wanted):
    selected = [row for row in rows if all(row.get(key) == value for key, value in wanted.items())]
    if not selected and empty is not None:
        return empty
    expect(selected and all(row["complete"] for row in selected), f"Incomplete or absent total: {wanted}")
    return format(financial_chronology.totals.exact_sum([Decimal(row["amount"]) for row in selected]), "f")


def build(root, fixture):
    ws = workspace.init(root / "invented-matter", "court-matter")
    for package in ("accounting", "financial-chronology", "divorce-finance"):
        packages.install(ws, ROOT / "packages" / package, why="Invented lifecycle acceptance")
    for package, datasets in fixture["datasets"].items():
        for dataset, input_rows in datasets.items():
            key = KEYS[dataset]
            rows = []
            for index, input_row in enumerate(input_rows, 1):
                row = dict(input_row)
                row["id"] = row.get("id") or f"{dataset}-{index}"
                expect(row.get(key) is not None, f"{dataset} row {index} lacks {key}")
                rows.append(row)
            path = root / f"{package}-{dataset}.json"
            path.write_text(json.dumps(rows), encoding="utf-8")
            package_tables.import_table(ws, package, dataset, path, table=f"{package}_{dataset}",
                                        why="Invented lifecycle acceptance")
    expect({p["id"] for p in packages.installed(ws)} == set(fixture["packages"]), "Package activation differs from the fixture")
    return ws


def project(ws, fixture, current=False):
    expected = fixture["expected"]["current_actual" if current else "baseline"]
    classes = [row["decision"] for row in fixture["datasets"]["financial-chronology"]["classifications"]]
    return financial_chronology.project(ws, {
        "as_of": expected["as_of"],
        "currency": fixture["currency"],
        "scenario": "invented acceptance",
        "position": fixture["expected"]["positions"]["order"] if current else None,
        "selected": {
            "values": [],
            "classifications": classes,
            "milestones": [fixture["expected"]["baseline"]["milestone"]],
        },
    })


def check(root):
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    ws = build(root, fixture)
    baseline = project(ws, fixture)
    current = project(ws, fixture, current=True)
    expected = fixture["expected"]

    expect(baseline["schema"] == current["schema"] == "factualfilings.finance-chronology/0.1", "Projection contract changed")
    expect(baseline["selection"]["milestones"] == [expected["baseline"]["milestone"]], "Baseline milestone was not selected")
    expect(not baseline["allocations"], "Later allocations contaminated the baseline")
    expect(not baseline["transfers"], "Later actual transfers contaminated the baseline")

    totals = baseline["totals"]["values"]
    for classification in ("marital", "nonmarital"):
        assets = amount(totals, kind="asset", classification=classification)
        debts = amount(totals, kind="debt", classification=classification,
                       empty="0" if expected["baseline"][classification + "_debts"] == "0" else None)
        expect(assets == expected["baseline"][classification + "_assets"], classification + " assets differ")
        expect(debts == expected["baseline"][classification + "_debts"], classification + " debts differ")
        net = amount(baseline["totals"]["net"], classification=classification)
        expect(net == expected["baseline"][classification + "_net"], classification + " net differs")
    expect(amount(totals, kind="asset") == expected["baseline"]["recorded_assets"], "Recorded assets differ")
    expect(amount(totals, kind="debt") == expected["baseline"]["recorded_debts"], "Recorded debts differ")

    current_totals = current["totals"]["values"]
    for party, wanted in expected["current_actual"]["parties"].items():
        assets = amount(current_totals, party=party, kind="asset")
        debts = amount(current_totals, party=party, kind="debt", empty="0" if wanted["debts"] == "0" else None)
        expect(assets == wanted["assets"], f"Current {party} assets differ")
        expect(debts == wanted["debts"], f"Current {party} debts differ")
    checking = next(row for row in current["items"] if row["item"] == "checking")
    selected = next(row for row in checking["value_observations"] if row["selected"])
    expect(selected["owner"] == "respondent", "Current checking owner is not the selected observation's owner")

    for item, wanted in expected["agreement_allocations"].items():
        allocation = next(row for row in current["allocations"]
                          if row["position"] == expected["positions"]["agreement"] and row["item"] == item)
        expect((allocation["party"], allocation["projected_amount"]) == (wanted["party"], wanted["amount"]),
               f"Agreement allocation differs for {item}")
    transfer = next(row for row in current["transfers"] if row["transfer"] == expected["actual_transfer"]["transfer"])
    expect(transfer["amount"] == expected["actual_transfer"]["amount"], "Actual transfer amount differs")
    expect(transfer["origin"]["origin"] is not None, "Actual transfer lost its source row")

    obligations = current["obligations"]
    support = next(row for row in obligations["totals"]["obligations"] if row["term"] == expected["support"]["term"])
    for key, wanted in (("charged", "ordered"), ("reviewed_paid", "reviewed_payments"), ("difference", "difference"),
                        ("underpayment", "underpaid"), ("overpayment", "overpaid")):
        expect(support[key] == expected["support"][wanted], f"Support {key} differs")
    expect(support["coverage_complete"] and support["complete"], "Support coverage is not complete")
    claim = next(row for row in obligations["totals"]["claims"] if row["claim"] == expected["claim"]["claim"])
    expect(claim["amount_kind"] == "asserted" and claim["amount"] == expected["claim"]["amount"], "Claim assertion differs")
    expect(obligations["rules"]["claims_in_actual_net"] is False, "A claim entered actual net")
    expect(not current["coverage"]["not_projected_datasets"], "Installed datasets remain unprojected")
    expect(not baseline["obligations"]["charges"] and not baseline["obligations"]["applications"]
           and not baseline["obligations"]["claims"], "Future obligations or claims contaminated the baseline")
    expect(all(row["item"] not in ("operating", "support-account") for row in current["items"]),
           "Income or expense flows entered balance-sheet items")
    return baseline, current


def main():
    with tempfile.TemporaryDirectory(prefix="collator-finance-acceptance-") as folder:
        root = Path(folder)
        os.environ["COLLATOR_CACHE_DIR"] = str(root / "cache")
        os.environ["COLLATOR_CONFIG_DIR"] = str(root / "config")
        for marker in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "OPENCODE_SESSION_ID", "COLLATOR_ASSISTANT", "EE_ASSISTANT"):
            os.environ.pop(marker, None)
        baseline, current = check(root)
    print("Invented Divorce Finance lifecycle passed real baseline and current projections.")
    print(f"Baseline: {len(baseline['items'])} items; no later allocations or transfers.")
    print(f"Current: {len(current['events'])} events; {len(current['transfers'])} actual transfer; exact party totals matched.")


if __name__ == "__main__":
    main()
