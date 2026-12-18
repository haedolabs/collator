"""Read a package's declared datasets and reports. All selections operate on rows visible to the caller."""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from contextlib import nullcontext
from datetime import date
from decimal import Decimal

from . import CollatorError, packages, totals
from .workspace import open_workspace


def validate_datasets(datasets):
    """Cross-references and types, in addition to the published structural schema."""
    for name, dataset in datasets.items():
        fields = dataset["fields"]
        date_field = dataset.get("date")
        if date_field and fields.get(date_field, {}).get("type") != "date":
            raise CollatorError(f"{name}: date must name a declared date field.")
        references = set(dataset.get("unique_by", ()))
        for key, field in fields.items():
            if "format" in field and field.get("type") != "date":
                raise CollatorError(f"{name}.{key}: only dates take a date format.")
        for report, spec in dataset.get("reports", {}).items():
            for key in ("group_by", "latest_by", "exclude"):
                references.update(spec.get(key, ()))
            if "unit" in spec:
                references.add(spec["unit"])
            if (spec.get("month") or spec.get("latest_by")) and not date_field:
                raise CollatorError(f"{name}.{report}: monthly and latest reports need a dataset date.")
            measure = spec.get("sum", {})
            if dataset.get("require_originals") and (not date_field or not measure):
                raise CollatorError(f"{name}.{report}: a report requiring originals needs a date and a measured value.")
            if ("plus" in measure) != ("minus" in measure) or len(set(measure.values())) != len(measure):
                raise CollatorError(f"{name}.{report}: use distinct sum fields and declare plus and minus together.")
            for column in measure.values():
                if fields.get(column, {}).get("type") != "decimal":
                    raise CollatorError(f"{name}.{report}: sum must name declared decimal fields.")
        unknown = references - fields.keys()
        if unknown:
            raise CollatorError(f"{name}: unknown field(s) {', '.join(sorted(unknown))}.")


def _day(raw, style="iso", century=None):
    if not raw:
        return None
    text = str(raw).strip()
    try:
        if re.fullmatch(r"\d{4}-\d\d-\d\d", text):
            return date.fromisoformat(text).isoformat()
        parts = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4}|\d{2})", text)
        if parts and style in ("mdy", "dmy") and (len(parts[3]) == 4 or century is not None):
            first, second, printed_year = map(int, parts.groups())
            year = printed_year if len(parts[3]) == 4 else century + printed_year
            month, day = (first, second) if style == "mdy" else (second, first)
            return date(year, month, day).isoformat()
    except ValueError:
        pass
    return None


def _bounds(date_key, since, until):
    if since is None and until is None:
        return None, None
    if not date_key:
        raise CollatorError("Date filters need a dataset with a declared date field.")
    bounds = []
    for raw in (since, until):
        day = _day(raw) if isinstance(raw, str) else None
        if raw is not None and day is None:
            raise CollatorError("Give date bounds as ISO dates (YYYY-MM-DD).")
        bounds.append(day)
    start, end = bounds
    if start and end and start > end:
        raise CollatorError("The start date must not follow the end date.")
    return start, end


def _amount(raw):
    """One grammar for every amount: a cell that is not plainly a number is None, never a guess."""
    return totals.amount(raw)


def _sum(values):
    """Allow enough precision for the largest integer, smallest fraction, and carries from all the rows."""
    return totals.exact_sum(values)


def _measure(fields, spec):
    def column(key):
        name = spec.get(key)
        raw = fields.get(name)
        if raw is None or isinstance(raw, str) and not raw.strip():
            return None, False
        if isinstance(raw, Decimal) and raw.is_finite():
            raw = format(raw, "f")
        value = None if isinstance(raw, (float, bool)) else _amount(raw)
        if value is None:
            raise ValueError(f"Invalid decimal in {name}.")
        neg_raw = isinstance(raw, str) and any(c in raw for c in "(-−–")
        return value, neg_raw

    (single, _), (plus, plus_neg), (minus, minus_neg) = (column(key) for key in ("field", "plus", "minus"))
    if plus is None and minus is None:
        if single is None:
            raise ValueError("Missing amount.")
        return single
    if (plus is not None and (plus < 0 or plus_neg)) or (minus is not None and (minus < 0 or minus_neg)) or (plus and minus):
        raise ValueError("The two directional amounts must be nonnegative with at most one nonzero side.")
    signed = minus.copy_negate() if minus else (plus if plus is not None else Decimal(0))
    if single is not None and signed != single:
        raise ValueError("The signed amount disagrees with the two directional columns.")
    return signed


def transaction_amount(fields):
    """The exact signed amount of an Accounting transaction."""
    return _measure(fields, {"field": "amount", "plus": "credit", "minus": "debit"})


def _values(fields, keys):
    return tuple(str(fields.get(k) or "").strip() for k in keys)


def _unique_value(raw, spec):
    text = str(raw or "").strip()
    if not text:
        return None
    kind = spec.get("type", "text")
    if kind == "date":
        day = _day(text, spec.get("format", "iso"))
        return day if day is not None else text
    if kind == "decimal":
        value = _amount(text)
        if value is not None:
            return Decimal(0) if value.is_zero() else value
        return text
    return text


def _unique_key(fields, keys, definitions):
    return tuple(_unique_value(fields.get(k), definitions.get(k, {})) for k in keys)


def _filters(where, fields):
    filters = []
    for expr in where:
        match = re.fullmatch(r"([^=~]+)([=~])(.*)", expr)
        if not match or match[1].strip() not in fields:
            raise CollatorError(f"{expr!r}: filter a declared field with FIELD=VALUE or FIELD~TEXT.")
        filters.append((match[1].strip(), match[2], match[3].strip().casefold()))
    return filters


def _wanted(fields, filters):
    for name, op, value in filters:
        text = str(fields.get(name) or "").strip().casefold()
        if (op == "=" and text != value) or (op == "~" and value not in text):
            return False
    return True


def _problems(fields, definitions):
    problems = []
    for key, spec in definitions.items():
        value = str(fields.get(key) or "").strip()
        if not value:
            if spec.get("required"):
                problems.append(f"Missing {key}.")
        elif spec.get("type") == "decimal" and _amount(value) is None:
            problems.append(f"Invalid decimal in {key}.")
        elif spec.get("type") == "date" and not _day(value, spec.get("format", "iso")):
            problems.append(f"Invalid date in {key}.")
    return problems


MISFIT = "More cells than the table has columns: this row's values cannot be told apart."


def _row_problems(row, definitions):
    """What keeps a row out of every sum: an invalid or missing field, or a row that does not fit its table."""
    problems = _problems(row["fields"], definitions)
    if row.get("misfit"):
        problems.append(MISFIT)
    return problems


def _ref(row):
    ref = {"id": row["id"], "origin": row.get("origin")}
    if row.get("date"):
        ref["date"] = row["date"]
    if row.get("references"):
        ref["references"] = row["references"]
    if row.get("original"):
        ref["original"] = row["original"]
    if row.get("assignments"):
        ref["assignments"] = row["assignments"]
    return ref


def _support(groups, missing):
    """What a provisional breakdown rests on, by unit: never a reconciled figure."""
    units = {}

    def unit_of(name):
        return units.setdefault(name or "", {"unit": name, "rows": 0, "net": [], "supported_rows": 0, "supported_net": [],
                                             "unsupported_rows": 0, "unsupported_net": [],
                                             "originals_without_a_row": 0, "originals_without_a_row_net": []})

    for group in groups:
        u = unit_of(group["unit"])
        u["rows"] += group["count"]
        u["net"].append(Decimal(group["net"]))
        for key in ("supported", "unsupported"):
            u[key + "_rows"] += group[key]["count"]
            u[key + "_net"].append(Decimal(group[key]["net"]))
    for entry in missing:
        u = unit_of(entry.get("unit"))
        u["originals_without_a_row"] += 1
        u["originals_without_a_row_net"].append(Decimal(entry["value"]))
    for u in units.values():
        for key in ("net", "supported_net", "unsupported_net", "originals_without_a_row_net"):
            u[key] = format(_sum(u[key]), "f")
    return [units[name] for name in sorted(units)]


def _latest(rows, keys, issues, *, report_missing=None, report_tie=None, blocked_keys=(), block_all=False):
    buckets = defaultdict(list)
    ambiguous_keys = set(blocked_keys)
    unknown_row = bool(block_all)
    for row in rows:
        key = _values(row["fields"], keys)
        if not all(key) or not row["date"]:
            if report_missing is None or report_missing(row, key):
                issues.append({**_ref(row), "reasons": ["Missing a date or an identifying field for latest_by."]})
            if all(key):
                ambiguous_keys.add(key)
            else:
                unknown_row = True
        else:
            buckets[key].append(row)
    if unknown_row:
        return []
    current = []
    for key, members in buckets.items():
        if key in ambiguous_keys:
            continue
        day = max(r["date"] for r in members)
        newest = [r for r in members if r["date"] == day]
        if len(newest) == 1:
            current.extend(newest)
        elif report_tie is None or report_tie(members):
            issues.extend({**_ref(r), "reasons": ["Multiple entries for the same identity on the latest date."]} for r in newest)
    return current


def _groups(rows, spec, issues, support=False, *, resolve_latest=True, group_indices=None):
    """Group and add. With `support`, each total also says how much of it rests on rows that agree with an
    original entry and how much on the working table alone."""
    by = spec.get("group_by", [])
    unit_field = spec.get("unit")
    latest = spec.get("latest_by") if resolve_latest else None
    if latest:
        keys = [*latest, unit_field] if unit_field and unit_field not in latest else latest
        rows = _latest(rows, keys, issues)
    groups = {}
    for row in rows:
        fields = row["fields"]
        month = (row["date"] or "")[:7] if spec.get("month") else None
        unit = str(fields.get(unit_field) or "").strip() if unit_field else None
        reasons = list(row["problems"])
        if unit_field and not unit:
            reasons.append("Missing report unit.")
        if spec.get("month") and not month:
            reasons.append("Missing report month.")
        value = None
        if "sum" in spec and not reasons:
            try:
                value = _measure(fields, spec["sum"])
            except ValueError as e:
                reasons.append(str(e))
        if reasons:
            issues.append({**_ref(row), "reasons": reasons})
            continue
        key = _values(fields, by)
        group = groups.setdefault((unit or "", month or "", key), {"unit": unit, "month": month, "by": dict(zip(by, key)),
                                                                   "rows": [], "amounts": []})
        ref = _ref(row)
        if value is not None:
            group["amounts"].append((value, bool(row.get("original"))))
            ref["value"] = format(value, "f")
        group["rows"].append(ref)
        if group_indices is not None and "_row_index" in row:
            group_indices.setdefault((month, unit, key), set()).add(row["_row_index"])
    for group in groups.values():
        amounts = group.pop("amounts")
        values = [v for v, _ in amounts]
        rows = group.pop("rows")
        group["count"] = len(rows)
        if "sum" in spec:
            group.update(increases=format(_sum([v for v in values if v > 0]), "f"),
                         decreases=format(_sum([v.copy_abs() for v in values if v < 0]), "f"),
                         net=format(_sum(values), "f"))
            if support:
                held = [v for v, supported in amounts if supported]
                rest = [v for v, supported in amounts if not supported]
                group["supported"] = {"count": len(held), "net": format(_sum(held), "f")}
                group["unsupported"] = {"count": len(rest), "net": format(_sum(rest), "f")}
        group["rows"] = rows
    return [groups[k] for k in sorted(groups)]


def query(ws, package, dataset, report=None, *, where=(), since=None, until=None, for_export=False, boundary=None,
          originals=None, ledger_only=False, provisional=False, transaction_dates=False):
    """A dataset's rows, or one of its reports.

    A report on a dataset that requires originals has four outcomes, told apart by `reconciliation.status`:
    `matched` (every amount agrees with one original entry, and every original entry is used once),
    `blocked` (no totals), `provisional` (asked for with `provisional`: the working table's totals, each
    with its supported and unsupported parts, after a comparison that ran and did not pass), and
    `ledger-only` (asked for: the working table's totals, with nothing checked).
    """
    with ws.reading() if report is not None and not ledger_only else nullcontext():
        return _query(ws, package, dataset, report, where, since, until, for_export, boundary, originals, ledger_only, provisional,
                      transaction_dates)


def _query(ws, package, dataset, report, where, since, until, for_export, boundary, originals, ledger_only, provisional,
           transaction_dates):
    from . import package_tables

    ws = open_workspace(ws.root)
    manifest = packages.get(ws, package)
    if not isinstance(dataset, str) or (report is not None and not isinstance(report, str)):
        raise CollatorError("Dataset and report names must be strings.")
    definition = packages.capabilities(manifest).get("datasets", {}).get(dataset)
    if definition is None:
        raise CollatorError(f"No dataset {dataset!r} in package {package!r}.")
    reports = definition.get("reports", {})
    if report is not None and report not in reports:
        raise CollatorError(f"No report {report!r} in {dataset!r}. Available: {', '.join(reports) or 'none'}.")
    spec = reports.get(report, {})
    if type(ledger_only) is not bool or ((originals is not None or ledger_only)
                                         and (report is None or (originals is not None and ledger_only))):
        raise CollatorError("For a report choose either an originals inventory or a ledger-only calculation.")
    if type(provisional) is not bool or (provisional and (report is None or ledger_only)):
        raise CollatorError("A provisional breakdown is for a report checked against originals, not a ledger-only one.")
    date_key = definition.get("date")
    since, until = _bounds(date_key, since, until)
    filters = _filters(where, definition["fields"])
    exclude = {k: {v.strip().casefold() for v in vs} for k, vs in spec.get("exclude", {}).items()}
    if report and not ledger_only and originals is None and since and until:
        from .reconciliation import saved_inventory

        originals = saved_inventory(ws, packages.reference(manifest), dataset, report, since, until)
    checking = report is not None and (originals is not None or (definition.get("require_originals") and not ledger_only))
    data = package_tables.read_rows(ws, package, dataset, for_export=for_export, boundary=boundary, for_evidence=checking,
                                    transaction_dates=transaction_dates, since=since, until=until)
    if data["package"] != packages.reference(manifest):
        raise CollatorError("The installed package changed while reading its tables. Run the query again.")
    reconciliation = {"status": "ledger-only"}
    if checking:
        from . import reconciliation as checks

        reconciliation = checks.compare(ws, data, definition, dataset, report, originals, since, until,
                                        boundary=boundary, for_export=for_export,
                                        filtered={name for name, _, _ in filters}, provisional=provisional)
        if "inventory" in reconciliation:
            # Only the person designates an inventory (package use-originals). One named for a single run says so.
            reconciliation["inventory_designated"] = reconciliation["inventory"] == checks.saved_inventory(
                ws, packages.reference(manifest), dataset, report, reconciliation["since"], reconciliation["until"])
        if reconciliation["status"] not in ("matched", "provisional"):
            return {"schema_version": 1, "package": data["package"], "dataset": dataset, "report": report,
                    "groups": [], "issues": [], "reconciliation": reconciliation,
                    "coverage": {"visible": len(data["rows"]), "withheld": data["withheld"], "selected": 0,
                                 "excluded_by_report": 0, "included": 0, "issues": len(reconciliation["problems"])}}
        since, until = reconciliation["since"], reconciliation["until"]
    unique = definition.get("unique_by", [])
    keys = Counter(_unique_key(r["fields"], unique, definition["fields"])
                   for r in data["rows"] if not r.get("misfit")) if unique else {}
    rows, issues, excluded = [], [], 0
    whole_publication = bool(filters and "published_cells" in data)
    publication_rows = []
    latest = spec.get("latest_by") if report is not None else None
    latest_indices = set()

    def row_problems_with_unique(row):
        fields = row["fields"]
        problems = _row_problems(row, definition["fields"])
        if unique:
            key = _unique_key(fields, unique, definition["fields"])
            # A row that agrees with its own original entry is no repeat: the components of one posting share its identity.
            if all(v is not None for v in key) and keys[key] > 1 and reconciliation["status"] != "matched" and "original" not in row:
                problems.append("Repeated declared key: " + ", ".join(unique) + ".")
        return problems

    if latest:
        unit_field = spec.get("unit")
        latest_keys = [*latest, unit_field] if unit_field and unit_field not in latest else list(latest)
        in_range, unplaceable = [], []
        wanted_keys = set()
        has_misfit = False
        for idx, row in enumerate(data["rows"]):
            fields = row["fields"]
            if row.get("misfit"):
                # Its cells cannot be told apart, so no filter or date can be put to it: it is named whatever they are.
                has_misfit = True
                issues.append({**_ref(row), "reasons": [MISFIT]})
                continue
            day = _day(fields.get(date_key), definition["fields"][date_key].get("format", "iso")) if date_key else None
            key = _values(fields, latest_keys)
            wanted = _wanted(fields, filters)
            if (since or until) and day is None:
                unplaceable.append((row, key, wanted))
                continue
            if (since and day < since) or (until and day > until):
                continue
            if wanted and all(key):
                wanted_keys.add(key)
            in_range.append({**row, "date": day, "_row_index": idx})
        unplaced_keys = set()
        has_unknown_unplaced = False
        for row, key, wanted in unplaceable:
            if all(key):
                unplaced_keys.add(key)
            else:
                has_unknown_unplaced = True
            if not filters or whole_publication or wanted or not all(key) or key in wanted_keys:
                issues.append({**_ref(row), "reasons": ["Cannot place this row in the date range."]})
        latest_rows = _latest(
            in_range, latest_keys, issues,
            report_missing=lambda r, k: (not filters or whole_publication or _wanted(r["fields"], filters)
                                         or not all(k) or k in wanted_keys),
            report_tie=lambda members: (not filters or whole_publication
                                        or any(_wanted(r["fields"], filters) for r in members)),
            blocked_keys=unplaced_keys,
            block_all=bool(data["withheld"] > 0 or has_misfit or has_unknown_unplaced),
        )
        latest_indices = {r["_row_index"] for r in latest_rows}
        for row in latest_rows:
            fields = row["fields"]
            wanted = _wanted(fields, filters)
            if any(str(fields.get(k) or "").strip().casefold() in vs for k, vs in exclude.items()):
                excluded += int(wanted)
                continue
            if not wanted and not whole_publication:
                continue
            member = {**row, "problems": row_problems_with_unique(row)}
            if whole_publication:
                publication_rows.append(member)
            if wanted:
                rows.append(member)
    else:
        for idx, row in enumerate(data["rows"]):
            fields = row["fields"]
            if row.get("misfit"):
                # Its cells cannot be told apart, so no filter or date can be put to it: it is named whatever they are.
                issues.append({**_ref(row), "reasons": [MISFIT]})
                continue
            wanted = _wanted(fields, filters)
            if not wanted and not whole_publication:
                continue
            day = _day(fields.get(date_key), definition["fields"][date_key].get("format", "iso")) if date_key else None
            if (since or until) and day is None:
                issues.append({**_ref(row), "reasons": ["Cannot place this row in the date range."]})
                continue
            if (since and day < since) or (until and day > until):
                continue
            if any(str(fields.get(k) or "").strip().casefold() in vs for k, vs in exclude.items()):
                excluded += int(wanted)
                continue
            member = {**row, "date": day, "problems": row_problems_with_unique(row)}
            if report is not None:
                member["_row_index"] = idx
            if whole_publication:
                publication_rows.append(member)
            if wanted:
                rows.append(member)
    rows.sort(key=lambda r: (r["date"] is None, r["date"] or "", r["id"]))
    coverage = {"visible": len(data["rows"]), "withheld": data["withheld"], "selected": len(rows), "excluded_by_report": excluded}
    out = {"schema_version": 1, "package": packages.reference(manifest), "dataset": dataset, "coverage": coverage, "issues": issues}
    grouped_indices = {}
    if report is None:
        issues.extend({**_ref(r), "reasons": r["problems"]} for r in rows if r["problems"])
        out["rows"] = rows
    else:
        grouped = _groups(rows, spec, issues, support=reconciliation["status"] == "provisional",
                          resolve_latest=False, group_indices=grouped_indices)
        out.update(report=report, groups=grouped, reconciliation=reconciliation)
        if reconciliation["status"] == "provisional":
            reconciliation["support"] = _support(grouped, reconciliation["missing"])
        if not issues and "published_cells" in data:
            from .reconciliation import check_publication

            full_indices = {}
            full = (_groups(publication_rows, spec, issues, resolve_latest=False, group_indices=full_indices)
                    if whole_publication else grouped)
            published = check_publication(full, *data["published_cells"], spec.get("group_by", ()))
            reconciliation["publication"] = published
            if published["status"] != "reproduced":
                if provisional:
                    if reconciliation["status"] == "matched":
                        grouped_indices = {}
                        grouped = _groups(rows, spec, issues, support=True, resolve_latest=False,
                                          group_indices=grouped_indices)
                        out["groups"] = grouped
                    reconciliation.update(status="provisional", problems=["Computed groups and published cells disagree."])
                    reconciliation["support"] = _support(out["groups"], reconciliation["missing"])
                else:
                    reconciliation.update(status="blocked", problems=["Computed groups and published cells disagree."])
                    out["groups"] = []
            elif whole_publication:
                # A filter may retain a complete published group or show only some of its members.
                # Equal sums alone do not make the subset the published group.
                complete = {(g["month"], g["unit"], tuple(g["by"].values())): g for g in full}
                for g in grouped:
                    gkey = (g["month"], g["unit"], tuple(g["by"].values()))
                    whole = complete.get(gkey)
                    if whole and whole["count"] == g["count"] and full_indices.get(gkey) == grouped_indices.get(gkey):
                        g["published_at"] = whole["published_at"]
        if issues and reconciliation["status"] == "matched":
            reconciliation.update(status="blocked", problems=["The report has unresolved row or grouping issues."])
            out["groups"] = []
        coverage["included"] = sum(g["count"] for g in out["groups"])
    coverage["issues"] = len(issues)
    if reconciliation["status"] == "matched":
        included = {idx for idxs in grouped_indices.values() for idx in idxs}
        dispositions = []
        for idx, r in enumerate(data["rows"]):
            if "original" not in r or idx in included:
                continue
            if latest and idx not in latest_indices:
                reason = "earlier entry for latest_by"
            elif not _wanted(r["fields"], filters):
                reason = "query filter"
            elif any(str(r["fields"].get(k) or "").strip().casefold() in vs for k, vs in exclude.items()):
                reason = "report exclusion"
            else:
                reason = "earlier entry for latest_by"
            dispositions.append({**_ref(r), "value": format(_measure(r["fields"], spec["sum"]), "f"), "reason": reason})
        reconciliation["not_in_groups"] = dispositions
    return out
