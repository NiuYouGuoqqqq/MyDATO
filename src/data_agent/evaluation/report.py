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


def main():
    p = argparse.ArgumentParser()
    p.add_argument("root", type=Path)
    root = p.parse_args().root
    base, original = load(root/"base")
    lines = ["# DataAgent 评测报告", "",
             f"模型 {base['model']}，温度 0，抽样种子 {base['seed']}。BIRD Dev 分层子集共 {len(original)} 题。"
             "按 SQLite 返回行集合比较，忽略行序及重复行。每组单次运行。", "",
             "| 方案 | 正确 | EX | SQL 错误含超时 | 平均调用 | 平均 Token | P50 / P95 秒 |",
             "|---|---:|---:|---:|---:|---:|---:|"]
    for folder, title in [("base","原始 DDL"),("schema","M-Schema"),("probe","M-Schema + 探针"),
                          ("agent","M-Schema + 探针 + 试执行")]:
        meta, rows = load(root/folder)
        if any(meta[k] != base[k] for k in ("model","temperature","dataset","seed","sqlite","timeout","schema_hash")):
            raise ValueError("实验配置不同")
        groups = pair(original, rows)
        save(root/folder/"paired.json", groups)
        data = list(rows.values())
        n = len(data)
        durations = sorted(r["elapsed_ms"]/1000 for r in data)
        counts = Counter(r["status"] for r in data)
        correct = counts["correct"]
        tokens = [r["tokens"] for r in data]
        avg = "缺失" if None in tokens else str(round(mean(tokens)))
        lines.append(f"| {title} | {correct} | {100*correct/n:.2f}% | {counts['sql_error']} | "
                     f"{mean(r['llm_calls'] for r in data):.2f} | {avg} | "
                     f"{durations[ceil(.5*n)-1]:.1f} / {durations[ceil(.95*n)-1]:.1f} |")
    lines += ["", "用时含标准 SQL、模型请求和本地执行，受并发和网络影响。增强版使用专用 SQLite 工具循环，"
              "最多四轮，未调用生产 MySQL Agent。验证只返回前五行样本。", "", "## 增强版与单轮基线逐题对照", ""]
    for key, ids in groups.items():
        lines.append(f"- {key} {len(ids)} 题" + ("，题号 " + ", ".join(map(str, ids)) if key in ("退化","修正") else ""))
    errors = Counter("工具标记混入 SQL" if "DSML" in r["prediction"] else r["error"]
                     for r in data if r["status"] == "sql_error")
    lines += ["", "执行异常分布 " + "，".join(f"{k} {v} 题" for k,v in errors.items())]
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
        lines += ["", f"场景通过 {totals['cases']['passed']}，"
                  f"轮次通过 {totals['turns']['passed']}，前序执行异常阻断 {totals['turns']['blocked']} 轮。"]
    lines += ["", "## 诊断样本", "", "以下均为模型提出的候选原因，需要人工核实。"]
    for folder in ("agent", "business100", "scenarios"):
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
    (root/"report.md").write_text("\n".join(lines)+"\n", encoding="utf-8")


if __name__ == "__main__":
    main()
