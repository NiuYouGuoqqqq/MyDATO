"""Conservative SQLite semi-join rewrite for unindexed positive EXISTS filters."""
import re
import sqlite3

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from data_agent.bird import query


def _scans(db, sql):
    plan = query(db, "EXPLAIN QUERY PLAN " + sql, 1, ordered=True)
    correlated = {row[0] for row in plan if row[3].startswith("CORRELATED SCALAR SUBQUERY")}
    return [row[3].split()[1].lower() for row in plan
            if row[1] in correlated and row[3].startswith("SCAN ") and " USING " not in row[3]]


def _conjuncts(condition):
    if isinstance(condition, exp.And):
        yield from _conjuncts(condition.left)
        yield from _conjuncts(condition.right)
    else:
        yield condition


def _membership(inner, outer, scans):
    # NULL and FALSE both reject a row here. This is NOT valid under NOT or
    # in projections. The caller only supplies positive top-level conjuncts.
    if not isinstance(inner, exp.Select) or any(
        value for name, value in inner.args.items() if name not in {"expressions", "from_", "where"}
    ):
        return None
    if len(inner.selects) != 1 or not isinstance(inner.selects[0], (exp.Literal, exp.Star)):
        return None
    if not inner.args.get("from_") or not inner.args.get("where"):
        return None
    table = inner.args["from_"].this
    alias = table.alias_or_name.lower()
    if alias not in scans or alias in outer:
        return None
    key = None
    filters = []
    for term in _conjuncts(inner.args["where"].this):
        if not isinstance(term, exp.EQ) or not isinstance(term.left, exp.Column):
            return None
        left, right = term.left, term.right
        if isinstance(right, exp.Literal) and left.table.lower() == alias:
            filters.append(term.copy())
            continue
        if key or not isinstance(right, exp.Column):
            return None
        if right.table.lower() == alias:
            left, right = right, left
        if left.table.lower() != alias or right.table.lower() not in outer:
            return None
        key = left, right
    if not key:
        return None
    local, remote = key
    subquery = exp.select(local.copy()).from_(table.copy())
    if filters:
        subquery = subquery.where(*filters)
    return remote.copy().isin(query=subquery)


def optimize(db, sql):
    """Return the original text whenever scope, semantics or plan are uncertain."""
    if not re.search(r"\bEXISTS\s*\(", sql, re.I):
        return sql
    try:
        tree = sqlglot.parse_one(sql, read="sqlite")
        if not isinstance(tree, exp.Select) or not tree.args.get("where") or not tree.args.get("from_"):
            return sql
        if tree.find(exp.CTE, exp.Collate, exp.Window, exp.Limit, exp.Offset, exp.Subquery):
            return sql
        if tree.find(exp.Div, exp.Cast, exp.Group, exp.Having, exp.Parameter, exp.Placeholder):
            return sql
        if any(not isinstance(f, (exp.Count, exp.Exists, exp.And, exp.Or))
               for f in tree.find_all(exp.Func)):
            return sql
        sources = [tree.args["from_"].this, *[j.this for j in tree.args.get("joins", [])]]
        tables = list(tree.find_all(exp.Table))
        if any(t.db or t.catalog or not isinstance(t.this, exp.Identifier) for t in tables):
            return sql
        outer = {t.alias_or_name.lower() for t in sources}
        if len(outer) != len(sources):
            return sql
        scans = _scans(db, sql)
        if not scans:
            return sql
        # Swapping operands can change precedence for collated text.
        plain = {name.lower() for name, ddl in db.execute(
            "SELECT name,sql FROM sqlite_master WHERE type='table'")
            if ddl and not re.search(r"\b(COLLATE|VIRTUAL)\b", ddl, re.I)}
        if any(t.name.lower() not in plain for t in tables):
            return sql
        where = tree.args["where"].this
        changed = False
        for term in list(_conjuncts(where)):
            if isinstance(term, exp.Exists):
                replacement = _membership(term.this, outer, scans)
                if replacement is not None:
                    term.replace(replacement)
                    changed = True
        if changed:
            candidate = tree.sql(dialect="sqlite")
            if len(_scans(db, candidate)) < len(scans):
                return candidate
    except (sqlite3.Error, SqlglotError, KeyError, ValueError, RecursionError):
        pass
    return sql
