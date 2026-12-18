"""Package bindings live in the change log. Their rows always come from the current native tables."""
from __future__ import annotations

import csv
import io
from collections.abc import Mapping
from contextlib import nullcontext
from pathlib import Path

from . import CollatorError, owned, packages, posting_dates, records, sources, store, tables
from .locators import SOURCE_ID_RE
from .rules import assistant_mode
from .workspace import now_utc, open_workspace


def _definition(ws, package, dataset):
    manifest = packages.get(ws, package)
    datasets = packages.capabilities(manifest).get("datasets", {})
    if not isinstance(dataset, str) or not tables.NAME_RE.fullmatch(dataset) or dataset not in datasets:
        raise CollatorError(f"Package {package!r} has no dataset {dataset!r}.")
    return manifest, datasets[dataset]["fields"]


def _name(table):
    if not isinstance(table, str) or not tables.NAME_RE.fullmatch(table):
        raise CollatorError("Give a table name starting with a lowercase letter, using lowercase letters, digits, _ or -.")
    return table


def _bindings(ws, package, dataset):
    prefix = f"package-table:{package}:{dataset}:"
    return {e["table"]: e for e in store.history_entries(ws, prefix, prefix=True) if e["op"] == "package_table"}


def _columns(path):
    """Keep duplicate CSV headers: a dict of row values has already lost the distinction."""
    suffix = path.suffix.lower()
    try:
        if suffix in (".csv", ".tsv"):
            text = tables._decode(path.read_bytes())
            reader = csv.reader(io.StringIO(text, newline=""),
                                dialect="excel-tab" if suffix == ".tsv" else "excel", strict=True)
            header = next(reader, [])
            has_data = False
            for row in reader:
                if row:
                    has_data = True
            if has_data:
                return header
        else:
            rows = tables.read_rows(path)
            if rows:
                return list(dict.fromkeys(k for row in rows for k in row))
    except (OSError, ValueError, csv.Error, AttributeError) as e:
        raise CollatorError("Could not read the table's columns and rows.") from e
    raise CollatorError("The table has no data rows.")


def _choices(fields, columns, mapping, constants, *, postings=False):
    for options in (mapping, constants):
        if options is not None and not isinstance(options, Mapping):
            raise CollatorError("Give column mappings and constants by dataset field name.")
        for key, value in (options or {}).items():
            if key not in fields:
                raise CollatorError(f"Unknown dataset field {key!r}.")
            if not isinstance(value, str) or not value.strip():
                raise CollatorError(f"Give a nonempty column name or constant for {key!r}.")
    mapping, constants = mapping or {}, dict(constants or {})
    selected = {}
    for key, spec in fields.items():
        if key in constants:
            if key in mapping:
                raise CollatorError(f"Choose either a column or a constant for {key!r}.")
            continue
        if key in mapping:
            matches = [c for c in columns if c == mapping[key]]
            if not matches:
                raise CollatorError(f"The mapped column for {key!r} is not a physical header of the table.")
        else:
            aliases = {s.strip().casefold() for s in (key, *spec.get("aliases", []))}
            if postings and key == "date":
                available = [c for c in columns if c not in mapping.values()]
                matches = posting_dates.primary_headers(available, aliases)
            else:
                matches = [c for c in columns if c.strip().casefold() in aliases]
        if len(matches) > 1:
            raise CollatorError(f"Ambiguous headers for {key!r}. Map it to one distinct physical header.")
        if matches:
            if matches[0] in selected.values():
                raise CollatorError(f"The column for {key!r} is also mapped to another field.")
            selected[key] = matches[0]
        elif spec.get("required"):
            raise CollatorError(f"Missing required field {key!r}: give a column mapping or a constant.")
    if not selected and not constants:
        raise CollatorError("No fields of this dataset match the table. Give column mappings or constants.")
    return selected, constants


def _interpretation(spec):
    # Aliases are used only when binding. The type, date format, and any future interpretation
    # settings matter when a report reads the raw string.
    return {k: v for k, v in {"type": "text", **spec}.items() if k not in ("aliases", "description", "required")}


def _check_version(ws, manifest, dataset, fields, binding, versions):
    version = binding["version"]
    if version == manifest["version"]:
        return
    if version not in versions:
        old = packages.get(ws, manifest["id"], version)
        versions[version] = packages.capabilities(old)["datasets"][dataset]["fields"]
    supplied = binding["mapping"].keys() | binding["constants"].keys()
    if (any(k not in fields or _interpretation(fields[k]) != _interpretation(versions[version][k]) for k in supplied)
            or any(spec.get("required") and k not in supplied for k, spec in fields.items())):
        raise CollatorError("The installed version changes fields used by a bound table. Bind the table again.")


def _plan(ws, manifest, dataset, fields, table, sha, columns, bindings, mapping, constants, *, importing, fences=()):
    prior = bindings.get(table)
    if any(b["sha256"] == sha and b["table"] != table for b in bindings.values()):
        raise CollatorError("These source bytes are already bound to this dataset through another table.")
    # An older package version or a previous intake may already have promised stronger protection.
    labels = packages.intake_fences(ws, manifest, [*(prior or {}).get("fences", ()), *fences])
    if importing and prior:
        if sha != prior["sha256"]:
            raise CollatorError("This binding belongs to another source. Bind the current table explicitly.")
        _check_version(ws, manifest, dataset, fields, prior, {})
        # A retry can omit choices made the first time. Only an explicit bind replaces them.
        for options, saved in ((mapping, prior["mapping"]), (constants, prior["constants"])):
            if options is not None and (not isinstance(options, Mapping)
                                        or any(k not in saved or saved[k] != v for k, v in options.items())):
                raise CollatorError("These bytes were bound with different field choices. Use bind to change them.")
        selected, values, version = prior["mapping"], prior["constants"], prior["version"]
    else:
        selected, values = _choices(fields, columns, mapping, constants,
                                    postings=(manifest["id"], dataset) == ("accounting", "transactions"))
        version = manifest["version"]
    package = manifest["id"]
    return {"op": "package_table", "record": f"package-table:{package}:{dataset}:{table}",
            "package": package, "version": version, "dataset": dataset, "table": table,
            "source": "src-" + sha[:12], "sha256": sha, "fences": labels,
            "mapping": selected, "constants": values}


def _table_hidden(ws, manifest, binding, boundaries, metas):
    if not boundaries:
        return False
    sid = binding["source"]
    if sid not in metas:
        metas[sid] = sources.load_meta(ws, sid)
    labels = packages.intake_fences(ws, manifest, binding["fences"]) + metas[sid]["fences"]
    return any(ws.profile.keeps_out(labels, b) for b in boundaries)


def _binding_hidden_from_ai(ws, con, manifest, binding, metas):
    if _table_hidden(ws, manifest, binding, ("ai",), metas):
        return True
    entry = store._table_entry(con, ws, binding["table"])
    if entry is None:
        return False
    rows = store.table_rows(ws, binding["table"], con)
    return not any(visible for _, visible in _live_rows(ws, con, entry, rows, ("ai",), metas))


def _save(ws, manifest, plan, previous, why):
    if previous is None or any(previous.get(k) != v for k, v in plan.items()):
        records._append(ws, {**plan, "why": why, "by": records.who(), "at": now_utc()})
    result = {k: plan[k] for k in ("package", "version", "dataset", "table", "source")}
    if assistant_mode():
        metas = {}
        with owned._connection(ws) as con:
            if _binding_hidden_from_ai(ws, con, manifest, plan, metas):
                result.update(table=None, source=None)
    return result


def bind(ws, package, dataset, table, *, mapping=None, constants=None, fences=(), why):
    """Bind a current table. Any requested fences apply to the package view; the native table is unchanged."""
    table, why = _name(table), records._why(why)
    with ws.writing():
        ws = open_workspace(ws.root)
        manifest, fields = _definition(ws, package, dataset)
        if assistant_mode():
            with owned._connection(ws) as con:
                entry = store._table_entry(con, ws, table)
            if entry is None or ws.profile.keeps_out(sources.load_meta(ws, entry["source"])["fences"], "ai"):
                raise CollatorError(f"Table {table!r} is not available here.")
        else:
            entry = owned._table_entry(ws, table)
        if entry["schema"].get("as_relationships"):
            raise CollatorError("This table contains relationships rather than rows.")
        bindings = _bindings(ws, package, dataset)
        plan = _plan(ws, manifest, dataset, fields, table, entry["sha256"], _columns(owned._original(ws, entry)),
                     bindings, mapping, constants, importing=False, fences=fences)
        return _save(ws, manifest, plan, bindings.get(table), why)


def _target(ws, sha, meta, requested, default, bindings):
    """Reuse the current table for these exact bytes. A source's old table name may now name another file."""
    with owned._connection(ws) as con:
        bound = next((b["table"] for b in bindings.values() if b["sha256"] == sha), None)
        table = requested or bound
        if meta and not bound:
            matches = [name for name in store.table_names(con) if store._table_entry(con, ws, name)["sha256"] == sha]
            if not table and len(matches) == 1:
                table = matches[0]
            if matches and table not in matches:
                raise CollatorError("These bytes already have a current table. Bind the intended existing table by name.")
        table = table or default
        entry = store._table_entry(con, ws, table)
    if entry and entry["sha256"] != sha:
        raise CollatorError("That table name belongs to another source. Choose a new table name.")
    if table in ws.profile.record_types or (entry and entry["schema"].get("as_relationships")):
        raise CollatorError("Choose a table of rows, distinct from this profile's record types.")
    return table, entry


def import_table(ws, package, dataset, path, *, table=None, mapping=None, constants=None, fences=(), why):
    """Take in one file and bind its native table. A retry reuses the source, table, and choices."""
    why = records._why(why)
    if table is not None:
        _name(table)
    path = Path(path).expanduser()
    with ws.writing():
        # Only this handle uses the outer writer's lock; other commands and threads still acquire their own.
        ws = open_workspace(ws.root)
        ws.writing = nullcontext
        manifest, fields = _definition(ws, package, dataset)
        if path.is_symlink() or not path.is_file() or ws.contains(path):
            raise CollatorError("Give a regular table file outside the workspace, not a directory or a symbolic link.")
        if path.suffix.lower() not in (".csv", ".tsv", ".json", ".jsonl", ".ndjson"):
            raise CollatorError("Give a CSV, TSV, JSON, or JSON Lines table file.")
        sha = sources.sha256_file(path)
        sid = "src-" + sha[:12]
        meta = sources.load_meta(ws, sid) if (ws.sources_dir / sid / "meta.json").exists() else None
        if meta and meta["sha256"] != sha:
            raise CollatorError("Different source bytes share the same short source ID.")
        bindings = _bindings(ws, package, dataset)
        default_table = f"{package}_{dataset}_{sha[:12]}"
        if assistant_mode():
            metas = {sid: meta} if meta else {}
            blocked = bool(meta and ws.profile.keeps_out(meta["fences"], "ai"))
            if not blocked:
                check_names = [table] if table is not None else [default_table]
                with owned._connection(ws) as con:
                    for b in bindings.values():
                        if b["sha256"] == sha and _binding_hidden_from_ai(ws, con, manifest, b, metas):
                            blocked = True
                            break
                    if not blocked:
                        for name in check_names:
                            prior_binding = bindings.get(name)
                            if prior_binding and _binding_hidden_from_ai(ws, con, manifest, prior_binding, metas):
                                blocked = True
                                break
                            existing = store._table_entry(con, ws, name)
                            if existing:
                                esid = existing["source"]
                                if esid not in metas:
                                    metas[esid] = sources.load_meta(ws, esid)
                                if ws.profile.keeps_out(metas[esid]["fences"], "ai"):
                                    blocked = True
                                    break
            if blocked:
                raise CollatorError("This table or binding is not available in assistant mode.")
        table, entry = _target(ws, sha, meta, table, default_table, bindings)
        source_entry = {"source": sid, "record": "table:" + table}
        columns = _columns(owned._original(ws, source_entry) if meta else path)
        plan = _plan(ws, manifest, dataset, fields, table, sha, columns, bindings, mapping, constants,
                     importing=True, fences=fences)
        labels = plan["fences"]
        if not meta:
            result = sources.add_paths(ws, [path], fences=labels, note=f"the table {table}")
            taken = result.added + result.already
            if not taken or taken[0]["sha256"] != sha:
                raise CollatorError("The file changed during intake. Check it and import it again.")
            meta = taken[0]
            if _columns(owned._original(ws, source_entry)) != columns:
                raise CollatorError("The headers changed during intake. Check them and import the file again.")
        if not set(labels).issubset(meta["fences"]):
            sources.set_fences(ws, sid, add=labels, why=why)
        if entry is None:
            tables.add_table(ws, path, name=table, source_id=sid, why=why, fences=labels)
        return _save(ws, manifest, plan, bindings.get(table), why)


def _associated_items(con, table, schema):
    """The row's direct evidence, described items, inputs, and declared column links."""
    types = {"describes", "rests_on", "derived_from", "references"}
    for group in ("links", "list_links"):
        types.update(link["type"] for link in schema.get(group, ()))
    related = {}
    for rid, dst, kind in con.execute("select src, dst, type from rels where src >= ? and src < ? and state = 'live'",
                                      (table + "/", table + "0")):
        if kind in types:
            related.setdefault(rid, set()).add(dst.split("#", 1)[0])
    return related


def _item_hidden(ws, con, item, boundaries, metas):
    if SOURCE_ID_RE.fullmatch(item):
        if item not in metas:
            metas[item] = sources.load_meta(ws, item)
        return any(ws.profile.keeps_out(metas[item]["fences"], b) for b in boundaries)
    rec = store._load_record(con, ws, item)
    return rec is not None and any(records.kept_out(ws, rec, b, metas) for b in boundaries)


def _path_suffixes(name):
    # Native table references can use a path relative to the table, or just a file name.
    parts = Path(name).parts[-6:]
    return ["/".join(parts[i:]).casefold() for i in range(len(parts))]


def _registered_names(ws):
    """Include known aliases even if the external copy is gone. Equally specific matches may have different fences."""
    names = {}
    for meta in sources.list_sources(ws):
        paths = [meta.get("came_from"), *meta.get("also_from", []), meta["original_name"], *meta.get("also_named", [])]
        for path in paths:
            if path:
                for name in _path_suffixes(path):
                    names.setdefault(name, set()).add(meta["id"])
    return names


def _live_rows(ws, con, entry, rows, boundaries, metas):
    """Current native rows and their visibility, before any projection or grouping."""
    table = entry["record"][len("table:"):]
    related = _associated_items(con, table, entry["schema"]) if boundaries else {}
    hidden = {}
    paths = [s["source"] for s in entry["schema"].get("rests_on", [])]
    if entry["schema"].get("describes"):
        paths.append(entry["schema"]["describes"])
    finder = None
    for rec in rows:
        if rec["retired"]:
            continue
        if not boundaries:
            yield rec, True
            continue
        if any(records.kept_out(ws, rec, b, metas) for b in boundaries):
            yield rec, False
            continue
        associated = related.get(rec["id"], set())
        # Index-fenced rows need not have relationships in the store; use the recorded target too.
        described = rec.get("describes")
        if "describes" not in rec and rec.get("origin"):
            described = entry.get("describes", {}).get(str(rec["row"]))
        if described:
            associated.add(described)
        for col in paths:
            for name in tables.PLUS.split(rec["fields"].get(col, "")):
                if not name.strip():
                    continue
                if finder is None:
                    finder = tables.SourceFinder(ws) if "evidence" in boundaries else tables.finder_for(ws, entry)
                    registered = _registered_names(ws)
                path = name.partition("#")[0].partition(" @")[0].strip().strip("/")
                if path in finder.ids:
                    associated.add(path)
                    continue
                for suffix in _path_suffixes(path):
                    if suffix in registered:
                        associated.update(registered[suffix])
                        break
                if "evidence" in boundaries:
                    associated.update(finder.candidates(path))
                else:
                    sid = finder.find(name)  # an external copy can also identify a source by its bytes
                    if sid:
                        associated.add(sid)
        for item in associated:
            if item not in hidden:
                hidden[item] = _item_hidden(ws, con, item, boundaries, metas)
        yield rec, not any(hidden[item] for item in associated)


def _check_original_count(entry, count):
    if count != entry["rows"]:
        raise CollatorError("A bound table does not represent every original row exactly once. Register it again "
                            "with a unique, nonempty key for each row or use row numbers, then bind it again.")


def read_rows(ws, package, dataset, *, for_export=False, boundary=None, for_evidence=False, transaction_dates=False,
              since=None, until=None):
    """Project visible, live rows. Date bounds scope withheld coverage only; query still filters the visible rows.

    Never writes to the workspace or lists tables known only from withheld rows. A withheld row whose date is
    missing, invalid, or cannot be told apart stays in every bounded selection's coverage.
    """
    if boundary not in (None, "ai", "local"):
        raise CollatorError("The dataset read boundary must be ai or local.")
    boundaries = {boundary} if boundary else set()
    if assistant_mode():
        boundaries.add("ai")
    if for_export:
        boundaries.add("export")
    if for_evidence:
        boundaries.add("evidence")
    ws = open_workspace(ws.root)
    manifest, fields = _definition(ws, package, dataset)
    date_key = packages.capabilities(manifest)["datasets"][dataset].get("date")
    date_scoped = since is not None or until is not None
    if date_scoped:
        from . import package_reports

        since, until = package_reports._bounds(date_key, since, until)
        date_style = fields[date_key].get("format", "iso")

    def in_withheld_scope(rec, binding):
        if not date_scoped or rec.get("misfit"):
            return True
        if date_key in binding["constants"]:
            raw = binding["constants"][date_key]
        else:
            raw = rec["fields"].get(binding["mapping"].get(date_key))
        day = package_reports._day(raw, date_style)
        return day is None or not ((since and day < since) or (until and day > until))

    bindings = _bindings(ws, package, dataset)
    rows, visible_tables, withheld = [], [], 0
    withheld_binding = False
    metas, versions = {}, {}
    with owned._connection(ws) as con:
        for table, binding in sorted(bindings.items()):
            entry = store._table_entry(con, ws, table)
            if not entry or entry["sha256"] != binding["sha256"] or entry["schema"].get("as_relationships"):
                raise CollatorError("A bound table was replaced. Bind the current table explicitly before reading this dataset.")
            from .sources import load_meta, verified_original

            original = verified_original(ws, load_meta(ws, entry["source"]))
            hidden = _table_hidden(ws, manifest, binding, boundaries, metas)
            withheld_binding |= hidden and not date_scoped
            if hidden and owned.own_entry(ws, table, con) is None:
                # Only owned tables can add rows. Every native address here stands for an original.
                originals, live = con.execute("select count(*), count(case when retired = 0 then 1 end) "
                                              "from rows where tbl = ?", (table,)).fetchone()
                _check_original_count(entry, originals)
                if date_scoped:
                    native = store.table_rows(ws, table, con)
                    live = sum(not rec["retired"] and in_withheld_scope(rec, binding) for rec in native)
                    withheld_binding |= bool(live)
                withheld += live
                continue
            native = store.table_rows(ws, table, con)
            _check_original_count(entry, sum(bool(rec.get("origin")) for rec in native))
            if hidden:
                live = sum(not rec["retired"] and in_withheld_scope(rec, binding) for rec in native)
                withheld += live
                withheld_binding |= date_scoped and bool(live)
                continue
            first = True
            read_day = None
            for rec, visible in _live_rows(ws, con, entry, native, boundaries, metas):
                if not visible:
                    withheld += in_withheld_scope(rec, binding)
                    continue
                if first:
                    _check_version(ws, manifest, dataset, fields, binding, versions)
                    if transaction_dates and (package, dataset) == ("accounting", "transactions"):
                        read_day = posting_dates.reader(_columns(original), binding, original, fields["date"].get("format", "iso"))
                    visible_tables.append(table)
                    first = False
                values = {k: rec["fields"].get(binding["mapping"].get(k)) for k in fields}
                values.update(binding["constants"])
                row = {"id": rec["id"], "table": table, "source": entry["source"], "origin": rec.get("origin"), "fields": values}
                if read_day:
                    detail = read_day(rec)
                    if detail:
                        row["transaction_date_detail"] = detail
                if rec.get("references"):
                    row["references"] = rec["references"]
                if rec.get("misfit"):
                    row["misfit"] = rec["misfit"]
                rows.append(row)
    result = {"package": packages.reference(manifest), "rows": rows, "withheld": withheld, "tables": visible_tables}
    if for_evidence:
        result["withheld_binding"] = withheld_binding
    return result
