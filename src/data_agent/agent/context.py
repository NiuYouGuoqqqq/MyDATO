"""Compact the model's view only. Graph messages and evidence stay lossless."""
import json


def model_messages(messages):
    view = messages.copy()
    # The most recent batch is still needed for immediate decisions.
    end = len(view)
    while end and view[end - 1]["role"] == "tool":
        end -= 1
    seen = {}
    for i in range(len(view) - 1, -1, -1):
        message = view[i]
        if message["role"] != "tool":
            continue
        raw = message["content"]
        newer = seen.setdefault(raw, message["tool_call_id"])
        if i >= end:
            continue
        result = json.loads(raw)
        if not result.get("ok"):
            continue
        data = result.get("data", {})
        if newer != message["tool_call_id"] and len(raw) > 200:
            result = {"ok": True, "same_result_as": newer}
        elif isinstance(data, dict):
            rows = data.get("rows")
            columns = data.get("columns")
            keys = set(columns) if isinstance(columns, list) and all(isinstance(c, str) for c in columns) else set()
            if rows and keys and all(isinstance(row, dict) and row.keys() == keys for row in rows):
                # Column names once, all values in the original order, including NULL.
                data["rows"] = [[row[col] for col in columns] for row in rows]
            if data.get("submitted_sql") and data["submitted_sql"] == data.get("executed_sql"):
                del data["submitted_sql"]
        text = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
        if len(text) < len(raw):
            view[i] = {**message, "content": text}
    return view
