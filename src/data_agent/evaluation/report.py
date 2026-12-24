"""Pair by question and database, reject mixed experiments, retain original verdicts."""
import argparse
from collections import Counter
from math import ceil
from pathlib import Path
from statistics import mean

from .common import read, save
from .business import checks


def load(directory):
    manifest = read(directory/"manifest.json")
    records = {}
    for i in manifest["ids"]:
        row = read(directory/"cases"/f"{i}.json")
        if i != row["question_id"] or i in records:
            raise ValueError("题号不一致或重复")
        records[i] = row
    return manifest, records


def pair(left, right):
    if left.keys() != right.keys():
        raise ValueError("题号不一致")
    groups = {k: [] for k in ["都正确", "修正", "退化", "都错误"]}
    for i, a in left.items():
        b = right[i]
        if a["db_id"] != b["db_id"]:
            raise ValueError("数据库不一致")
        good = a["status"] == "correct"
        better = b["status"] == "correct"
        key = ("都正确" if good else "修正") if better else ("退化" if good else "都错误")
        groups[key].append(i)
    return groups


def usage(rows):
    tokens = [r.get("tokens") for r in rows]
    tools = [sum(len(step["tools"]) for step in r["trace"]) for r in rows]
    durations = [r.get("response_ms") for r in rows]
    return dict(tokens=None if None in tokens else round(mean(tokens), 2),
                tools=round(mean(tools), 2),
                p95_ms=None if None in durations else sorted(durations)[ceil(.95 * len(rows))-1])


def business_usage(records, lines):
    rows = list(records.values())
    passed = sum(r["status"] == "passed" for r in rows)
    stats = usage(rows)
    lines.extend(["", f"通过率 {passed/len(rows):.2%}。按题或完整场景统计，平均 Token {stats['tokens']}，"
                  f"平均工具调用 {stats['tools']} 次，响应 P95 {stats['p95_ms']} ms（不含裁判，None 表示缺失）。"])


def bird_section(root, completed, lines):
    base, original = load(root/"base")
    glossary = base.get("protocol") == "ddl-yaml-react-v2"
    modern = glossary or base.get("protocol") == "mschema-react-v1"
    lines += ["", "## BIRD Dev", "",
              f"模型 {base['model']}，温度 {base['temperature']}，抽样种子 {base['seed']}，共 {len(original)} 题。"
              "EX 按 SQLite 返回行集合比较，忽略行序及重复行。",
              ("单轮输入原始 DDL、问题和 Evidence。Agent 只接收问题，自主调用表结构和本题 YAML 词典工具。响应耗时不含标准 SQL。"
               if glossary else "两组共用 M-Schema、问题、Evidence 和执行优化器。响应时间包含最终查询，不含标准 SQL。"
               if modern else "历史实验，耗时包含标准 SQL。"), "",
              "| 方案 | 正确 | EX | SQL 错误含超时 | Agent 异常 | 平均模型调用 | 平均工具调用 | 平均 Token | P95 ms |",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for folder, title in [("base", "单轮 LLM" if modern else "原始 DDL"),
                          ("agent", "ReAct Agent" if modern else "历史增强组")]:
        if folder not in completed:
            continue
        meta, rows = load(root/folder)
        if meta["mode"] != ("baseline" if folder == "base" else folder):
            raise ValueError("实验组与目录不符")
        if any(meta.get(k) != base.get(k) for k in
               ("protocol","model","temperature","dataset","seed","sqlite","timeout","schema_hash")):
            raise ValueError("实验配置不同")
        data = list(rows.values())
        counts = Counter(r["status"] for r in data)
        stats = usage(data)
        if not modern:
            stats["p95_ms"] = sorted(r["elapsed_ms"] for r in data)[ceil(.95*len(data))-1]
        correct = counts["correct"]
        lines.append(f"| {title} | {correct} | {correct/len(data):.2%} | {counts['sql_error']} | "
                     f"{counts['agent_error']} | {mean(r['llm_calls'] for r in data):.2f} | "
                     f"{stats['tools']} | {stats['tokens']} | {stats['p95_ms']} |")
        if folder == "agent":
            if glossary:
                calls = [{c["function"]["name"] for t in r["trace"] for c in t["tools"]} for r in data]
                lines += ["", f"Agent 调用覆盖题数（共 {len(data)} 题）",
                          "，".join(f"{name} {sum(name in names for names in calls)}"
                                    for name in ("list_tables", "get_schema", "lookup_term", "probe", "verify", "submit_sql"))]
            groups = pair(original, rows)
            save(root/folder/"paired.json", groups)
            lines += ["", "### Agent 与单轮基线逐题对照", ""]
            for key, ids in groups.items():
                detail = "，题号 " + ", ".join(map(str, ids)) if ids and key in ("退化","修正") else ""
                lines.append(f"- {key} {len(ids)} 题" + detail)


def business_section(root, lines):
    directory = root/"business100"
    meta, business = load(directory)
    cases = read(directory/"dataset.json")
    review = []
    for c in cases:
        r = business[c["question_id"]]
        if r["status"] == "failed" and not r["rule_pass"] and checks(r["report"]["evidence"], c, equivalent=True):
            review.append(c["question_id"])
    stats = Counter(r["status"] for r in business.values())
    scored = [r for r in business.values() if "score" in r]
    lines += ["", "## 演示库业务评测", "",
              f"共 {len(business)} 个模板化问题，原始通过 {stats['passed']}，未通过 {stats['failed']}，"
              f"执行异常 {stats['agent_error']}，评分异常 {stats['judge_error']}。裁判模型 {meta['judge']}。",
              "规则检查查询证据或柱状图源数据，文字由模型评分。正确性权重 40%，其余各 20%。"
              "规则通过、正确性至少 4、完整性至少 3 且总分至少 4 才通过。"]
    if scored:
        lines += ["", f"有效评分 {len(scored)} 题，平均 {mean(r['score'] for r in scored):.2f}/5。",
                  "，".join(f"{k} {mean(r['scores'][k] for r in scored):.2f}" for k in
                            ("correctness","completeness","relevance","logic"))]
    lines += ["", f"事后复核发现 {len(review)} 题非空聚合值与标准一致，但多包了一层 COALESCE，题号 {review}。"
              "保留原判，不合并复核结果。空集的 NULL 与 0 分开处理。"
              "演示题覆盖四个日期窗口及地区筛选、汇总和绘图，未做人类裁判一致性校准。",
              ]
    business_usage(business, lines)
    return review


def scenario_section(root, lines):
    scenarios = root/"scenarios"
    if (scenarios/"summary.json").exists():
        _, scenario_records = load(scenarios)
        from .scenario_run import summarize
        totals = summarize(list(scenario_records.values()))
        lines += ["", "## 综合业务场景", "",
                  f"共 {len(scenario_records)} 个场景，{sum(totals['turns'].values())} 轮。"
                  "所有轮次均通过时，场景记为通过。", "",
                  "| 类别 | 通过 | 失败 | 执行异常 | 评分异常 |",
                  "|---|---:|---:|---:|---:|"]
        for category, status in totals["categories"].items():
            lines.append(f"| {category} | {status['passed']} | {status['failed']} | "
                         f"{status['agent_error']} | {status['judge_error']} |")
        business_usage(scenario_records, lines)
        lines += ["", f"场景通过 {totals['cases']['passed']}，"
                  f"轮次通过 {totals['turns']['passed']}，前序执行异常阻断 {totals['turns']['blocked']} 轮。"]


def diagnosis_section(root, completed, review, lines):
    lines += ["", "## 诊断样本", "", "以下均为模型提出的候选原因，需要人工核实。"]
    for folder in ("agent", "business100", "scenarios"):
        if folder not in completed:
            continue
        for path in sorted((root/folder/"diagnoses").glob("*.json")):
            d = read(path)
            if folder == "business100" and int(path.stem) in review:
                lines += ["", f"### {folder} · {path.stem} · 规则复核", "",
                          "核对 SQL 和证据后确认非空聚合结果正确，原判失败源于 COALESCE 包装。"
                          "业务题使用 report.answer，诊断模型关于缺失 prediction 字段的推测不成立。"]
                continue
            step = d.get("first_step") or "未确定"
            lines += ["", f"### {folder} · {path.stem} · {d['category']} · 首次疑似偏差轮次 {step}", "",
                      d["evidence"], "", d["suggestion"]]


GROUPS = ("base", "agent", "business100", "scenarios")


def compare_group(previous, current):
    old, left = load(previous)
    new, right = load(current)
    for key in ("protocol", "dataset", "schema_hash", "mode", "suite", "rules_version", "rubric", "judge", "timeout", "sqlite"):
        if old.get(key) != new.get(key):
            raise ValueError(f"{current.name} 的 {key} 不一致")
    if left.keys() != right.keys():
        raise ValueError(f"{current.name} 题号不一致")
    changes = dict(fixed=[], regressed=[], still_failed=[], still_passed=[])
    for i, row in left.items():
        if row.get("db_id") != right[i].get("db_id"):
            raise ValueError("数据库不一致")
        before, after = (r["status"] in ("correct", "passed") for r in (row, right[i]))
        group = ("still_passed" if before else "fixed") if after else ("regressed" if before else "still_failed")
        changes[group].append(i)
    def metrics(records):
        data = list(records.values())
        success = sum(r["status"] in ("correct", "passed") for r in data)
        return dict(success_percent=round(100 * success / len(data), 2),
                    model_calls=round(mean(len(r["trace"]) for r in data), 2), **usage(data))

    return dict(**changes, old_model=old["model"], new_model=new["model"],
                before=metrics(left), after=metrics(right))


def generate(root, previous=None):
    completed = [g for g in GROUPS if (root/g/"summary.json").is_file()]
    lines = ["# DataAgent 评测报告"]
    if (root/"runner.json").exists():
        errors = read(root/"runner.json")["failed"]
        if errors:
            lines += ["", "**运行异常，结果可能不完整** " + ", ".join(errors)]
    if "base" in completed:
        bird_section(root, completed, lines)
    elif "agent" in completed:
        _, rows = load(root/"agent")
        correct = sum(r["status"] == "correct" for r in rows.values())
        lines += ["", "## BIRD agent", "", f"EX {correct}/{len(rows)}，缺少单轮基线。"]
    review = business_section(root, lines) if "business100" in completed else []
    if "scenarios" in completed:
        scenario_section(root, lines)
        supplement = root/"scenarios"/"deepeval.json"
        if supplement.exists():
            scores = read(supplement)
            lines += ["", "### DeepEval 补充指标", "", f"多轮相关性裁判 {scores['model']}。以下分数独立于原判。"]
            for name in ("turn_relevancy", "tool_correctness"):
                values = list(scores[name].values())
                if values:
                    lines.append(f"- {name} 共 {len(values)} 项，均值 {mean(values):.3f}")
    engineering = root/"engineering"/"summary.json"
    if engineering.exists():
        stats = read(engineering)
        lines += ["", "## pytest 工程测试", "", f"退出码 {stats['exit_code']}，" +
                  "，".join(f"{k} {v}" for k,v in stats["counts"].items()),
                  *[f"- {name}" for name in stats["failures"]]]
    failures = {}
    trace_ids = {}
    categories = Counter()
    for group in completed:
        _, rows = load(root/group)
        failures[group] = []
        for i, row in rows.items():
            if row.get("langfuse_trace_id"):
                trace_ids.setdefault(group, {})[i] = row["langfuse_trace_id"]
            if row["status"] not in ("correct", "passed"):
                failures[group].append(i)
                path = root/group/"diagnoses"/f"{i}.json"
                if path.exists():
                    categories[read(path)["category"]] += 1
    if trace_ids:
        save(root/"trace_ids.json", trace_ids)
        lines += ["", "Langfuse 逐题 Trace ID 索引见 [trace_ids.json](trace_ids.json)。"]
    save(root/"failures.json", failures)
    lines += ["", "## 未通过用例", "", *[f"- {g} 共 {len(ids)} 题" for g, ids in failures.items()]]
    if categories:
        lines += ["", "候选原因分布 " + "，".join(f"{k} {v}" for k,v in categories.items())]
        diagnosis_section(root, completed, review, lines)
    count = 0
    if previous:
        if previous.resolve() == root.resolve() or not completed:
            raise ValueError("需要不同目录的 BIRD 或业务结果")
        changes = {}
        lines += ["", "## 跨版本对比", "", f"参照目录 `{previous}`"]
        for group in completed:
            result = compare_group(previous/group, root/group)
            changes[group] = result
            count += len(result["regressed"])
            lines += ["", f"- {group}（{result['old_model']} → {result['new_model']}）"
                      f"修正 {len(result['fixed'])} 题，退化 {len(result['regressed'])} 题，"
                      f"退化题号 {result['regressed']}"]
            before, after = result["before"], result["after"]
            metric = "EX" if group in ("base", "agent") else "通过率"
            fields = ((metric + " (%)", "success_percent"), ("平均模型调用", "model_calls"),
                      ("平均工具调用", "tools"), ("平均 Token", "tokens"), ("P95 (ms)", "p95_ms"))
            lines.append("  - " + "，".join(f"{label} {before[key]} → {after[key]}"
                                          for label, key in fields))
        save(root/"comparison.json", dict(previous=str(previous), groups=changes))
    (root/"report.md").write_text("\n".join(lines)+"\n", encoding="utf-8")
    return count


def main():
    p = argparse.ArgumentParser()
    p.add_argument("root", type=Path)
    p.add_argument("--compare", type=Path)
    args = p.parse_args()
    if not any((args.root/g/"summary.json").is_file() for g in (*GROUPS, "engineering")):
        p.error("目录中没有已完成的评测组")
    generate(args.root, args.compare)


if __name__ == "__main__":
    main()
