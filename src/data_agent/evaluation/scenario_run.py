"""Run independently scored turns in isolated in-memory Agent sessions."""
from collections import Counter
from decimal import Decimal, InvalidOperation
import json
from time import perf_counter
from uuid import uuid4

from data_agent.agent.runtime import Agent, AgentError
from data_agent.llm.client import ModelError
from data_agent.query.executor import execute_sql
from data_agent.tools import build_registry
from .observability import instrument
from .common import Meter, TracedChat
from .scenarios import oracle

SCENARIO_RUBRIC = """
按当前轮的要求评分。历史用于理解追问，当前轮事实以本轮标准为准。
百分比允许 0.1 个百分点的舍入，金额允许 0.01 元的舍入，计数必须精确。
growth_pct 为 null 表示基数为零或无记录，无法计算增长率。
澄清轮应请求缺失信息，不能给猜测的业务结果，不要求提供数值。
归因按地区金额差评价，禁止将描述性拆分当作已经证实的因果。
"""


def prepare(cases, db):
    cache = {}
    for case in cases:
        for turn in case["turns"]:
            for sql in turn["sql"]:
                if sql not in cache:
                    result = execute_sql(sql, db)
                    if result.truncated:
                        raise ValueError("业务评测标准结果被截断")
                    cache[sql] = result.rows
            options = {k: v for k, v in turn.items() if k not in {"kind", "sql", "question"}}
            facts = oracle(turn["kind"], [cache[sql] for sql in turn["sql"]], **options)
            turn["gold"] = json.loads(json.dumps(facts, ensure_ascii=False, default=str))
    return cases


def chart_matches(evidence, turn):
    gold = turn["gold"]
    expected = [(item["region"], Decimal(item["revenue"])) for item in gold["regions"]]
    for entry in evidence.values():
        data = entry["data"]
        if entry["tool"] != "charts" or data["kind"] != turn["chart"]:
            continue
        source = evidence.get(data["source"], {})
        if source.get("tool") != "query_sql" or source["data"].get("truncated"):
            continue
        try:
            points = [(row[data["x"]], Decimal(str(row[data["y"]])))
                      for row in source["data"]["rows"]]
        except (KeyError, InvalidOperation):
            continue
        if Counter(points) == Counter(expected):
            return True
    return False


def ranking_matches(evidence, turn):
    expected = [(row["region"], Decimal(str(row["revenue"]))) for row in turn["gold"]["regions"]]
    if not expected:
        return False
    for entry in evidence.values():
        if entry["tool"] != "query_sql":
            continue
        rows = entry["data"]["rows"]
        if len(rows) < len(expected):
            continue
        # A deliberate LIMIT N can be marked truncated. Check the ordered
        # prefix against gold, allowing SQL aliases for both columns.
        for key, value in rows[0].items():
            if value != expected[0][0]:
                continue
            for measure in rows[0].keys() - {key}:
                try:
                    pairs = [(row[key], Decimal(str(row[measure]))) for row in rows[:len(expected)]]
                except (KeyError, InvalidOperation):
                    continue
                if pairs == expected:
                    return True
    return False


def rules(report, turn):
    evidence = report["evidence"]
    if turn["kind"] == "clarify":
        return bool(report["answer"].strip()) and not any(
            call["tool"] in {"query_sql", "probe_values"} for call in report["trace"])
    if turn["kind"] == "ranking":
        return ranking_matches(evidence, turn)
    if turn.get("chart"):
        return chart_matches(evidence, turn)
    return any(e["tool"] == "query_sql" and e["data"]["rows"] and not e["data"].get("truncated")
               for e in evidence.values())


def evaluate(case, db, client, model, judge_model):
    from .business import RUBRIC, judge_answer

    meter, judge = Meter(client, model), Meter(client, judge_model)
    agent = Agent(TracedChat(meter), instrument(build_registry(settings=db)))
    run_id = uuid4().hex
    history, results = [], []
    for turn in case["turns"]:
        start = len(meter.calls)
        item = {k: turn[k] for k in ("question", "kind", "gold")}
        started = perf_counter()
        try:
            report = agent.run_report(turn["question"], thread_id=run_id).model_dump(mode="json")
        except (AgentError, ModelError) as exc:
            item["response_ms"] = round(1000 * (perf_counter() - started))
            results.append(dict(**item, status="agent_error", error=str(exc), trace=meter.calls[start:]))
            # The scripted follow-up assumes this exchange reached the session history.
            for skipped in case["turns"][len(results):]:
                results.append(dict(question=skipped["question"], kind=skipped["kind"],
                                    gold=skipped["gold"], status="blocked"))
            break
        item["response_ms"] = round(1000 * (perf_counter() - started))
        valid = rules(report, turn)
        scores = judge_answer(judge, dict(
            history=history, question=turn["question"], gold=turn["gold"], answer=report["answer"],
            expected_chart=turn.get("chart"), rule_pass=valid), RUBRIC + SCENARIO_RUBRIC)
        if scores is None:
            outcome = dict(status="judge_error")
        else:
            passed = valid and scores.correctness >= 4 and scores.completeness >= 3 and scores.total() >= 4
            outcome = dict(status="passed" if passed else "failed", scores=scores.model_dump(),
                           score=scores.total())
        results.append(dict(**item, **outcome, report=report, rule_pass=valid, trace=meter.calls[start:]))
        history = [*history, {"question": turn["question"], "answer": report["answer"]}]
    status = next((s for s in ("agent_error", "judge_error", "failed")
                   if any(t["status"] == s for t in results)), "passed")
    return dict(run_id=run_id, category=case["category"], question=case["turns"][0]["question"],
                response_ms=sum(t.get("response_ms", 0) for t in results),
                status=status, turns=results, trace=meter.calls, judge_usage=judge.stats(), **meter.stats())


def summarize(records):
    by_category = {}
    for record in records:
        by_category.setdefault(record["category"], Counter())[record["status"]] += 1
    return dict(cases=Counter(r["status"] for r in records),
                turns=Counter(t["status"] for r in records for t in r["turns"]),
                categories=by_category)
