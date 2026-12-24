"""Opt-in metadata-only traces for isolated evaluation workers."""
from contextlib import contextmanager
from functools import lru_cache
import os


@lru_cache
def client():
    if os.getenv("DATA_AGENT_EVAL_TRACE") != "1":
        return None
    from langfuse import Langfuse
    if not all(os.getenv(k) for k in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_BASE_URL")):
        raise ValueError("请设置 Langfuse 地址及公私钥")
    return Langfuse(host=os.environ["LANGFUSE_BASE_URL"])


@contextmanager
def observe(name, kind="span", **options):
    sdk = client()
    if sdk is None:
        yield None
        return
    # Exit the SDK context before re-raising. Exception messages may contain SQL.
    error = None
    with sdk.start_as_current_observation(name=name, as_type=kind, **options) as span:
        try:
            yield span
        except Exception as exc:
            error = exc
            span.update(level="ERROR", status_message=type(exc).__name__)
    if error is not None:
        raise error


def run_case(out, case, run):
    sdk = client()
    if sdk is None:
        return run(case)
    meta = dict(experiment=out.parent.name, suite=out.name, question_id=str(case["question_id"]))
    with observe("evaluation." + out.name, metadata=meta) as span:
        row = run(case)
        trace_id = sdk.get_current_trace_id()
        if not trace_id:
            raise RuntimeError("Langfuse 未生成 Trace ID，请检查配置")
        row["langfuse_trace_id"] = trace_id
        span.update(output={"status": row["status"]})
        def score(name, value):
            sdk.create_score(trace_id=trace_id, name=name, value=float(value), data_type="NUMERIC")
        score("ex" if "db_id" in row else "passed", row["status"] in ("correct", "passed"))
        for index, turn in enumerate(row.get("turns", [row]), 1):
            prefix = f"turn_{index}." if "turns" in row else ""
            for key in ("score", "rule_pass"):
                if key in turn:
                    score(prefix + key, turn[key])
            for key, value in turn.get("scores", {}).items():
                if isinstance(value, (float, int)):
                    score(prefix + key, value)
        return row


class TracedRegistry:
    def __init__(self, registry):
        self.registry = registry

    def __getattr__(self, name):
        return getattr(self.registry, name)

    def execute_call(self, call_id, name, arguments):
        import json
        known = {s["function"]["name"] for s in self.registry.schemas()}
        with observe(name if name in known else "unknown_tool") as span:
            result = self.registry.execute_call(call_id, name, arguments)
            if span is not None:
                span.update(output={"ok": json.loads(result["content"])["ok"]})
            return result


def instrument(registry):
    return TracedRegistry(registry) if client() is not None else registry
