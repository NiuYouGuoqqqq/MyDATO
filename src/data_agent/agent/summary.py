"""Bounded extractive summaries, produced locally without another model call."""
import re


def excerpt(text: str, limit: int) -> str:
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return text[:limit - 1] + "…"


def roll_summary(previous: str, evicted: list[dict], budget: int = 1600) -> str:
    """Keep the initial objective and recent evidence from evicted exchanges."""
    entries = previous.splitlines()
    for index in range(0, len(evicted), 2):
        question = excerpt(evicted[index]["content"], 140)
        answer = excerpt(evicted[index + 1]["content"], 180)
        entries.append(f"问：{question} 答：{answer}")
    while len(entries) > 1 and len("\n".join(entries)) > budget:
        entries.pop(1)
    return "\n".join(entries)[:budget]
