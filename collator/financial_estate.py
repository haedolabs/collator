"""Two financial checkpoints and their inclusive cash-flow intervals, at one record revision."""
from __future__ import annotations

import re
from collections import defaultdict

from . import CollatorError, estate_statement_coverage, financial_chronology, financial_series, locators, marriage_narrative, owned
from . import package_reports, package_tables, packages, property_tracing, receipts, records, sources, store, tables, totals
from .rules import assistant_mode
from .workspace import open_workspace


SCHEMA = "factualfilings.estate-comparison/0.1"
CALCULATOR = {"id": "financial-estate", "version": "0.1.0"}
# Calculator releases whose saved comparisons can still be replayed: the series and narrative versions they name, and
# the narrative sections added since. The frozen digest covers every amount, date, origin, and checkpoint, so a
# release is used only where the current rules reach the same answer.
EARLIER_CALCULATORS = (
    ("0.2.0", "0.2.0", ("history",)),
    ("0.2.0", "0.1.0", ("divisions", "history")),
)
DATES = ("start", "end", "before_since", "after_since")
REQUEST_KEYS = {*DATES, "currency", "scenario", "position", "selected", "for_export"}


class EstateError(CollatorError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _request(request):
    if not isinstance(request, dict) or request.keys() - REQUEST_KEYS:
        raise EstateError("invalid_request", "Give one estate comparison request with the supported fields.")
    days = {key: financial_series._iso(request.get(key), key) for key in DATES}
    if days["start"] > days["end"] or days["before_since"] > days["start"] or days["after_since"] > days["end"]:
        raise EstateError("invalid_date_range", "Each inclusive interval must begin on or before its end.")
    if not isinstance(request.get("currency"), str) or not request["currency"].strip():
        raise EstateError("currency_required", "Choose one currency for both checkpoints.")
    snapshot = {key: value for key, value in request.items() if key not in DATES}
    if snapshot.get("selected") is None:
        snapshot["selected"] = {}
    normalized = financial_chronology._request({**snapshot, "as_of": days["end"]})
    return {**days, **{key: value for key, value in normalized.items() if key not in ("as_of", "boundary")}}


def _snapshot(ws, request, as_of, selected, position):
    try:
        return financial_chronology.project(ws, {
            "as_of": as_of, "currency": request["currency"], "scenario": request["scenario"],
            "position": position, "selected": selected, "for_export": request["for_export"],
        })
    except financial_chronology.ProjectionError as error:
        if "selection" in error.code or error.code == "currency_mismatch":
            raise EstateError(error.code, "A selection is unavailable, ambiguous, or outside the requested scope.") from None
        raise


def _range(ws, start, snapshot, adapter, *, transaction_dates):
    request = snapshot["request"]
    # Values are frozen by chronology. Only an agreement or order applies to the optional marriage section.
    position = next((row["position"] for row in snapshot["positions"] if row["selected"]
                     and adapter and row["kind"].casefold() in marriage_narrative.INSTRUMENTS), None)
    result = financial_series._series(ws, {
        "start": start, "end": request["as_of"], "interval": "range", "currency": request["currency"],
        "scenario": request["scenario"], "position": position, "for_export": request["for_export"],
        "selected": {**request["selected"], "values": []},
    }, transaction_dates=transaction_dates)
    if result["provenance"]["record_head"] != snapshot["provenance"]["record_head"]:
        raise EstateError("input_mismatch", "A financial interval belongs to a different record revision.")
    return result


def _selected_dates(snapshot):
    dates = {key: {} for key in (*financial_chronology.SELECTION_KEYS, "position")}

    def record(group, identifier, day):
        if not day or day > snapshot["request"]["as_of"] or identifier in dates[group]:
            raise EstateError("invalid_selection", "A selected ID does not identify one dated row through the checkpoint.")
        dates[group][identifier] = day

    for item in snapshot["items"]:
        value = item["value"]
        if value["basis"] == "request":
            record("values", value["observation"], value["date"])
        for row in item["classification_observations"]:
            if row["selected"]:
                record("classifications", row["decision"], row["date"])
    for row in snapshot["events"]:
        if row["event"] == "milestone" and row["selected"]:
            record("milestones", row["milestone"], row["date"])
    for row in snapshot["positions"]:
        if row["selected"]:
            record("position", row["position"], row["date"])
    for key, identifiers in snapshot["request"]["selected"].items():
        if set(identifiers) != dates[key].keys():
            raise EstateError("selection_mismatch", "The checkpoint did not return the selected evidence.")
    position = snapshot["request"]["position"]
    if ({position} if position else set()) != dates["position"].keys():
        raise EstateError("selection_mismatch", "The checkpoint did not return the selected position.")
    return dates


class _Inputs:
    """Bind a projected row to its current permitted source, field mapping, and native references."""

    def __init__(self, ws, snapshots, for_export, *, transaction_dates, extra=None):
        self.ws = ws
        self.for_export = for_export
        self.sources = {}
        self.entries = {}
        self.fields = {}
        self.transaction_dates = {}
        self.bindings = {}
        self.originals = {}
        self.original_rows = {}
        self.reference_fields = {}
        wanted = defaultdict(dict)
        for snapshot in snapshots:
            for origin in snapshot["provenance"]["inputs"]:
                group = wanted[origin["package"], origin["dataset"]]
                if group.setdefault(origin["id"], origin) != origin:
                    raise EstateError("input_mismatch", "The checkpoints identify different versions of the same row.")
            # A row with an unreadable date can contribute a finding without entering the dated inputs.
            for issue in snapshot["issues"]:
                origin = issue.get("origin") or {}
                if all(origin.get(key) for key in ("package", "dataset", "id")):
                    wanted[origin["package"], origin["dataset"]].setdefault(origin["id"], origin)
        if extra:
            package = extra["package"]["id"]
            dataset = extra["dataset"]
            source_hashes = {}
            for row in extra["rows"]:
                sid = row.get("source")
                if sid and sid not in source_hashes:
                    source_hashes[sid] = sources.load_meta(ws, sid)["sha256"]
                rid = row["id"]
                revisions = [entry["seq"] for entry in records.history(ws, rid) if isinstance(entry.get("seq"), int)]
                origin = {
                    "package": package, "dataset": dataset, "id": rid,
                    "table": row.get("table"), "source": sid, "origin": row.get("origin"),
                    "source_sha256": source_hashes.get(sid) if sid else None,
                    "revision": revisions[-1] if revisions else None, "revisions": revisions,
                }
                group = wanted[package, dataset]
                if group.setdefault(rid, origin) != origin:
                    raise EstateError("input_mismatch", "The checkpoints identify different versions of the same row.")
            for issue in extra.get("issues", ()):
                rid = issue.get("id")
                if rid:
                    wanted[package, dataset].setdefault(rid, {
                        "package": package, "dataset": dataset, "id": rid, "origin": issue.get("origin"),
                    })
        with owned._connection(ws) as con:
            for (package, dataset), group in sorted(wanted.items()):
                self.read_dataset(con, package, dataset, group, transaction_dates=transaction_dates)

    def check_handling(self, labels):
        profile = self.ws.profile
        if (set(labels) - profile.fences.keys() or profile.keeps_out(labels, "evidence")
                or self.for_export and (profile.keeps_out(labels, "export")
                                        or profile.kept_from(labels, ("court", "opposing-counsel")))):
            raise EstateError("ineligible_input", "Current handling does not permit a contributing source or row.")

    def read_dataset(self, con, package, dataset, group, *, transaction_dates):
        data = package_tables.read_rows(self.ws, package, dataset, for_evidence=True, for_export=self.for_export,
                                        transaction_dates=transaction_dates and dataset == "transactions")
        permitted = {row["id"]: row for row in data["rows"] if row["id"] in group}
        if group.keys() != permitted.keys():
            raise EstateError("ineligible_input", "A contributing row or its source is kept out of evidence.")
        bindings = package_tables._bindings(self.ws, package, dataset)
        manifest = packages.get(self.ws, package)
        metas = {}
        for table in sorted({row["table"] for row in permitted.values()}):
            binding = bindings[table]
            table_labels = set(packages.intake_fences(self.ws, manifest, binding["fences"]))
            self.bindings[package, dataset, table] = binding
            schema = store.table_schema(con, self.ws, table)
            self.reference_fields[table] = {spec["source"]: spec for spec in schema.get("rests_on", ())}
            for record in store.table_rows(self.ws, table, con):
                identifier = record["id"]
                if identifier not in permitted:
                    continue
                row, origin = permitted[identifier], group[identifier]
                sid = row["source"]
                digest = self.source_sha(sid)
                if (origin.get("source", sid) != sid or origin.get("source_sha256", digest) != digest
                        or origin.get("origin") != row.get("origin")):
                    raise EstateError("input_mismatch", "A contributing row no longer matches its recorded origin.")
                labels = sorted(set(records.fences_of(self.ws, record, metas)) | table_labels)
                self.check_handling(labels)
                references = [self.reference(ref) for ref in row.get("references", [])]
                for evidence in record.get("evidence", ()):
                    at, check = evidence["at"], evidence["check"]
                    source = locators.parse(at).source_id
                    fingerprint = self.source_sha(source)
                    if check["result"] == "found" or check.get("confirmed"):
                        references.append({"field": evidence.get("field"), "at": at, "source": source, "sources": [source],
                                           "source_sha256": fingerprint, "status": check["result"], "quote": evidence["quote"]})
                described = records._described_source(self.ws, record, metas)
                if described:
                    self.source_sha(described)
                key = (package, dataset, identifier)
                self.entries[key] = {
                    **origin, "table": table, "source": sid, "source_sha256": digest,
                    "handling": labels, "references": references, "row_sha256": receipts.seal_digest(row),
                }
                self.fields[key] = row["fields"]
                if "transaction_date_detail" in row:
                    self.transaction_dates[identifier] = row["transaction_date_detail"]

    def source_sha(self, sid, ancestors=()):
        if sid in ancestors:
            raise EstateError("ineligible_source", "A contributing original has a circular source history.")
        if sid not in self.sources:
            meta = sources.load_meta(self.ws, sid)
            if meta.get("superseded_by"):
                raise EstateError("ineligible_source", "A contributing original has been superseded.")
            labels = set(meta["fences"])
            self.check_handling(labels)
            parent = (meta.get("derived_from") or "").partition("#")[0]
            if parent:
                self.source_sha(parent, (*ancestors, sid))
                labels.update(self.sources[parent]["handling"])
            self.originals[sid] = sources.verified_original(self.ws, meta)
            self.sources[sid] = {"id": sid, "sha256": meta["sha256"], "handling": sorted(labels), "derived_from": parent or None}
        return self.sources[sid]["sha256"]

    def reference(self, ref):
        ids = ref.get("sources", [])
        digests = {sid: self.source_sha(sid) for sid in ids}
        result = dict(ref)
        if len(ids) == 1 and ref.get("at") and ref["at"].partition("#")[0] == ids[0]:
            result.update(source=ids[0], source_sha256=digests[ids[0]])
        return result

    def row(self, origin):
        return self.entries[origin["package"], origin["dataset"], origin["id"]]

    def provenance(self):
        labels = {label for row in (*self.entries.values(), *self.sources.values()) for label in row["handling"]}
        return {
            "inputs": [self.entries[key] for key in sorted(self.entries)],
            "sources": [self.sources[sid] for sid in sorted(self.sources)],
            "handling": {label: {key: sorted(self.ws.profile.fences[label].get(key, []))
                                 for key in ("keeps_out", "allowed_to", "kept_from")} for label in sorted(labels)},
        }

    def date_evidence(self, origin, field):
        """Identify the bound column only if the original cell actually contains the projected value."""
        entry = self.row(origin)
        table, sid = entry["table"], entry["source"]
        binding = self.bindings[entry["package"], entry["dataset"], table]
        column = binding["mapping"].get(field)
        row = self.fields[entry["package"], entry["dataset"], entry["id"]]
        place = locators.parse(entry["origin"]) if entry.get("origin") else None
        cell = None
        if column and place and place.kind == "row" and place.source_id == sid:
            if sid not in self.original_rows:
                self.original_rows[sid] = {n: values for n, values, misfit in tables.placed_rows(self.originals[sid]) if not misfit}
            original = self.original_rows[sid].get(int(place.unit), {})
            if column in original and original[column] == row[field]:
                cell = str(locators.Locator(sid, "row", place.unit, col=column))
        source = {key: value for key, value in entry.items() if key != "references"}
        source.update(field=field, column=column, at=cell or entry.get("origin"), scope="field" if cell else "row")
        field_refs, record_refs = [], []
        # A generic source is row-level. A named source or quote belongs only to its matching date.
        generic = {"source", "file", "original", "evidence", "quote", "locator", "anchor", "excerpt", "citation", "path"}
        names = {field, column} - {None}
        def words(text):
            return " ".join(word for word in (text or "").lower().replace("_", " ").replace("-", " ").split() if word not in generic)
        names = {words(name) for name in names}
        for ref in entry["references"]:
            if not ref.get("at") or not ref.get("source"):
                continue
            specs = self.reference_fields[table]
            if "column" in ref:
                specs = [specs.get(ref["column"], {"source": ref["column"]})]
            else:
                specs = [specs[r["column"]] for r in entry["references"]
                         if r.get("at") == ref["at"] and r.get("column") in specs]
            roles = {words(spec.get(key)) for spec in specs for key in ("source", "locator", "quote")}
            if ref.get("field"):
                roles.add(words(ref["field"]))
            roles.discard("")
            if roles & names:
                field_refs.append({**ref, "scope": "field"})
            elif not roles:
                record_refs.append({**ref, "scope": "row"})
        return source, field_refs or record_refs


def _checkpoint(ws, snapshot, series, postings, inputs):
    point, = series["points"]
    since, end = point["interval"]["start"], point["interval"]["end"]
    coverage = snapshot["coverage"]["datasets"]
    data = {"items": {"coverage": coverage["financial-chronology.items"]},
            "balances": {"coverage": coverage["accounting.balances"]}}
    calculator = financial_series._Series(ws, series["request"], snapshot["package"], snapshot["accounting"], data)
    details, stocks = [], []
    for item in snapshot["items"]:
        value = item["value"]
        selected = next((row for row in item["value_observations"] if row["selected"]), None)
        value_origin = inputs.row(selected["origin"]) if selected else None
        item_origin = inputs.row(item["origin"])
        competing = []
        if not selected and value["state"] == "unresolved":
            candidates = [row for row in item["value_observations"] if row["in_request_currency"]]
            latest = max((row["date"] for row in candidates), default=None)
            competing = [inputs.row(row["origin"]) for row in candidates if row["date"] == latest]
        details.append({
            **{key: item[key] for key in ("item", "kind", "title", "note", "party", "party_basis", "stable_owner",
                                          "observed_owner", "classification", "classification_state", "lifetime")},
            "value": {**value, "origin": value_origin, "competing_origins": competing}, "origin": item_origin,
        })
        if value["state"] not in property_tracing.INACTIVE:
            lifetime = item["lifetime"]
            origins = [item_origin, value_origin, *competing]
            origins.extend(inputs.row(origin) for event in lifetime["events"] for origin in event["origins"])
            origins.extend(inputs.row(origin) for origin in lifetime["unresolved_origins"])
            stocks.append({
                "item": item["item"], "kind": item["kind"], "amount": totals.amount(value["amount"]),
                "usable": not property_tracing.amount_problems(selected or {}),
                "observation": value["observation"], "origins": origins,
            })
    flows = []
    for flow in point["flows"]:
        posting = postings[flow["id"]]
        if any(flow.get(key) != posting.get(key) for key in ("signed_amount", "date", "transaction_date",
                                                             "transaction_date_column", "transaction_date_at")):
            raise EstateError("input_mismatch", "A cash-flow contributor does not match its dated Accounting posting.")
        flows.append({**posting, "kind": flow["kind"]})
    flow_totals = {}
    for metric in ("income", "spending"):
        measure = point["totals"][metric]
        flow_totals[metric] = {**measure, "origins": [inputs.row(origin) for origin in measure["origins"]]}
    return {
        "start": since, "end": end, "stock_as_of": end, "scope": "ledger_only", "items": details,
        "flows": flows,
        "totals": {
            "assets": calculator._stock_measure(stocks, kind="asset"),
            "debts": calculator._stock_measure(stocks, kind="debt"),
            "net": calculator._stock_measure(stocks, net=True),
            **flow_totals,
        },
    }


def _events(snapshot, start, end, inputs):
    events = []
    currency = snapshot["request"]["currency"]
    for event in snapshot["events"]:
        if event.get("currency") not in (None, currency) or event.get("amount") is not None and not event.get("currency"):
            continue
        origin = inputs.row(event["origin"])
        fields = inputs.fields[origin["package"], origin["dataset"], origin["id"]]
        kind = event["event"]
        dates = [("date", event["date"])]
        if kind == "position":
            dates.extend((field, event.get(field)) for field in ("effective", "termination"))
        for field, day in dates:
            if not day or not start <= day <= end:
                continue
            source, references = inputs.date_evidence(origin, field)
            row = {**event, "date": day, "date_field": field, "origin": source, "references": references,
                   "reference_scope": references[0]["scope"] if references else source["scope"]}
            if kind == "value_observation":
                row["party"] = fields.get("owner")
                row["title"] = event["item"] + " · balance observation"
            elif kind in ("milestone", "classification"):
                row["party"] = fields.get("asserted_by")
                row["title"] = " · ".join(v for v in (event.get("milestone_kind") or event.get("classification"), event["posture"]) if v)
            elif kind == "actual_transfer":
                row["title"] = " · ".join(v for v in (event["item"], event["transfer_kind"], event["party"]) if v)
                row["review"] = financial_chronology._clean(fields.get("review"))
                reverses = financial_chronology._clean(fields.get("reverses"))
                row["is_reversal"] = reverses is not None or (event["transfer_kind"] or "").casefold() == "reversal"
            elif kind == "position":
                row["title"] = " · ".join(v for v in (event["position"], event["position_kind"]) if v)
                if field != "date":
                    row.update(id=event["id"] + "#" + field, event="position_" + field, row_id=event["id"],
                               title=row["title"] + " · " + field + " date")
            events.append(row)
    return sorted(events, key=lambda row: (row["date"], row["event"], row["id"]))


def _postings(transactions, currency, inputs):
    out = {}
    for row in transactions["rows"]:
        fields = row["fields"]
        if (fields.get("currency") or "").strip() != currency:
            continue
        amount = None
        if not row.get("problems"):
            try:
                amount = package_reports.transaction_amount(fields)
            except ValueError:
                pass
        origin = inputs.entries["accounting", "transactions", row["id"]]
        out[row["id"]] = {
            "id": row["id"], "transaction": fields.get("transaction_id"), "date": row["date"],
            **inputs.transaction_dates.get(row["id"], {}),
            "kind": fields.get("kind"), "account": fields.get("account"), "owner": fields.get("owner"),
            "category": fields.get("category"), "payee": fields.get("payee"), "description": fields.get("description"),
            "currency": currency, "signed_amount": financial_series._decimal_text(amount),
            "state": "known" if amount is not None else "unknown", "origin": origin,
            "included_in_flow_totals": financial_series._flow_kind(row) is not None,
        }
    return out


def _phase_data(series, inputs):
    marriage = series.get("marriage")
    if marriage is None:
        return {"phases": [], "phase_limitations": []}
    phases = []
    for phase in marriage["phases"]:
        evidence = [inputs.date_evidence(origin, "date") for origin in phase["provenance"]]
        phases.append({
            **phase, "provenance": [source for source, _ in evidence],
            "references": financial_series._origins_unique(ref for _, refs in evidence for ref in refs),
        })
    return {
        "phases": phases, "phase_bounds": marriage["rules"]["phases"],
        "phase_calculator": marriage["calculator"],
        "phase_limitations": [issue for issue in marriage["limitations"]
                              if issue["code"] in ("phase_unsupported", "event_posture_unsupported", "event_conflict", "event_order_conflict")],
    }


def _as_released(window, result, release):
    """The window's calculator, narrative fingerprint, and result as an earlier calculator release wrote them."""
    series_version, narrative_version, added = release
    calculator = {**window["calculator"], "version": series_version}
    marriage = window.get("marriage")
    if marriage is None:
        return calculator, None, result
    narrative = {**marriage["calculator"], "version": narrative_version}
    section = {**{key: value for key, value in marriage.items() if key not in added}, "calculator": narrative}
    return calculator, marriage_narrative.read_digest(window["request"], section), {**result, "phase_calculator": narrative}


def _checkpoint_digest(snapshot):
    # Chronology's own read digest includes its boundary switch. Bind every returned section, including optional ones.
    return receipts.seal_digest({**snapshot, "request": {k: v for k, v in snapshot["request"].items() if k != "for_export"},
                                 "provenance": {k: v for k, v in snapshot["provenance"].items() if k != "input_sha256"}})


def compare(ws, request, *, expected_input_sha256=None):
    """Read both checkpoints under one lock. A frozen input digest also binds the requested selection."""
    return _compare(ws, request, expected_input_sha256=expected_input_sha256, transaction_dates=True)


def compare_for_display(ws, request):
    """Index the same permitted postings for the native reader, outside the export and replay contract."""
    result = compare(ws, request)
    if not result["request"]["for_export"]:
        from .ledger_movement import movement
        result["movement"] = movement(result)
    return result


def compare_before_transaction_dates(ws, request, *, expected_input_sha256):
    """Replay a frozen export made before supplementary transaction dates entered the projection."""
    return _compare(ws, request, expected_input_sha256=expected_input_sha256, transaction_dates=False)


def _compare(ws, request, *, expected_input_sha256, transaction_dates):
    if assistant_mode():
        raise EstateError("person_required", "Only the person can read an estate comparison.")
    request = _request(request)
    if not transaction_dates and (not request["for_export"] or type(expected_input_sha256) is not str
                                  or not re.fullmatch(r"[0-9a-f]{64}", expected_input_sha256)):
        raise EstateError("invalid_request", "Archive replay requires the saved export request and its full input SHA-256.")
    start, end = request["start"], request["end"]
    with ws.reading():
        ws = open_workspace(ws.root)
        head = receipts.log_head(ws)
        after = _snapshot(ws, request, end, request["selected"], request["position"])
        dates = _selected_dates(after)
        selected = {key: [identifier for identifier in ids if dates[key][identifier] <= start]
                    for key, ids in request["selected"].items()}
        position = request["position"]
        if position and dates["position"][position] > start:
            position = None
        before = after if start == end else _snapshot(ws, request, start, selected, position)
        if before is not after:
            _selected_dates(before)
        if any(snapshot["provenance"]["record_head"] != head for snapshot in (before, after)):
            raise EstateError("input_mismatch", "The financial checkpoints belong to different record revisions.")
        adapter = marriage_narrative.adapter(packages.installed(ws))
        extra = property_tracing.range_attributions(ws, request) if adapter else None
        inputs = _Inputs(ws, (after, before), request["for_export"], transaction_dates=transaction_dates, extra=extra)
        statement_coverage = estate_statement_coverage.read(ws, request, after["items"], inputs)
        transactions = package_reports.query(
            ws, "accounting", "transactions", since=min(start, request["before_since"], request["after_since"]),
            until=end, for_export=request["for_export"],
        )
        postings = _postings(transactions, request["currency"], inputs)
        ranges = {}
        for since, snapshot in ((request["before_since"], before), (request["after_since"], after), (start, after)):
            key = (since, snapshot["request"]["as_of"])
            if key not in ranges:
                ranges[key] = _range(ws, since, snapshot, adapter, transaction_dates=transaction_dates)
        before_range, after_range = ranges[request["before_since"], start], ranges[request["after_since"], end]
        window = ranges[start, end]
        for series in (before_range, after_range, window):
            for origin in series["provenance"]["inputs"]:
                if (origin["package"], origin["dataset"], origin["id"]) not in inputs.entries:
                    raise EstateError("input_mismatch", "A financial interval used a row absent from the checkpoints.")
        before_flow = _checkpoint(ws, before, before_range, postings, inputs)
        after_flow = _checkpoint(ws, after, after_range, postings, inputs)
        events = _events(after, start, end, inputs)
        flows = [row for row in postings.values() if start <= row["date"] <= end]
        phase_data = _phase_data(window, inputs)
        package_refs = list(after["provenance"]["packages"])
        if adapter:
            package_refs.append(packages.reference(adapter))
        revision = receipts.seal_digest({"workspace": ws.id, "record_head": head, "packages": package_refs})
        provenance = {
            "record_head": head, "source_revision_sha256": revision, "packages": package_refs, **inputs.provenance(),
        }
        result = {"before_flow": before_flow, "after_flow": after_flow, "events": events, "flows": flows,
                  "statement_coverage": statement_coverage, **phase_data}
        bound = {
            "schema": SCHEMA, "calculator": CALCULATOR, "provenance": dict(provenance),
            "request": {key: value for key, value in request.items() if key != "for_export"},
            "checkpoints": [_checkpoint_digest(snapshot) for snapshot in (before, after)],
        }
        marriage_read = window["marriage"]["input_sha256"] if adapter else None
        digest = receipts.seal_digest({**bound, "series_calculator": window["calculator"], **result})
        if expected_input_sha256 is not None and expected_input_sha256 != digest:
            for release in EARLIER_CALCULATORS:
                calculator, earlier_read, earlier = _as_released(window, result, release)
                digest = receipts.seal_digest({**bound, "series_calculator": calculator, **earlier})
                if digest == expected_input_sha256:
                    marriage_read, result = earlier_read, earlier
                    break
            else:
                raise EstateError("stale_comparison", "The estate comparison inputs changed. Read the comparison again.")
        provenance.update(
            input_sha256=digest, before_input_sha256=before["provenance"]["input_sha256"],
            after_input_sha256=after["provenance"]["input_sha256"],
        )
        provenance["range_input_sha256"] = [r["provenance"]["input_sha256"] for r in (before_range, after_range, window)]
        if adapter:
            provenance["marriage_read_sha256"] = marriage_read
        provenance["read_sha256"] = receipts.seal_digest({"request": request, "provenance": provenance})
        return {
            "schema": SCHEMA, "calculator": CALCULATOR, "request": request, "before": before, "after": after,
            **result, "provenance": provenance,
        }
