"""Optional secondary metrics over completed synthetic scenarios."""
import argparse
from pathlib import Path

from .common import read, save
from .report import load


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("directory", type=Path)
    p.add_argument("model")
    args = p.parse_args()
    from deepeval.metrics import ToolCorrectnessMetric, TurnRelevancyMetric
    from deepeval.test_case import ConversationalTestCase, LLMTestCase, ToolCall, Turn

    directory = args.directory
    manifest, records = load(directory)
    if manifest.get("suite") != "scenarios":
        p.error("仅支持综合业务场景")
    path = directory/"deepeval.json"
    scores = read(path) if path.exists() else dict(model=args.model, turn_relevancy={}, tool_correctness={})
    if scores["model"] != args.model:
        p.error("裁判模型已变更，请更换实验目录")
    for case in read(directory/"dataset.json"):
        key = str(case["question_id"])
        turns = records[case["question_id"]]["turns"]
        conversation = []
        for index, (expected, actual) in enumerate(zip(case["turns"], turns, strict=True), 1):
            report = actual.get("report")
            if not report or not report.get("answer"):
                continue
            conversation.extend([Turn(role="user", content=actual["question"]),
                                 Turn(role="assistant", content=report["answer"])])
            turn_key = f"{key}.{index}"
            if expected["kind"] == "clarify" or turn_key in scores["tool_correctness"]:
                continue
            required = ["query_sql"] + (["charts"] if expected.get("chart") else [])
            # Evaluate presence only. Discovery tools and repeated queries are allowed.
            called = {entry["tool"] for entry in report["trace"]}
            metric = ToolCorrectnessMetric()
            sample = LLMTestCase(input=actual["question"], actual_output=report["answer"],
                                 tools_called=[ToolCall(name=t) for t in required if t in called],
                                 expected_tools=[ToolCall(name=t) for t in required])
            metric.measure(sample)
            scores["tool_correctness"][turn_key] = metric.score
            save(path, scores)
        if len(turns) > 1 and len(conversation) == 2*len(turns) and key not in scores["turn_relevancy"]:
            metric = TurnRelevancyMetric(model=args.model)
            metric.measure(ConversationalTestCase(turns=conversation))
            scores["turn_relevancy"][key] = metric.score
            save(path, scores)
    save(path, scores)


if __name__ == "__main__":
    main()
