"""Filter each qualified physical source before joining or aggregating."""
from sqlglot import exp
from sqlglot.optimizer.scope import Scope, traverse_scope


def rewrite_sources(tree, catalog, grants):
    tables = catalog.columns
    resolved = set()
    physical = []
    for scope in traverse_scope(tree):
        for ref, source in scope.selected_sources.values():
            if not isinstance(ref, exp.Table):
                continue
            resolved.add(id(ref))
            if isinstance(source, Scope):
                if not source.is_cte:
                    raise ValueError("无法识别的表引用")
                continue
            if not isinstance(source, exp.Table) or ref.name not in grants or ref.name not in tables:
                raise ValueError("表未授权")
            physical.append(ref)
    if any(id(t) not in resolved for t in tree.find_all(exp.Table)):
        raise ValueError("无法确定表的访问范围")

    for ref in physical:
        name = ref.name
        columns = tables[name]
        rules = grants[name]
        if not rules or not columns:
            raise ValueError("没有可用权限")
        # Project only permitted columns even for an unrestricted row grant.
        source = exp.select(*(exp.column(c, quoted=True) for c in sorted(columns))).from_(
            exp.Table(this=exp.to_identifier(name, quoted=True)))
        if "all" not in rules:
            predicates = []
            for rule in rules:
                if rule.column not in columns:
                    raise ValueError("权限字段不可用")
                # Avoid MySQL numeric coercion (e.g. comparing a text region to integer zero).
                dtype = catalog.tables[name].fields[rule.column]["type"].split("(")[0].split()[0].lower()
                if dtype in {"int", "bigint", "tinyint", "smallint", "mediumint"}:
                    expected = int
                elif dtype in {"char", "varchar", "text", "enum"}:
                    expected = str
                else:
                    raise ValueError("行权限仅支持整数或文本字段")
                if any(type(value) is not expected for value in rule.values):
                    raise ValueError("权限值类型与字段不匹配")
                predicates.append(exp.column(rule.column, quoted=True).isin(*rule.values))
            source = source.where(exp.or_(*predicates))
        ref.replace(source.subquery(alias=exp.to_identifier(ref.alias_or_name, quoted=True)))
