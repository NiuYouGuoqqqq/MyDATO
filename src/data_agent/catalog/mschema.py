"""Render catalog descriptions without fetching sample rows."""


def render_schema(database, tables):
    lines = [f"【DB_ID】 {database}", "【Schema】"]
    relations = []
    for table in tables:
        name = table["table"]
        lines.append(f"# Table: {name}, {table.get('comment', '')}".rstrip(", "))
        lines.append("[")
        for column in table["columns"]:
            field = table.get("fields", {}).get(column, {})
            parts = [f"({column}:{field.get('type', 'UNKNOWN')})"]
            if field.get("primary_key"):
                parts.append("Primary Key")
            if field.get("nullable") is False:
                parts.append("NOT NULL")
            if field.get("comment"):
                parts.append(field["comment"])
            lines.append("  (" + ", ".join(parts) + ")")
        lines.append("]")
        for fk in table.get("foreign_keys", []):
            relations.append(f"{name}.{fk['column']} = {fk['referenced_table']}.{fk['referenced_column']}")
    return "\n".join([*lines, "【Foreign keys】", *relations])
