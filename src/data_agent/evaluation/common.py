"""Per-case journals, with atomic completion and configuration checks."""
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError

from data_agent.llm.client import ModelError, Turn
from .observability import client, observe, run_case


def clean(text):
    return re.sub(r"^\x60{3}(?:sqlite|sql)?\s*|\s*\x60{3}$", "", (text or "").strip(), flags=re.I).strip()


def save(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix("." + uuid4().hex)
    with tmp.open("x") as f:
        os.fchmod(f.fileno(), 0o600)
        json.dump(value, f, ensure_ascii=False, indent=2, default=str)
    tmp.replace(path)


def read(path):
    return json.loads(Path(path).read_text())


def batch(out, manifest, cases, run, workers):
    meta = out / "manifest.json"
    if meta.exists() and read(meta) != manifest:
        raise ValueError("实验配置不同，请更换输出目录")
    save(meta, manifest)
    def one(case):
        path = out / "cases" / f"{case['question_id']}.json"
        if not path.exists():
            start = time.monotonic()
            item = run_case(out, case, run)
            item.update(question_id=case["question_id"], elapsed_ms=round(1000*(time.monotonic()-start)))
            save(path, item)
        return read(path)
    sdk = client()
    results = {}
    with ExitStack() as stack:
        if sdk is not None:
            stack.callback(sdk.flush)
        pool = stack.enter_context(ThreadPoolExecutor(max_workers=workers))
        futures = [pool.submit(one, c) for c in cases]
        try:
            for f in as_completed(futures):
                record = f.result()
                results[record["question_id"]] = record
                print(len(results), record["question_id"], record["status"], flush=True)
        except BaseException:
            for f in futures:
                f.cancel()
            raise
    return [results[c["question_id"]] for c in cases]


class Meter:
    def __init__(self, client, model):
        self.client, self.model = client, model
        self.calls = []

    def ask(self, messages, **options):
        with observe("model" if "response_format" not in options else "judge",
                     "generation", model=self.model) as span:
            response = self.client.chat.completions.create(model=self.model, messages=messages,
                                                           temperature=0, **options)
            if span is not None and response.usage:
                span.update(usage_details={"input": response.usage.prompt_tokens,
                                           "output": response.usage.completion_tokens,
                                           "total": response.usage.total_tokens})
        msg = response.choices[0].message
        self.calls.append(dict(output=msg.content, tokens=response.usage.total_tokens if response.usage else None,
                               tools=[t.model_dump() for t in msg.tool_calls or []]))
        return msg

    def stats(self):
        counts = [c["tokens"] for c in self.calls]
        return dict(llm_calls=len(counts), tokens=sum(counts) if None not in counts else None)


class TracedChat:
    """Use the same Turn protocol and usage meter for both evaluation backends."""

    def __init__(self, meter, *, record_messages=True):
        self.meter = meter
        self.record_messages = record_messages

    def chat(self, messages, tools):
        options = dict(tools=tools, tool_choice="auto") if tools else {}
        response = self.meter.ask(messages, **options)
        if self.record_messages:
            self.meter.calls[-1]["messages"] = messages.copy()
        try:
            calls = [dict(id=call.id, function=dict(name=call.model_dump()["function"]["name"],
                                                    arguments=call.function.arguments))
                     for call in response.tool_calls or []]
            return Turn(content=response.content, tool_calls=calls)
        except (AttributeError, KeyError, ValidationError) as exc:
            raise ModelError("模型工具调用格式无效") from exc
