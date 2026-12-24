"""SQLite tools and SQL output contract for the shared LangGraph Agent."""
import json
import re
import sqlite3

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from pydantic import Field

from data_agent.agent.prompts import SQLITE, load_skill
from data_agent.agent.runtime import Agent, AgentProfile
from data_agent.bird import query
from data_agent.llm.client import Turn
from data_agent.catalog.mschema import render_schema
from data_agent.tools import Tool, ToolArgs, ToolError, ToolRegistry
from .common import TracedChat, clean
from .observability import instrument
from .sqlite_plan import optimize


def table_names(db):
    return [r[0] for r in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]


def describe(db, name, selected=None, *, compact=False):
    tables = []
    available = table_names(db)
    if selected and not set(selected).issubset(available):
        raise ToolError("unknown_table", "Check names with list_tables.")
    for table in dict.fromkeys(selected or available):
        fields = {r[1]: dict(type=r[2], nullable=not r[3], primary_key=bool(r[5]))
                  for r in db.execute("SELECT * FROM pragma_table_info(?)", (table,))}
        keys = [dict(column=r[3], referenced_table=r[2], referenced_column=r[4])
                for r in db.execute("SELECT * FROM pragma_foreign_key_list(?)", (table,))]
        tables.append(dict(table=table, fields=fields, columns=list(fields), foreign_keys=keys))
    if compact and not selected and sum(len(t["fields"]) for t in tables) > 45:
        lines = ["Column index (* primary key). Request table_names for details."]
        for table in tables:
            columns = [col + ("*" if field["primary_key"] else "") for col, field in table["fields"].items()]
            lines.append(table["table"] + "(" + ", ".join(columns) + ")")
            lines.extend(f"{fk['column']} -> {fk['referenced_table']}.{fk['referenced_column']}"
                         for fk in table["foreign_keys"])
        return "\n".join(lines)
    return render_schema(name, tables)


class SchemaArgs(ToolArgs):
    table_names: list[str] | None = Field(default=None, min_length=1, description="Omit for overview.")


class TermArgs(ToolArgs):
    term: str | None = Field(default=None, min_length=1, description="Optional phrase from the question.")


class SampleArgs(ToolArgs):
    sql: str = Field(min_length=1)


class SQLiteAdapter:
    """Bound to one read-only BIRD connection. Only exposes bounded samples."""

    def __init__(self, db, name, glossary=None):
        self.db = db
        self.name = name
        self.samples = {}
        self.remaining = {"probe": 3, "verify": 1}
        self.submitted = None
        self.glossary = glossary

    def schema(self, table_names=None):
        return {"schema": describe(self.db, self.name, table_names, compact=True)}

    def lookup_term(self, term=None):
        # BIRD annotates a whole question, not individual metric aliases.
        note = self.glossary or ""
        return {"evidence": note, "available": bool(note),
                "contains_term": term.casefold() in note.casefold() if term else None}

    def sample(self, sql):
        sql = sql.strip().rstrip(";")
        if sql in self.samples:
            return self.samples[sql]
        planned = optimize(self.db, sql)
        try:
            rows = query(self.db, f"SELECT * FROM ({planned}\n) LIMIT 5", 5, ordered=True)
        except (sqlite3.Error, ValueError) as exc:
            raise ToolError("sql_rejected", str(exc)) from exc
        text = json.dumps(rows, default=str, ensure_ascii=False)
        self.samples[sql] = {"sample": text[:1500]}
        return self.samples[sql]

    def inspect(self, kind, sql):
        if not self.remaining[kind]:
            raise ToolError("budget", f"No more {kind} calls. Use available evidence.")
        self.remaining[kind] -= 1
        return self.sample(sql)

    def submit(self, sql):
        if not valid_answer(sql):
            raise ToolError("sql_rejected", "Expected one SQLite SELECT.")
        planned = optimize(self.db, sql)
        try:
            rows = query(self.db, planned, 30)
        except (sqlite3.Error, ValueError) as exc:
            raise ToolError("sql_rejected", str(exc)) from exc
        # Keep results local to the scorer. Never include them in model messages.
        self.submitted = (sql, planned, rows)
        return {"answer": sql}

    def registry(self):
        registry = ToolRegistry()
        registry.register(Tool("list_tables", "List SQLite table names.", ToolArgs,
                               lambda: {"tables": table_names(self.db)}))
        registry.register(Tool("get_schema", "Overview or selected table details.",
                               SchemaArgs, self.schema))
        registry.register(Tool("lookup_term", "Read this question's YAML evidence.",
                               TermArgs, self.lookup_term))
        registry.register(Tool("probe", "Check uncertain literals (5 rows).", SampleArgs,
                               lambda sql: self.inspect("probe", sql)))
        registry.register(Tool("verify", "Inspect intermediate rows only if needed.",
                               SampleArgs, lambda sql: self.inspect("verify", sql)))
        registry.register(Tool("submit_sql", "Execute final SELECT alone. Success finishes, errors allow repair.",
                               SampleArgs, self.submit))
        return registry


def profile():
    sections = SQLITE + ("sqlite_answer",)
    return AgentProfile(system_prompt=load_skill(sections + ("verify",)), memory=False, final_tool="submit_sql",
                        validate_answer=valid_answer, sql_final_prompt=load_skill(sections + ("sqlite_final",)))


def valid_answer(text):
    """Format gate only. SQLite's read-only authorizer still guards execution."""
    if re.search(r"<[|｜]+DSML|</?tool_call\b", text, re.I):
        return False
    try:
        statements = sqlglot.parse(text, read="sqlite")
    except (SqlglotError, RecursionError, ValueError):
        return False
    return len(statements) == 1 and isinstance(statements[0], exp.Query)


class SQLiteChat(TracedChat):
    """Keep tool observations on the issuing turn for the diagnostic agent."""

    def __init__(self, meter, adapter):
        super().__init__(meter, record_messages=False)
        self.adapter = adapter

    def chat(self, messages, tools):
        if self.meter.calls:
            replies = []
            for message in reversed(messages):
                if message["role"] != "tool":
                    break
                replies.append(message["content"])
            if replies:
                self.meter.calls[-1]["observations"] = replies[::-1]
        turn = super().chat(messages, [t for t in tools if self.adapter.remaining.get(t["function"]["name"], 1)])
        if turn.tool_calls:
            return turn
        sql = clean(turn.content)
        if not valid_answer(sql):
            self.meter.calls[-1]["invalid_sql_output"] = True

        return Turn(content=sql)


def predict(meter, db, name, question, *, glossary=None):
    adapter = SQLiteAdapter(db, name, glossary)
    return run_agent(meter, adapter, question)


def run_agent(meter, adapter, question):
    agent = Agent(SQLiteChat(meter, adapter), instrument(adapter.registry()),
                  profile=profile())
    answer = agent.run(question)
    if adapter.submitted is not None:
        meter.calls[-1]["observations"] = ['{"ok":true,"submitted":true}']
    return answer
