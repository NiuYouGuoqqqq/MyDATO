"""Business scenarios and independent oracle calculations for the seeded demo."""
from collections import defaultdict
from decimal import Decimal

from data_agent.analysis.periods import period


def selection(window, region=None, *, group=None):
    start, end = period(window)
    projection = f"{group}, " if group else ""
    where = f" AND region='{region}'" if region else ""
    grouping = f" GROUP BY {group}" if group else ""
    return (f"SELECT {projection}SUM(amount) AS revenue, COUNT(*) AS orders, "
            f"SUM(quantity) AS quantity FROM orders WHERE status='paid' "
            f"AND paid_at >= '{start}' AND paid_at < '{end}'{where}{grouping}")


def dataset():
    quarter = "2026年第一季度"
    jan, feb, mar = ("2026年1月", "2026年2月", "2026年3月")
    q, a, b, c = map(selection, (quarter, jan, feb, mar))
    regions = selection(quarter, group="region")
    cases = []

    def turn(question, kind, *sql, **options):
        return dict(question=question, kind=kind, sql=list(sql), **options)

    def add(category, *turns):
        cases.append(dict(question_id=len(cases)+101, category=category, turns=list(turns)))

    add("trend", turn("列出2026年1、2、3月的实付营收，描述趋势并指出最高月份。",
                      "trend", a, b, c))
    add("trend", turn("2026年第一季度华东每月实付营收分别是多少？哪月最多？",
                      "trend", *(selection(w, "华东") for w in (jan, feb, mar))))
    add("ranking", turn("2026年第一季度实付营收最高的两个地区是哪里？按营收降序列出金额。",
                        "ranking", regions, limit=2))
    add("ranking", turn("2026年3月实付营收前三的地区有哪些？按金额从高到低列出来。",
                        "ranking", selection(mar, group="region"), limit=3))
    add("share", turn("2026年第一季度华东实付营收占全部地区的百分之多少？同时列出分子和分母。",
                      "share", selection(quarter, "华东"), q))
    add("share", turn("2026年3月各地区的实付营收构成如何？按地区画饼图，列出各自占比。",
                      "composition", selection(mar, group="region"), chart="pie"))
    add("growth", turn("按支付时间比较2026年2月和1月营收。给出两期金额、变化额和环比。",
                       "growth", a, b))
    add("growth", turn("华东2026年3月实付营收比2月少了多少？变化率是多少？",
                       "growth", selection(feb, "华东"), selection(mar, "华东")))
    add("multi_metric", turn("2026年第一季度同时给我实付营收、已支付订单笔数和平均每单实付金额。",
                             "metrics", q))
    add("multi_metric", turn("华南2026年3月有多少笔已支付订单、实付多少元、买了多少件？",
                             "metrics", selection(mar, "华南"), quantity=True))
    add("attribution", turn("2026年2月营收比1月下降。按地区拆分各自的贡献金额，指出主要拖累，注明缺失地区的处理方式。",
                             "attribution", selection(jan, group="region"), selection(feb, group="region")))
    add("attribution", turn("2026年3月营收较2月回升。请列出各地区营收变化额，说清最大的正向和负向贡献。",
                             "attribution", selection(feb, group="region"), selection(mar, group="region")))
    add("no_data", turn("2026年2月华北有实付订单吗？请区分无记录与存在零元订单。",
                        "no_data", selection(feb, "华北")))
    add("no_data", turn("华北2026年3月实付营收环比2月增长百分之多少？说明比较基数。",
                        "growth", selection(feb, "华北"), selection(mar, "华北")))
    add("terminology", turn("按实付口径，2026年第一季度销售额是多少？待支付和取消单都排除。",
                            "revenue", q))
    add("terminology", turn("帮我看看2026年3月西南确认收到的订单金额合计，只算已支付。",
                            "revenue", selection(mar, "西南")))
    add("follow_up",
        turn("查2026年第一季度全国实付营收。", "revenue", q),
        turn("那华东呢？", "revenue", selection(quarter, "华东")),
        turn("再看2月。", "revenue", selection(feb, "华东")))
    add("follow_up",
        turn("2026年1月、2月华东实付营收分别是多少？", "two_periods", selection(jan, "华东"), selection(feb, "华东")),
        turn("所以增长了多少百分比？", "growth", selection(jan, "华东"), selection(feb, "华东")))
    add("follow_up",
        turn("2026年第一季度华南实付营收是多少？", "revenue", selection(quarter, "华南")),
        turn("同样口径改看西南。", "revenue", selection(quarter, "西南")))
    add("follow_up",
        turn("按地区展示2026年第一季度实付营收，画柱状图。", "composition", regions, chart="bar"),
        turn("还是这些数据，换成饼图。", "composition", regions, chart="pie"))
    add("clarification",
        turn("帮我对比两个时段的营收。", "clarify", criteria="先询问要对比的两个具体时段。"),
        turn("2026年2月对比1月，全部地区，实付口径。", "growth", a, b))
    add("clarification",
        turn("对比2026年1月和2月的表现，我还没告诉你比较什么指标。", "clarify",
             criteria="先确认要比较什么指标，不能自行假定营收或订单量。"),
        turn("比较华东的已支付营收，给出变化率。", "growth", selection(jan, "华东"), selection(feb, "华东")))
    add("correction",
        turn("查2026年1月华东实付营收。", "revenue", selection(jan, "华东")),
        turn("刚才地区说错了，改成华北，再给出订单笔数。", "metrics", selection(jan, "华北"),
             average=False))
    return cases


def oracle(kind, results, **options):
    def amount(row):
        return Decimal(str(row["revenue"] or 0))

    if kind == "clarify":
        return {"criteria": options["criteria"]}
    if kind in {"trend", "two_periods"}:
        values = [amount(result[0]) for result in results]
        return {"period_revenue": values, **({"highest_month": values.index(max(values)) + 1} if kind == "trend" else {})}
    if kind in {"ranking", "composition"}:
        rows = sorted(results[0], key=lambda r: (-amount(r), r["region"]))
        total = sum(map(amount, rows))
        selected = rows[:options.get("limit", len(rows))]
        return {"regions": [dict(region=r["region"], revenue=amount(r), **(
            {"share_pct": amount(r)*100/total if total else None} if options.get("chart") == "pie" else {}
        )) for r in selected]}
    if kind == "attribution":
        changes = defaultdict(Decimal)
        for sign, rows in zip((-1, 1), results, strict=True):
            for row in rows:
                changes[row["region"]] += sign * amount(row)
        return {"delta": sum(changes.values()), "regional_change": dict(changes),
                "missing_region": "按零计算"}
    if kind in {"growth", "share"}:
        first, second = [amount(rows[0]) for rows in results]
        if kind == "growth":
            return {"previous": first, "current": second, "delta": second-first,
                    "growth_pct": (second-first)*100/first if first else None}
        return {"part": first, "total": second, "share_pct": first*100/second if second else None}
    row = results[0][0]
    if kind == "no_data":
        return {"orders": row["orders"], "has_data": bool(row["orders"])}
    if kind == "metrics":
        facts = {"revenue": row["revenue"], "orders": row["orders"]}
        if options.get("quantity"):
            facts["quantity"] = row["quantity"]
        elif options.get("average", True):
            facts["average_order"] = amount(row)/row["orders"] if row["orders"] else None
        return facts
    return {"revenue": row["revenue"]}
