"""Complete visible selection candidates from installed financial packages.

``catalog(ws, request)`` reads package datasets directly, without an as-of date,
report, projection, or display-table filter. Candidate IDs are the IDs accepted
by Financial Chronology requests. The catalog never selects a candidate.

Optional package extension metadata can supply display labels without changing
candidate membership or adding a dependency on any domain package::

    "extensions": {
        "org.example.finance": {
            "display_labels": {
                "scenarios": {"planning": "Planning case"},
                "position_kinds": {"proposal": "Member proposal"}
            }
        }
    }

Label groups include ``currencies``, ``scenarios``, ``items``, ``positions``,
``value_observations``, ``decisions``, ``milestones``, ``owners``,
``classification_values``, ``milestone_kinds``, ``position_kinds``,
``postures``, ``reviews``, and ``lifecycles``. Labels are resolved only for
values already visible through the requested read boundaries.
"""
from __future__ import annotations

import hashlib
import json
import re

from . import CollatorError, package_reports, packages, receipts, records, sources, totals
from .workspace import open_workspace

SCHEMA = "factualfilings.finance-catalog/0.1"
CATALOG_VERSION = "0.2.0"
PACKAGE = "financial-chronology"
ACCOUNTING = "accounting"
REGISTER = "statement-ledger"
FINANCE_CONTRACT = "factualfilings.finance-chronology/0.1"
REQUEST_KEYS = {"contract", "boundary", "for_export"}
COLLECTIONS = ("currencies", "scenarios", "positions", "value_observations", "classifications", "milestones")
CORE_DATASETS = ("items", "milestones", "classifications", "positions")
ACCOUNTING_DATASETS = ("balances", "transactions")
LABEL_GROUPS = {
    "currencies", "scenarios", "items", "positions", "value_observations", "decisions", "milestones",
    "owners", "classification_values", "milestone_kinds", "position_kinds", "postures", "reviews", "lifecycles",
}


class CatalogError(CollatorError):
    """An actionable catalog refusal with a stable machine-readable code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _fail(code, message):
    raise CatalogError(code, message)


def _clean(value):
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _decimal_text(value):
    if value is None:
        return None
    if value.is_zero():
        return "0"
    return format(value, "f")


def _request(request):
    if not isinstance(request, dict):
        _fail("invalid_request", "Give the catalog request as an object.")
    unknown = set(request) - REQUEST_KEYS
    if unknown:
        _fail("invalid_request", "Unknown request field(s): " + ", ".join(sorted(unknown)) + ".")
    contract = request.get("contract", SCHEMA)
    if contract != SCHEMA:
        _fail("unsupported_contract", "The catalog supports only " + SCHEMA + ".")
    boundary = request.get("boundary")
    if boundary not in (None, "ai", "local"):
        _fail("invalid_boundary", "The read boundary must be ai or local when supplied.")
    for_export = request.get("for_export", False)
    if type(for_export) is not bool:
        _fail("invalid_request", "for_export must be true or false.")
    return {"boundary": boundary, "for_export": for_export}


def _human(value):
    text = _clean(value)
    if text is None:
        return None
    text = re.sub(r"[_-]+", " ", text)
    return text[:1].upper() + text[1:]


def _unique_origins(origins):
    found = {}
    for origin in origins:
        if origin is not None:
            found[_canonical(origin)] = origin
    return [found[key] for key in sorted(found)]


class _Catalog:
    def __init__(self, ws, request, installed, financial, accounting):
        self.ws = ws
        self.request = request
        self.installed = installed
        self.financial = financial
        self.accounting = accounting
        self.manifests = self._finance_manifests()
        self.data = {}
        self.definitions = {}
        self.origins = {}
        self.source_hashes = {}
        self.revision_cache = {}
        self.labels = self._display_labels()
        self.items = {}
        self.usable_item_ids = set()

    def _finance_manifests(self):
        """Include the finance packages, their direct extensions, and registered account dates."""
        selected = {PACKAGE: self.financial, ACCOUNTING: self.accounting}
        for manifest in self.installed:
            if PACKAGE in manifest.get("requires", {}) or manifest["id"] == REGISTER:
                selected[manifest["id"]] = manifest
        return [selected[name] for name in sorted(selected)]

    def _display_labels(self):
        found = {group: {} for group in LABEL_GROUPS}
        for manifest in self.manifests:
            extensions = manifest.get("extensions", {})
            for namespace in sorted(extensions):
                extension = extensions[namespace]
                if not isinstance(extension, dict):
                    continue
                supplied = extension.get("display_labels", {})
                if not isinstance(supplied, dict):
                    continue
                for group, values in supplied.items():
                    if group not in LABEL_GROUPS or not isinstance(values, dict):
                        continue
                    for value, label in values.items():
                        value, label = _clean(value), _clean(label)
                        if value is not None and label is not None:
                            found[group][value] = label
        return found

    def _supplied_label(self, group, value):
        return self.labels[group].get(_clean(value)) if _clean(value) is not None else None

    def _display(self, group, value, *, human=True):
        value = _clean(value)
        if value is None:
            return None
        return self._supplied_label(group, value) or (_human(value) if human else value)

    def _read(self):
        for manifest in self.manifests:
            package = manifest["id"]
            datasets = packages.capabilities(manifest).get("datasets", {})
            for dataset in sorted(datasets):
                if package == REGISTER and dataset != "accounts":
                    continue
                self.definitions[(package, dataset)] = datasets[dataset]
                self.data[(package, dataset)] = package_reports.query(
                    self.ws, package, dataset,
                    boundary=self.request["boundary"], for_export=self.request["for_export"],
                )

    def _result(self, package, dataset):
        return self.data.get((package, dataset), {"rows": [], "coverage": {"visible": 0, "withheld": 0}, "issues": []})

    def _date_extent(self):
        days = set()
        for key, result in self.data.items():
            definition = self.definitions[key]
            if definition.get("date"):
                days.update(row["date"] for row in result["rows"])
            for name, spec in definition["fields"].items():
                if spec.get("type") == "date" and name != definition.get("date"):
                    days.update(package_reports._day(row["fields"].get(name), spec.get("format", "iso"))
                                for row in result["rows"])
        days.discard(None)
        return {"start": min(days, default=None), "end": max(days, default=None)}

    def origin(self, package, dataset, row):
        key = (package, dataset, row["id"])
        if key in self.origins:
            return dict(self.origins[key])
        source = row.get("source")
        if source and source not in self.source_hashes:
            self.source_hashes[source] = sources.load_meta(self.ws, source)["sha256"]
        row_id = row["id"]
        if row_id not in self.revision_cache:
            history = records.history(self.ws, row_id)
            self.revision_cache[row_id] = [entry["seq"] for entry in history if isinstance(entry.get("seq"), int)]
        revisions = self.revision_cache[row_id]
        origin = {
            "package": package, "dataset": dataset, "id": row_id,
            "table": row.get("table"), "source": source, "origin": row.get("origin"),
            "source_sha256": self.source_hashes.get(source) if source else None,
            "revision": revisions[-1] if revisions else None, "revisions": revisions,
        }
        self.origins[key] = origin
        return dict(origin)

    def _common(self, identifier, label, origins):
        origins = _unique_origins(origins)
        origin = dict(origins[0]) if len(origins) == 1 else None
        source_ids = sorted({origin.get("source") for origin in origins if origin.get("source")})
        return {
            "id": identifier,
            "label": label or identifier,
            "selected": False,
            "source": source_ids[0] if len(source_ids) == 1 else None,
            "origin": origin,
            "provenance": origins,
        }

    @staticmethod
    def _label(parts):
        return " · ".join(str(part) for part in parts if part is not None and str(part))

    def _build_items(self):
        grouped = {}
        for row in self._result(PACKAGE, "items")["rows"]:
            fields = row["fields"]
            item = _clean(fields.get("item"))
            if item is not None:
                grouped.setdefault(item, []).append(row)
                if not row.get("problems") and (_clean(fields.get("kind")) or "").casefold() in ("asset", "debt"):
                    self.usable_item_ids.add(item)
        for item, rows in grouped.items():
            titles = {_clean(row["fields"].get("title")) for row in rows}
            titles.discard(None)
            owners = {_clean(row["fields"].get("owner")) for row in rows}
            owners.discard(None)
            title = next(iter(titles)) if len(titles) == 1 else None
            self.items[item] = {
                "label": self._display("items", item) if "items" in self.labels and item in self.labels["items"]
                         else (title or self._display("items", item)),
                "owner": next(iter(owners)) if len(owners) == 1 else None,
            }

    def _item_label(self, item):
        if item in self.items:
            return self.items[item]["label"]
        return self._display("items", item)

    def _build_currencies_and_scenarios(self):
        currencies = {}
        scenarios = {}
        for (package, dataset), result in self.data.items():
            fields = self.definitions[(package, dataset)]["fields"]
            for row in result["rows"]:
                origin = self.origin(package, dataset, row)
                if "currency" in fields:
                    currency = _clean(row["fields"].get("currency"))
                    if currency is not None:
                        currencies.setdefault(currency, []).append(origin)
                if "scenario" in fields:
                    scenario = _clean(row["fields"].get("scenario"))
                    if scenario is not None:
                        scenarios.setdefault(scenario, []).append(origin)
        self.currencies = [
            {
                **self._common(value, self._display("currencies", value, human=False), origins),
                "currency": value,
                "input_count": len(_unique_origins(origins)),
            }
            for value, origins in sorted(currencies.items())
        ]
        self.scenarios = [
            {
                **self._common(value, self._display("scenarios", value), origins),
                "scenario": value,
                "lifecycle": "scenario",
                "lifecycle_label": self._display("lifecycles", "scenario"),
                "input_count": len(_unique_origins(origins)),
            }
            for value, origins in sorted(scenarios.items())
        ]

    def _build_values(self):
        out = []
        for row in self._result(ACCOUNTING, "balances")["rows"]:
            fields = row["fields"]
            item = _clean(fields.get("account"))
            amount = totals.amount(fields.get("balance"))
            currency = _clean(fields.get("currency"))
            owner = _clean(fields.get("owner"))
            origin = self.origin(ACCOUNTING, "balances", row)
            amount_label = (_decimal_text(amount) + ((" " + currency) if currency else "")) if amount is not None else (
                "Amount unreadable" if _clean(fields.get("balance")) is not None else "Amount not recorded"
            )
            label = self._label((
                self._item_label(item), row.get("date") or "Date not recorded", amount_label,
                self._display("owners", owner, human=False), _clean(fields.get("description")),
            ))
            out.append({
                **self._common(row["id"], self._supplied_label("value_observations", row["id"]) or label, [origin]),
                "observation": row["id"],
                "item": item,
                "item_label": self._item_label(item),
                "date": row.get("date"),
                "recorded_date": _clean(fields.get("date")),
                "amount": _decimal_text(amount),
                "recorded_amount": fields.get("balance"),
                "currency": currency,
                "owner": owner,
                "owner_label": self._display("owners", owner, human=False),
                "accounting_kind": _clean(fields.get("kind")),
                "institution": _clean(fields.get("institution")),
                "description": _clean(fields.get("description")),
                "lifecycle": "observed",
                "lifecycle_label": self._display("lifecycles", "observed"),
                "item_known": item in self.usable_item_ids,
                "problems": list(row.get("problems") or []),
            })
        out.sort(key=lambda row: (row["item"] or "", row["date"] is None, row["date"] or "", row["id"]))
        self.value_observations = out

    def _build_classifications(self):
        out = []
        for row in self._result(PACKAGE, "classifications")["rows"]:
            fields = row["fields"]
            decision = _clean(fields.get("decision"))
            item = _clean(fields.get("item"))
            component = _clean(fields.get("component"))
            classification = _clean(fields.get("classification"))
            posture = _clean(fields.get("posture"))
            review = _clean(fields.get("review"))
            origin = self.origin(PACKAGE, "classifications", row)
            label = self._label((
                self._item_label(item), component, self._display("classification_values", classification),
                self._display("postures", posture), self._display("reviews", review),
                row.get("date") or "Date not recorded",
            ))
            identifier = decision or row["id"]
            out.append({
                **self._common(identifier, self._supplied_label("decisions", decision) or label, [origin]),
                "decision": decision,
                "row_id": row["id"],
                "item": item,
                "item_label": self._item_label(item),
                "component": component,
                "classification": classification,
                "classification_label": self._display("classification_values", classification),
                "posture": posture,
                "posture_label": self._display("postures", posture),
                "lifecycle": posture,
                "lifecycle_label": self._display("lifecycles", posture) or self._display("postures", posture),
                "asserted_by": _clean(fields.get("asserted_by")),
                "date": row.get("date"),
                "recorded_date": _clean(fields.get("date")),
                "reason": _clean(fields.get("reason")),
                "reviewer": _clean(fields.get("reviewer")),
                "review": review,
                "review_label": self._display("reviews", review),
                "item_known": item in self.usable_item_ids,
                "problems": list(row.get("problems") or []),
            })
        out.sort(key=lambda row: (
            row["item"] or "", row["component"] or "", row["date"] is None,
            row["date"] or "", row["decision"] or "", row["row_id"],
        ))
        self.classifications = out

    def _build_positions(self):
        rows = self._result(PACKAGE, "positions")["rows"]
        superseded_by = {}
        for row in rows:
            earlier = _clean(row["fields"].get("supersedes"))
            current = _clean(row["fields"].get("position"))
            if earlier and current:
                superseded_by.setdefault(earlier, set()).add(current)
        position_fields = self.definitions.get((PACKAGE, "positions"), {}).get("fields", {})
        effective_format = position_fields.get("effective", {}).get("format", "iso")
        termination_format = position_fields.get("termination", {}).get("format", "iso")
        out = []
        for row in rows:
            fields = row["fields"]
            position = _clean(fields.get("position"))
            kind = _clean(fields.get("kind"))
            party = _clean(fields.get("party"))
            version = _clean(fields.get("version"))
            raw_effective = _clean(fields.get("effective"))
            raw_termination = _clean(fields.get("termination"))
            effective = package_reports._day(raw_effective, effective_format)
            termination = package_reports._day(raw_termination, termination_format)
            origin = self.origin(PACKAGE, "positions", row)
            label = self._label((
                self._display("position_kinds", kind), position or row["id"],
                row.get("date") or "Date not recorded",
                ("Version " + version) if version else None, self._display("owners", party, human=False),
            ))
            identifier = position or row["id"]
            out.append({
                **self._common(identifier, self._supplied_label("positions", position) or label, [origin]),
                "position": position,
                "row_id": row["id"],
                "date": row.get("date"),
                "recorded_date": _clean(fields.get("date")),
                "kind": kind,
                "kind_label": self._display("position_kinds", kind),
                "party": party,
                "owner": party,
                "owner_label": self._display("owners", party, human=False),
                "version": version,
                "supersedes": _clean(fields.get("supersedes")),
                "superseded_by": sorted(superseded_by.get(position, ())) if position else [],
                "note": _clean(fields.get("note")),
                "effective": effective,
                "recorded_effective": raw_effective,
                "termination": termination,
                "recorded_termination": raw_termination,
                "lifecycle": kind,
                "lifecycle_label": self._display("lifecycles", kind) or self._display("position_kinds", kind),
                "problems": list(row.get("problems") or []),
            })
        out.sort(key=lambda row: (row["date"] is None, row["date"] or "", row["position"] or "", row["row_id"]))
        self.positions = out

    def _build_milestones(self):
        out = []
        for row in self._result(PACKAGE, "milestones")["rows"]:
            fields = row["fields"]
            milestone = _clean(fields.get("milestone"))
            kind = _clean(fields.get("kind"))
            posture = _clean(fields.get("posture"))
            asserted_by = _clean(fields.get("asserted_by"))
            origin = self.origin(PACKAGE, "milestones", row)
            label = self._label((
                self._display("milestone_kinds", kind), milestone or row["id"],
                row.get("date") or "Date not recorded", self._display("postures", posture),
                self._display("owners", asserted_by, human=False),
            ))
            identifier = milestone or row["id"]
            out.append({
                **self._common(identifier, self._supplied_label("milestones", milestone) or label, [origin]),
                "milestone": milestone,
                "row_id": row["id"],
                "date": row.get("date"),
                "recorded_date": _clean(fields.get("date")),
                "kind": kind,
                "kind_label": self._display("milestone_kinds", kind),
                "asserted_by": asserted_by,
                "owner": asserted_by,
                "owner_label": self._display("owners", asserted_by, human=False),
                "posture": posture,
                "posture_label": self._display("postures", posture),
                "lifecycle": posture,
                "lifecycle_label": self._display("lifecycles", posture) or self._display("postures", posture),
                "note": _clean(fields.get("note")),
                "problems": list(row.get("problems") or []),
            })
        out.sort(key=lambda row: (row["date"] is None, row["date"] or "", row["milestone"] or "", row["row_id"]))
        self.milestones = out

    @staticmethod
    def _state(visible, withheld):
        if visible and withheld:
            return "partial"
        if withheld:
            return "withheld"
        return "visible" if visible else "empty"

    def _coverage(self):
        datasets = {}
        for (package, dataset), result in sorted(self.data.items()):
            coverage = dict(result["coverage"])
            visible = coverage.get("visible", len(result["rows"]))
            withheld = coverage.get("withheld", 0)
            coverage.update(
                empty=not visible and not withheld,
                state=self._state(visible, withheld),
            )
            datasets[package + "." + dataset] = coverage

        candidate_sources = {
            "positions": [(PACKAGE, "positions")],
            "value_observations": [(ACCOUNTING, "balances")],
            "classifications": [(PACKAGE, "classifications")],
            "milestones": [(PACKAGE, "milestones")],
        }
        candidate_sources["currencies"] = [
            key for key, definition in self.definitions.items() if "currency" in definition["fields"]
        ]
        candidate_sources["scenarios"] = [
            key for key, definition in self.definitions.items() if "scenario" in definition["fields"]
        ]
        candidates = {}
        for name in COLLECTIONS:
            visible = len(getattr(self, name))
            withheld = sum(self._result(*key)["coverage"].get("withheld", 0) for key in candidate_sources[name])
            candidates[name] = {
                "visible": visible,
                "withheld": withheld,
                "withheld_rows": withheld,
                "empty": not visible and not withheld,
                "state": self._state(visible, withheld),
            }
        visible_rows = sum(coverage.get("visible", 0) for coverage in datasets.values())
        withheld = sum(coverage.get("withheld", 0) for coverage in datasets.values())
        return {
            "datasets": datasets,
            "candidates": candidates,
            "visible_rows": visible_rows,
            "withheld": withheld,
            "withheld_rows": withheld,
            "empty": not visible_rows and not withheld,
            "state": self._state(visible_rows, withheld),
            "issues": sum(coverage.get("issues", 0) for coverage in datasets.values()),
        }

    def _issues(self):
        out = []
        for (package, dataset), result in sorted(self.data.items()):
            rows = {row["id"]: row for row in result["rows"]}
            for problem in result.get("issues", []):
                reasons = [str(reason) for reason in problem.get("reasons") or []]
                row = rows.get(problem.get("id"))
                out.append({
                    "code": "invalid_value_observation" if (package, dataset) == (ACCOUNTING, "balances")
                            else "invalid_package_row",
                    "severity": "warning",
                    "message": "; ".join(reasons) or "The package query reported an unresolved row.",
                    "package": package,
                    "dataset": dataset,
                    "id": problem.get("id"),
                    "origin": self.origin(package, dataset, row) if row is not None else {
                        "package": package, "dataset": dataset,
                        "id": problem.get("id"), "origin": problem.get("origin"),
                    },
                    "reasons": reasons,
                })
        out.sort(key=_canonical)
        return out

    def _provenance(self, coverage):
        inputs = []
        fingerprint_rows = []
        for (package, dataset), result in sorted(self.data.items()):
            for row in result["rows"]:
                origin = self.origin(package, dataset, row)
                inputs.append(origin)
                fingerprint_rows.append({**origin, "fields": row["fields"], "problems": list(row.get("problems") or [])})
        inputs.sort(key=lambda origin: (origin["package"], origin["dataset"], origin["id"], origin.get("origin") or ""))
        fingerprint_rows.sort(key=lambda origin: (
            origin["package"], origin["dataset"], origin["id"], origin.get("origin") or "",
        ))
        package_refs = [packages.reference(manifest) for manifest in self.manifests]
        digest_body = {
            "request": self.request,
            "packages": package_refs,
            "inputs": fingerprint_rows,
            "coverage": coverage["datasets"],
        }
        return {
            "record_head": receipts.log_head(self.ws),
            "input_sha256": hashlib.sha256(receipts.canonical(digest_body)).hexdigest(),
            "packages": package_refs,
            "inputs": inputs,
            "sources": [
                {"id": source, "sha256": self.source_hashes[source]} for source in sorted(self.source_hashes)
            ],
        }

    def build(self):
        self._read()
        self._build_items()
        self._build_currencies_and_scenarios()
        self._build_values()
        self._build_classifications()
        self._build_positions()
        self._build_milestones()
        coverage = self._coverage()
        return {
            "schema": SCHEMA,
            "catalog": {"id": "financial-catalog", "version": CATALOG_VERSION},
            "package": packages.reference(self.financial),
            "accounting": packages.reference(self.accounting),
            "request": self.request,
            "selection": {
                "classification_history": True,
                "currency": None,
                "scenario": None,
                "position": None,
                "values": [],
                "classifications": [],
                "milestones": [],
                "automatic": False,
            },
            "rules": {
                "automatic_selection": False,
                "currency_conversion": False,
                "date_filter": False,
                "report_filter": False,
            },
            "currencies": self.currencies,
            "scenarios": self.scenarios,
            "positions": self.positions,
            "value_observations": self.value_observations,
            "classifications": self.classifications,
            "milestones": self.milestones,
            "date_extent": self._date_extent(),
            "effectiveDates": sorted({
                row["effective"] for row in self.positions if row["effective"] and not row["problems"]
            }),
            "issues": self._issues(),
            "coverage": coverage,
            "provenance": self._provenance(coverage),
        }


def catalog(ws, request) -> dict:
    """Return every visible finance selection candidate in one consistent read.

    The request may contain ``boundary`` (``ai`` or ``local``), ``for_export``,
    and an optional ``contract`` equal to :data:`SCHEMA`. No selection, date,
    currency, scenario, or report filter is accepted. Package fences and the
    process's assistant mode are applied by the package reads before candidates,
    provenance, or source fingerprints are assembled.
    """
    request = _request(request)
    with ws.reading():
        ws = open_workspace(ws.root)
        installed = packages.installed(ws)
        financial = packages.get(ws, PACKAGE)
        accounting = packages.get(ws, ACCOUNTING)
        extension = financial.get("extensions", {}).get("io.factualfilings.finance", {})
        if extension.get("contract") != FINANCE_CONTRACT:
            _fail(
                "unsupported_package",
                "The installed Financial Chronology package does not implement " + FINANCE_CONTRACT + ".",
            )
        required_accounting = financial.get("requires", {}).get(ACCOUNTING)
        if required_accounting is not None and accounting["version"] != required_accounting:
            _fail(
                "unsupported_package",
                "This catalog requires Accounting " + required_accounting +
                "; the installed version is " + accounting["version"] + ".",
            )
        financial_datasets = packages.capabilities(financial).get("datasets", {})
        accounting_datasets = packages.capabilities(accounting).get("datasets", {})
        if (any(name not in financial_datasets for name in CORE_DATASETS)
                or any(name not in accounting_datasets for name in ACCOUNTING_DATASETS)):
            _fail("unsupported_package", "The installed packages do not expose the datasets required by this catalog.")
        return _Catalog(ws, request, installed, financial, accounting).build()
