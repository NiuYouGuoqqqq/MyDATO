"""Build a bounded probe for one authorized column, never accept raw SQL."""
from sqlglot import exp

from .sql_guard import SQLValidationError


def probe_sql(table, column, keyword, columns):
    if column not in columns.get(table, ()):
        raise SQLValidationError("表或字段不可用，请检查授权结构")
    # LIKE wildcards and dialect-dependent escapes must not broaden the search.
    if not keyword.strip() or any(c in keyword for c in "%_\\\x00"):
        raise SQLValidationError("探查词不能为空或含通配符、反斜杠、空字符")
    field = exp.column(column, quoted=True)
    pattern = exp.Literal.string(f"%{keyword}%")
    condition = exp.Lower(this=field.copy()).like(exp.Lower(this=pattern))
    return (exp.select(field.as_("candidate", quoted=True)).distinct()
            .from_(exp.Table(this=exp.to_identifier(table, quoted=True)))
            .where(condition).order_by("candidate").limit(10).sql(dialect="mysql"))


def candidates(result):
    values = [row["candidate"] for row in result["rows"]]
    if result["truncated"] or len(values) > 1:
        status = "ambiguous"
    elif values:
        status = "unique"
    else:
        status = "no_match"
    return {"values": values, "status": status, "truncated": result["truncated"]}
