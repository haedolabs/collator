"""Person-only, read-only review of working rows that have no package binding.

A page examines at most limit native addresses, including withheld rows and
nonmatches. Continue with next_offset while more is true. A draft can describe
one dataset only. It never binds a working table or accepts an assertion.
"""
from __future__ import annotations

from . import CollatorError, estate_anchor_leads, owned, package_reports, package_tables, packages, receipts, records, sources, store, tables, totals
from .rules import assistant_mode
from .workspace import open_workspace

SCHEMA = "factualfilings.estate-intake/0.1"
DATASETS = {"financial-chronology": ("items", "classifications", "positions", "allocations", "transfers", "milestones"),
            "accounting": ("balances",)}
MAX_PAGE = 200
ITEM_LIMIT = 100


def _person():
    if assistant_mode():
        raise CollatorError("Only the person can review working financial rows.")


def _normalized(columns):
    return {key.strip().casefold().replace(" ", "_"): key for key in columns}


def _working(schema, *, general=True):
    if schema.get("as_relationships") or schema.get("never_repeat"):
        return False
    columns = _normalized(schema["columns"]).keys()
    if len(columns) != len(schema["columns"]):
        return False
    # An inventory, a dated assertion, or a party's planning worksheet.
    return bool(
        "item" in columns and {"kind", "holder", "value_basis", "as_of", "tax_class"} & columns
        or {"item", "item_id", "account", "title"} & columns and any("position" in k or "forecast" in k for k in columns)
        or {"milestone", "date"} <= columns
        or {"position", "party"} <= columns
        or {"allocation", "component"} <= columns
        or {"transfer", "party", "date"} <= columns
        or {"classification", "component"} <= columns
        or general and estate_anchor_leads.relevant(columns)
    )


def _definitions(ws):
    manifests = {m["id"]: m for m in packages.installed(ws)}
    definitions, datasets = {}, {}
    for package, names in DATASETS.items():
        if package not in manifests:
            continue
        installed = packages.capabilities(manifests[package]).get("datasets", {})
        for name in names:
            if name in installed:
                fields = definitions[name] = installed[name]["fields"]
                datasets[name] = {"package": package, "fields": list(fields),
                                  "required": [k for k, spec in fields.items() if spec.get("required")]}
    return manifests, definitions, datasets


def _suggest(fields, datasets):
    """Copy only explicit inputs. A label, holder, or tax class conveys no legal decision."""
    values = {key: fields[col] for key, col in _normalized(fields).items()}
    title = values.get("title") or values.get("item")
    identity = values.get("item_id")
    kind = values.get("kind")
    stock = kind if kind in ("asset", "debt") else None
    planning = estate_anchor_leads.is_planning(fields)
    suggestions = {
        "items": {"title": title, "item": identity, "kind": stock},
        "balances": {} if planning or not (identity or values.get("item") or values.get("account")) else {"account": values.get("account"), "kind": stock, "date": values.get("as_of"),
                                         "balance": values.get("value"), "currency": values.get("currency")},
        "classifications": {"item": identity}, "allocations": {"item": identity},
        "transfers": {} if planning else {"item": identity},
    }
    # A proposed party, amount or share must never prefill actual performance.
    primary = {"milestones": "milestone", "classifications": "decision", "positions": "position",
               "allocations": "allocation", "transfers": "transfer"}
    drafts = {}
    for name, spec in datasets.items():
        draft = dict(suggestions.get(name, {}))
        if values.get(primary.get(name)) and (name not in ("transfers", "milestones") or not planning):
            for key in spec["fields"]:
                if key not in ("item", "kind", "posture", "review", "reviewer", "note") and key in values:
                    draft[key] = values[key]
        drafts[name] = {k: v for k, v in draft.items() if v and k in spec["fields"]}
    return title or values.get("milestone") or values.get("position"), drafts


def _proof(rec):
    """Retain native locators and recorded quote outcomes. Never resolve a path by guessing."""
    proof, gaps = [], []
    for ref in rec.get("references", []):
        ids, at = ref["sources"], ref.get("at")
        if len(ids) != 1 or not at or at.partition("#")[0] != ids[0]:
            gaps.append("Resolve the original source and place.")
            continue
        matches = [ev for ev in rec["evidence"] if ev["at"] == at]
        if not matches:
            proof.append({"source": ids[0], "locator": at, "anchor": "", "check": "unchecked"})
        if ref.get("unchecked_quote"):
            gaps.append("Check the quoted words at their source.")
    for ev in rec["evidence"]:
        at = ev["at"]
        proof.append({"source": at.partition("#")[0], "locator": at, "anchor": ev["quote"],
                      "check": ev["check"]["result"]})
    if not proof:
        gaps.append("Link a registered original.")
    if not proof or any("#" not in p["locator"] for p in proof):
        gaps.append("Identify the exact source place.")
    if not proof or any(not p["anchor"] or p["check"] != "found" for p in proof):
        gaps.append("Check the quoted words at their source.")
    if rec.get("misfit"):
        gaps.append(package_reports.MISFIT)
    return proof, list(dict.fromkeys(gaps))


class _Review:
    def __init__(self, ws, con):
        self.ws, self.con = ws, con
        self.manifests, self.definitions, self.datasets = _definitions(ws)
        self.bindings = {(b["table"], b["package"], b["dataset"]): b
                         for b in store.history_entries(ws, "package-table:", prefix=True) if b["op"] == "package_table"}
        self.bound = {key[0] for key in self.bindings}
        self.bound_sources = {b["source"] for b in self.bindings.values()}
        self.metas = {}
        self.versions = {k: m["version"] for k, m in self.manifests.items() if k in DATASETS}

    def working(self, name):
        if name in self.bound:
            return None
        entry = store._table_entry(self.con, self.ws, name)
        if entry and entry["source"] not in self.bound_sources and _working(entry["schema"]):
            return entry
        return None

    def permitted(self, entry, ids):
        # No replay of index-fenced rows or lookups in external folders.
        ws, con = self.ws, self.con
        native = [store._load_record(con, ws, rid) for rid in ids]
        for rec, visible in package_tables._live_rows(ws, con, entry, native, ("evidence",), self.metas):
            if not visible or set(records.fences_of(ws, rec, self.metas)) - ws.profile.fences.keys():
                continue
            linked = {entry["source"], records._described_source(ws, rec, self.metas)}
            linked.update(sid for ref in rec.get("references", ()) for sid in ref["sources"])
            linked.update(ev["at"].partition("#")[0] for ev in rec["evidence"])
            if all(self._current(sid) for sid in linked if sid):
                yield rec

    def _lineage(self, seeds):
        seen = set()
        for sid in seeds:
            while sid and sid not in seen:
                seen.add(sid)
                if sid not in self.metas:
                    self.metas[sid] = sources.load_meta(self.ws, sid)
                yield sid
                sid = (self.metas[sid].get("derived_from") or "").partition("#")[0]

    def _current(self, sid):
        seen = set()
        while sid:
            if sid in seen:
                return False
            seen.add(sid)
            if sid not in self.metas:
                self.metas[sid] = sources.load_meta(self.ws, sid)
            meta = self.metas[sid]
            labels = meta["fences"]
            if (meta.get("superseded_by") or set(labels) - self.ws.profile.fences.keys()
                    or self.ws.profile.keeps_out(labels, "evidence")):
                return False
            sid = (meta.get("derived_from") or "").partition("#")[0]
        return True

    def candidate(self, rec):
        title, drafts = _suggest(rec["fields"], self.datasets)
        proof, missing = _proof(rec)
        anchors = estate_anchor_leads.discover(rec["fields"], proof, missing)
        if not title:
            title = next((rec["fields"][col] for key, col in _normalized(rec["fields"]).items()
                          if key in ("headline", "statement", "key", "event")), None)
        fingerprint = receipts.seal_digest({"workspace": self.ws.id, "row": rec, "versions": self.versions})
        return {"id": rec["id"], "table": rec["table"], "title": title or rec["id"], "origin": rec.get("origin") or "",
                "fingerprint": fingerprint, "fields": rec["fields"], "sources": proof, "missing": missing,
                "anchors": anchors, "targets": list(drafts), "drafts": drafts, "status": "review_required"}

    def page(self, limit, offset):
        rows, withheld, skip, left = [], 0, offset, limit
        for table in store.table_names(self.con):
            entry = self.working(table)
            if not entry:
                continue
            if skip:
                size, = self.con.execute("select count(*) from rows where tbl = ? and retired = 0", (table,)).fetchone()
                if size <= skip:
                    skip -= size
                    continue
            batch = self.con.execute("select id, fenced from rows where tbl = ? and retired = 0 "
                                     "order by rowid limit ? offset ?", (table, left + 1, skip)).fetchall()
            skip = 0
            more = len(batch) > left
            batch = batch[:left]
            left -= len(batch)
            allowed = [rid for rid, fenced in batch if not fenced]
            visible = list(self.permitted(entry, allowed)) if allowed else []
            withheld += len(batch) - len(visible)
            inventory = _working(entry["schema"], general=False)
            for rec in visible:
                row = self.candidate(rec)
                if inventory or row["anchors"]:
                    rows.append(row)
            if more:
                return rows, withheld, True
        return rows, withheld, False

    def suggestions(self):
        """A bounded sample of permitted IDs, with no aggregation or implied match."""
        items, left = set(), ITEM_LIMIT
        for name, field in (("items", "item"), ("balances", "account")):
            if name not in self.datasets:
                continue
            package = self.datasets[name]["package"]
            manifest = self.manifests[package]
            for (table, p, d), binding in sorted(self.bindings.items()):
                if (p, d) != (package, name):
                    continue
                entry = store._table_entry(self.con, self.ws, table)
                if not entry or entry["sha256"] != binding["sha256"]:
                    continue
                if package_tables._table_hidden(self.ws, manifest, binding, ("evidence",), self.metas):
                    continue
                package_tables._check_version(self.ws, manifest, name, self.definitions[name], binding, {})
                ids = [rid for rid, in self.con.execute("select id from rows where tbl = ? and retired = 0 "
                                                        "and fenced = 0 order by rowid limit ?", (table, left + 1))]
                for rec in self.permitted(entry, ids[:left]) if left and ids else ():
                    key = binding["constants"].get(field) or rec["fields"].get(binding["mapping"].get(field))
                    if key and key.strip() and not rec.get("misfit"):
                        items.add(key.strip())
                if len(ids) > left:
                    return sorted(items), True
                left -= len(ids)
        return sorted(items), False


def review(ws, *, limit=100, offset=0, query="", anchor=""):
    """Read one bounded working page. Counts of withheld rows belong to this page."""
    _person()
    if not isinstance(anchor, str) or anchor not in ("", "any", *estate_anchor_leads.KINDS):
        raise CollatorError("Choose a supported event filter.")
    if (type(limit) is not int or not 1 <= limit <= MAX_PAGE or type(offset) is not int or not 0 <= offset < 2**63
            or not isinstance(query, str) or len(query) > 500):
        raise CollatorError("Give a page of 1–200 rows, a nonnegative offset and a short search phrase.")
    with ws.reading():
        ws = open_workspace(ws.root)
        with owned._connection(ws) as con:
            reader = _Review(ws, con)
            rows, withheld, more = reader.page(limit, offset)
            estate_anchor_leads.compare_page(rows)
            phrase = query.strip().casefold()
            if phrase:
                rows = [row for row in rows if any(phrase in s.casefold() for s in (row["id"], *row["fields"].values()))]
            if anchor:
                kinds = {"first_meeting", "dating"} if anchor == "dating" else {anchor}
                rows = [row for row in rows if any(anchor == "any" or lead["kind"] in kinds for lead in row["anchors"])]
            items, items_more = reader.suggestions()
            return {"schema": SCHEMA, "anchor_kinds": dict(estate_anchor_leads.KINDS), "datasets": reader.datasets,
                    "rows": rows, "withheld": withheld, "more": more,
                    "offset": offset, "limit": limit, "next_offset": offset + limit, "items": items, "items_more": items_more}


def prepare(ws, *, row_id, fingerprint, dataset, fields):
    """Check a person's single proposed mapping against the same current working row."""
    _person()
    if not all(isinstance(x, str) and x for x in (row_id, fingerprint, dataset)) or not isinstance(fields, dict):
        raise CollatorError("Choose a working row and a dataset to review.")
    with ws.reading():
        ws = open_workspace(ws.root)
        with owned._connection(ws) as con:
            reader = _Review(ws, con)
            entry = reader.working(row_id.partition("/")[0])
            exists = con.execute("select 1 from rows where id = ? and tbl = ? and retired = 0 and fenced = 0",
                                 (row_id, row_id.partition("/")[0])).fetchone()
            rec = next(reader.permitted(entry, [row_id]), None) if entry and exists else None
            row = reader.candidate(rec) if rec else None
            if (not row or row["fingerprint"] != fingerprint or dataset not in row["targets"]
                    or not row["anchors"] and not _working(entry["schema"], general=False)):
                raise CollatorError("The working row or dataset is unavailable or has changed. Refresh the review.")
            definitions = reader.definitions[dataset]
            if fields.keys() - definitions.keys() or any(not isinstance(v, str) or len(v) > 4000 for v in fields.values()):
                raise CollatorError("Use only the text fields of the selected dataset.")
            values = {k: v.strip() for k, v in fields.items() if v.strip()}
            missing = row["missing"] + package_reports._problems(values, definitions)
            if dataset in ("items", "balances") and values.get("kind") not in (None, "asset", "debt"):
                missing.append("Check whether the item is an asset or debt.")
            if dataset == "classifications" and values.get("posture", "").casefold() == "reviewed" and not values.get("reviewer"):
                missing.append("Identify the reviewer.")
            if dataset == "allocations" and not (values.get("share") or values.get("amount")):
                missing.append("Supply a documented share or amount.")
            if dataset in ("allocations", "transfers"):
                share = totals.amount(values.get("share"))
                if share is not None and (not 0 < share <= 1 or "$" in values["share"]):
                    missing.append("Check the documented fraction of the item.")
                if values.get("amount") and not values.get("currency"):
                    missing.append("Identify the currency for the amount.")
            if dataset in ("balances", "transfers", "milestones") and estate_anchor_leads.is_planning(rec["fields"]):
                missing.append("A forecast, proposal, scenario, or party position cannot supply an actual record.")
            if not missing:
                # Recheck only this chosen row and its full source lineage. A historical quote result is not a current source check.
                seeds = {entry["source"], records._described_source(ws, rec, reader.metas),
                         *(p["source"] for p in row["sources"])}
                for sid in reader._lineage(sid for sid in seeds if sid):
                    sources.verified_original(ws, reader.metas[sid])
                for proof in row["sources"]:
                    checked = tables.checked_quote(ws, proof["anchor"], proof["source"], proof["locator"])
                    proof["check"] = checked["check"]["result"]
                    if proof["check"] != "found":
                        missing.append("Check the quotation again at its current source.")
            row["anchors"] = estate_anchor_leads.discover(rec["fields"], row["sources"], row["missing"])
            if dataset in ("milestones", "transfers") and not missing:
                matching = [lead for lead in row["anchors"] if lead["dataset"] == dataset and lead["status"] == "candidate"
                            and lead["date"] == values["date"]
                            and (dataset == "transfers" or lead["kind"] == values["kind"])]
                if not matching:
                    missing.append("Check the proposed event and date together in a supporting quotation.")
            package = reader.datasets[dataset]["package"]
            handoff = ("Resolve the listed gaps and check the original before preparing an import." if missing else
                       "Check every field against the original. In a separate reviewed table include only approved rows "
                       "with the dataset fields, working row ID, source_path (source ID), locator and anchor. "
                       f"Use collator package import {package} {dataset} FILE --why REASON in this workspace. "
                       "Keep all source fences. Never bind the working table.")
            return {**{k: row[k] for k in ("id", "origin", "fingerprint", "status", "sources", "anchors")}, "schema": SCHEMA,
                    "package": package, "dataset": dataset, "fields": values, "missing": missing, "handoff": handoff}
