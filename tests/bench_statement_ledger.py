"""Time the statement engine and check household cash flow against an integer-cent oracle."""
import argparse
import csv
import hashlib
import json
import tempfile
import time
from collections import Counter
from datetime import date
from pathlib import Path

from collator import (
    ROOT, activity_report, daily_balances, household_cashflow, package_tables, packages, relations, sources,
    statement_ledger, statement_register, transfer_matching, workspace,
)
from _helpers import PROFILES, TempCache


def money(cents):
    whole, fraction = divmod(abs(cents), 100)
    return f"{'-' if cents < 0 else ''}{whole}.{fraction:02d}"


def make_workspace(root, profile):
    ws = workspace.init(root / "workspace", profile)
    for package in ("accounting", "statement-ledger"):
        packages.install(ws, ROOT / "packages" / package)
    workspace.set_fence_policy(ws.root, "financial", ["local", "ai"])
    accounts = root / "accounts.csv"
    accounts.write_text("account,currency,name,type,statement_sign\n" + "".join(
        f"Account {n},USD,Register {n},checking,1\n" for n in range(10)
    ), encoding="utf-8")
    package_tables.import_table(ws, "statement-ledger", "accounts", accounts, table="registers", why="Invented registers.")
    declarations, expected, fingerprints = [], {}, {}
    transfer_legs = {}
    for number in range(10):
        account = f"Account {number}"
        rows = []
        statement = [f"Account: {account}"]
        for index in range(1000):
            cycle, slot = divmod(index, 100)
            day = 1 + 3 * cycle
            if slot == 0:
                code = f"X{number // 2}-{cycle}"
                cents = 2000 if number % 2 else -2000
                day += number % 2 * (cycle % 2)
                kind, memo = "transfer", f"TRANSFER {code}"
            elif slot == 1:
                cents, kind, memo = -125, "fee", "TRANSFER FEE"
            elif slot % 2 == 0:
                cents, kind, memo = 500 + number, "income", "CREDIT"
            else:
                cents, kind, memo = -(500 + number), "spending", "PURCHASE"
            if number == 0 and slot >= 2:
                day = 1  # 490 credits and 490 debits of one magnitude in a single account/date bucket.
            date = f"2090-04-{day:02d}"
            tid = f"T{number}-{index}"
            amount = money(cents)
            rows.append([tid, date, account, "USD", amount, kind, memo, tid, "Aster"])
            statement.append(f"{date} {amount} {kind} {memo} {tid}")
            rid = f"ledger_{number}/{tid}"
            expected[rid] = {
                "date": date, "amount": amount, "account": account, "line": index + 2, "kind": kind, "pair": None,
            }
            if kind == "transfer":
                transfer_legs.setdefault(code, []).append(rid)
        external = 490 * (500 + number)
        increases = external + (20000 if number % 2 else 0)
        decreases = external + 1250 + (0 if number % 2 else 20000)
        statement.extend([
            f"Increases: {money(increases)}", f"Decreases: {money(decreases)}", "Count: 1000",
            "Opening: 1000.00", f"Closing: {money(100000 + increases - decreases)}",
        ])
        path = root / f"statement-{number}.txt"
        path.write_text("\n".join(statement) + "\n", encoding="utf-8")
        source = sources.add_paths(ws, [path]).added[0]["id"]
        fingerprints[source] = hashlib.sha256(path.read_bytes()).hexdigest()
        for row in rows:
            expected[f"ledger_{number}/{row[0]}"]["source"] = source
        declarations.append({
            "source": source, "series": account.lower().replace(" ", "-"), "since": "2090-04-01", "until": "2090-04-30",
            "map": {"date": "Day", "amount": "Amount", "kind": "Kind", "description": "Memo", "transaction_id": "Number"},
            "set": {"account": account, "currency": "USD"},
            "layout": {
                "entry": r"(?P<Day>[\d-]+) (?P<Amount>[-.\d]+) (?P<Kind>\w+) (?P<Memo>.+) (?P<Number>T[\d-]+)",
                "ignore": [], "context": {"account": r"Account: (?P<value>.+)"},
                "controls": {
                    "increases": r"Increases: (?P<value>[-.\d]+)", "decreases": r"Decreases: (?P<value>[-.\d]+)",
                    "count": r"Count: (?P<value>[-.\d]+)", "opening": r"Opening: (?P<value>[-.\d]+)",
                    "closing": r"Closing: (?P<value>[-.\d]+)",
                },
            },
        })
        with (root / f"ledger-{number}.csv").open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["id", "date", "account", "currency", "amount", "kind", "description", "transaction_id", "owner"])
            writer.writerows(rows)
        package_tables.import_table(
            ws, "accounting", "transactions", root / f"ledger-{number}.csv", table=f"ledger_{number}", why="invented benchmark rows",
        )
    plan = {
        "schema_version": 1, "package": {"id": "accounting", "version": "1.1.0"},
        "dataset": "transactions", "report": "monthly", "since": "2090-04-01", "until": "2090-04-30",
        "coverage": {f"account-{number}": {"account": f"Account {number}", "currency": "USD"} for number in range(10)},
        "identify_by": ["description"], "sources": declarations,
    }
    inventory = root / "inventory.json"
    inventory.write_text(json.dumps(plan), encoding="utf-8")
    sources.add_paths(ws, [inventory])
    notices = root / "confirmations.txt"
    notices.write_text("".join(f"Confirmed transfer {code} for USD 20.00.\n" for code in transfer_legs), encoding="utf-8")
    sid = sources.add_paths(ws, [notices]).added[0]["id"]
    fingerprints[sid] = hashlib.sha256(notices.read_bytes()).hexdigest()
    for line, (code, (debit, credit)) in enumerate(transfer_legs.items(), 1):
        quote = f"Confirmed transfer {code} for USD 20.00."
        pair = relations.relate(ws, "transfer_pair", debit, credit, quotes=[(quote, f"{sid}#l{line}")],
                                why="Reviewed both invented postings and the numbered confirmation.")
        expected[debit]["pair"] = expected[credit]["pair"] = pair["id"]
        expected[debit]["notice"] = expected[credit]["notice"] = f"{sid}#l{line}"
    return ws, expected, fingerprints, sid


def verify_household(result, expected, hashes, confirmations):
    assert result["status"] == "complete", result["reasons"]
    external_in = 490 * sum(500 + n for n in range(10))
    fees = 100 * 125
    transfers = 50 * 2000
    external_out = external_in + fees
    assert result["figures"] == {
        "gross_inflows": money(external_in + transfers), "gross_outflows": money(external_out + transfers),
        "internal_transfers": money(transfers), "external_inflows": money(external_in), "external_outflows": money(external_out),
    }, result["figures"]
    assert len(result["postings"]) == len(expected) == 10000
    controls = {item["account"]: item for item in result["controls"]}
    assert len(controls) == len(result["controls"]) == 10
    for n in range(10):
        control = controls[f"Account {n}"]
        statement, = control["statements"]
        sid = expected[f"ledger_{n}/T{n}-0"]["source"]
        assert control["source"] == statement["source"] == sid
        increases = 490 * (500 + n) + (20000 if n % 2 else 0)
        decreases = 490 * (500 + n) + 1250 + (0 if n % 2 else 20000)
        printed = [("increases", money(increases)), ("decreases", money(decreases)), ("count", "1000"),
                   ("opening", "1000.00"), ("closing", money(100000 + increases - decreases))]
        for line, (name, value) in enumerate(printed, 1002):
            check = statement["control_checks"][name]
            assert check["printed"] == value and check["places"] == [f"{sid}#l{line}"]
        assert all(control[k] == {f: statement["control_checks"][k][f] for f in ("printed", "places")}
                   for k in ("opening", "closing"))
    seen = set()
    pairs = Counter()
    for row in result["postings"]:
        rid = row["id"]
        assert rid not in seen
        seen.add(rid)
        want = expected[rid]
        assert row["place"] == f"{want['source']}#l{want['line']}"
        assert all(row[k] == want[k] for k in ("amount", "date", "account", "pair"))
        assert row["account_period"] == controls[want["account"]]["account_period"]
        assert row["treatment"] == {"transfer": "internal_transfer", "fee": "spending"}.get(want["kind"], want["kind"])
        if row["pair"] is not None:
            pairs[row["pair"]] += 1
            assert [place for place in row["supporting_places"] if place.startswith(confirmations + "#")] == [want["notice"]]
    assert len(pairs) == 50 and set(pairs.values()) == {2}
    places = {
        f"{sid}#l{i}": digest for sid, digest in hashes.items()
        for i in range(1, 51 if sid == confirmations else 1007)
    }
    assert len(result["evidence"]) == len(places)
    assert {row["place"]: row["sha256"] for row in result["evidence"]} == places
    assert all(row["source"] == row["place"].partition("#")[0] for row in result["evidence"])
    assert result["statement"] == (
        "From 2090-04-01 through 2090-04-30, external outflows for the selected accounts totaled USD "
        f"{money(external_out)} (cash-flow proof {result['proof_sha256']})."
    )


def measured(action):
    start = time.perf_counter()
    result = action()
    return time.perf_counter() - start, result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=PROFILES, default="research-archive")
    profile = parser.parse_args().profile
    with tempfile.TemporaryDirectory() as tmp, TempCache():
        ws, expected, hashes, confirmations = make_workspace(Path(tmp), profile)
        request = {"since": "2090-04-01", "until": "2090-04-30"}
        timings = {}
        timings["register"] = measured(lambda: statement_register.register(ws, {**request, "check": True}))[0]
        timings["ledger"] = measured(lambda: statement_ledger.ledger(ws, request))[0]
        # Only the transfer magnitude occurs with opposite signs in distinct accounts in this fixture.
        debits, credits = [], []
        for rid, row in expected.items():
            if row["kind"] == "transfer":
                legs = debits if row["amount"].startswith("-") else credits
                legs.append((rid, date.fromisoformat(row["date"])))
        for kind, days in ((transfer_matching.SAME_DAY, range(1)), (transfer_matching.WINDOW, range(1, 8))):
            timings[kind], candidates = measured(lambda: transfer_matching.find(ws, kind))
            assert candidates == sorted(("transfer_pair", a, b) for a, first in debits for b, last in credits
                                        if abs((last - first).days) in days)
        timings["daily_balances"] = measured(lambda: daily_balances.balances(ws, request))[0]
        timings["activity_report"] = measured(lambda: activity_report.report(ws, request))[0]
        accounts = [{"account": f"Account {n}", "currency": "USD"} for n in range(10)]
        timings["household_cashflow"], result = measured(lambda: household_cashflow.report(
            ws, {**request, "accounts": accounts, "for_export": True},
        ))
        verify_household(result, expected, hashes, confirmations)
        print(f"{profile}: 10,000 numbered postings, 50 reviewed transfers, 100 fees; {result['figures']}")
        print(json.dumps(timings, indent=2))
        slow = {name: seconds for name, seconds in timings.items() if seconds > 60}
        if slow:
            raise SystemExit("steps over 60 seconds: " + ", ".join(sorted(slow)))


if __name__ == "__main__":
    main()
