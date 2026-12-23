"""Per-case journals, with atomic completion and configuration checks."""
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from uuid import uuid4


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
            item = run(case)
            item.update(question_id=case["question_id"], elapsed_ms=round(1000*(time.monotonic()-start)))
            save(path, item)
        return read(path)
    results = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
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
        response = self.client.chat.completions.create(model=self.model, messages=messages,
                                                       temperature=0, **options)
        msg = response.choices[0].message
        self.calls.append(dict(output=msg.content, tokens=response.usage.total_tokens if response.usage else None,
                               tools=[t.model_dump() for t in msg.tool_calls or []]))
        return msg

    def stats(self):
        counts = [c["tokens"] for c in self.calls]
        return dict(llm_calls=len(counts), tokens=sum(counts) if None not in counts else None)
