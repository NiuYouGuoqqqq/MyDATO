"""Compose the standalone evaluation commands without importing optional SDKs."""
import argparse
from datetime import datetime
import os
from pathlib import Path
import subprocess
import sys
from xml.etree import ElementTree

from .common import save
from .report import GROUPS, generate


def engineering(root):
    target = root / "engineering"
    target.mkdir(parents=True, exist_ok=True)
    xml = target / "pytest.xml"
    xml.unlink(missing_ok=True)
    code = subprocess.run([sys.executable, "-m", "pytest", "-q", "tests",
                           f"--junitxml={xml}"]).returncode
    counts = dict(passed=0, skipped=0, failed=0, error=0)
    failures = []
    if xml.exists():
        for case in ElementTree.parse(xml).iter("testcase"):
            result = next((tag for tag in ("error", "failure", "skipped")
                           if case.find(tag) is not None), "passed")
            if result in ("error", "failure"):
                failures.append(f"{case.get('classname')}.{case.get('name')}")
            counts["failed" if result == "failure" else result] += 1
    save(target / "summary.json", dict(counts=counts, failures=failures, exit_code=code))
    return code


def positive(value):
    if int(value) < 1:
        raise argparse.ArgumentTypeError("必须为正整数")
    return int(value)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--suite", choices=["all", "bird", "business", "engineering", "templates", "scenarios"],
                   required=True)
    p.add_argument("--out", type=Path)
    p.add_argument("--bird-root", type=Path, default=os.getenv("BIRD_DIR"))
    p.add_argument("--limit", type=positive, help="BIRD 每组题数，默认 120")
    p.add_argument("--business-limit", type=positive, help="各业务题集的题数上限")
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--workers", type=positive, default=4)
    p.add_argument("--judge")
    p.add_argument("--diagnose", action="store_true")
    p.add_argument("--diagnose-limit", type=positive, default=3)
    p.add_argument("--compare", type=Path)
    p.add_argument("--langfuse", action="store_true")
    p.add_argument("--deepeval-model", help="额外评估多轮相关性的裁判模型")
    a = p.parse_args()
    root = a.out or Path(".dataagent/eval") / datetime.now().strftime("run-%Y%m%d-%H%M%S-%f")
    bird = a.suite in ("all", "bird")
    if bird and (not a.bird_root or not (a.bird_root/"dev.json").is_file()):
        p.error("请用 --bird-root 或 BIRD_DIR 指定含 dev.json 的目录")
    if a.compare and (not a.compare.is_dir() or root.resolve() == a.compare.resolve()):
        p.error("--compare 需要另一个已有实验目录")
    if a.compare and not any((a.compare/g/"summary.json").exists() for g in GROUPS):
        p.error("参照目录中没有已完成的评测组")
    if a.suite == "engineering" and (a.compare or a.langfuse or a.diagnose):
        p.error("工程测试直接使用 pytest 退出码，不支持模型诊断、追踪和逐题对比")
    if a.deepeval_model and a.suite not in ("all", "business", "scenarios"):
        p.error("DeepEval 需要综合场景")
    print("评测目录", root, flush=True)
    root.mkdir(parents=True, exist_ok=True)
    jobs = []
    if bird:
        for folder in ("base", "agent"):
            jobs.append((folder, ["bird_run", a.bird_root, root/folder, "--mode",
                                  "baseline" if folder == "base" else folder,
                                  "--seed", a.seed, "--limit", a.limit or 120]))
    for suite, folder, size in [("templates", "business100", 100), ("scenarios", "scenarios", 23)]:
        if a.suite in ("all", "business", suite):
            args = ["business", root/folder, "--suite", suite]
            if a.judge:
                args.extend(["--judge", a.judge])
            if a.business_limit:
                args.extend(["--limit", min(size, a.business_limit)])
            jobs.append((folder, args))

    if a.compare:
        missing = [g for g, _ in jobs if not (a.compare/g/"summary.json").is_file()]
        if missing:
            p.error("参照目录缺少 " + ", ".join(missing))

    def invoke(module, *args, trace=False):
        env = dict(os.environ, DATA_AGENT_EVAL_TRACE="1" if trace else "0")
        return subprocess.run([sys.executable, "-m", "data_agent.evaluation." + module,
                               *map(str, args)], env=env).returncode

    failed = []
    if a.suite in ("all", "engineering") and engineering(root):
        failed.append("pytest")
    for folder, args in jobs:
        if invoke(*args, "--workers", a.workers, trace=a.langfuse):
            failed.append(folder)
            continue
        if a.diagnose and folder in ("agent", "business100", "scenarios"):
            extra = ["--bird-root", a.bird_root] if folder == "agent" else []
            if invoke("diagnose", root/folder, "--limit", a.diagnose_limit, *extra):
                failed.append("diagnose/" + folder)
        if folder == "scenarios" and a.deepeval_model:
            if invoke("supplement", root/folder, a.deepeval_model):
                failed.append("deepeval")
    save(root/"runner.json", dict(suite=a.suite, failed=failed))
    ready = all((root/folder/"summary.json").exists() for folder, _ in jobs)
    regressions = generate(root, a.compare if ready else None)
    print(root/"report.md")
    if failed:
        sys.exit("运行异常 " + ", ".join(failed))
    if regressions:
        sys.exit(f"发现 {regressions} 个退化用例")


if __name__ == "__main__":
    main()
