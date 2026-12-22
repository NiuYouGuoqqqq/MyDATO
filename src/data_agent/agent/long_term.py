"""Cross-thread preferences and query methods in a scoped LangGraph Store."""
import hashlib
import json
import re

import sqlglot
from langgraph.store.base import BaseStore
from sqlglot import exp


def topics(question: str) -> set[str]:
    groups = {
        "营收": ("营收", "销售额", "收入", "金额", "revenue"),
        "订单": ("订单", "单量", "orders"),
        "地区": ("区域", "地区", "region"),
        "商品": ("商品", "品类", "产品", "product"),
        "客户": ("客户", "用户", "customer"),
        "趋势": ("趋势", "按月", "每月", "季度", "同比", "环比"),
        "排名": ("排名", "排行", "最高", "最低", "top"),
        "占比": ("占比", "比例", "构成"),
        "变化": ("变化", "下降", "增长", "原因", "归因"),
    }
    return {tag for tag, words in groups.items() if any(w in question.lower() for w in words)}


def query_method(sql: str) -> tuple[str, dict]:
    # Only successful, guarded queries reach this function. Never replay a template.
    tree = sqlglot.parse_one(sql, read="mysql")
    for literal in list(tree.find_all(exp.Literal)):
        literal.replace(exp.Placeholder())
    method = {}
    for label, node_type in [("聚合", exp.AggFunc), ("分组", exp.Group),
                             ("筛选", exp.Where), ("排序", exp.Order)]:
        nodes = list(tree.find_all(node_type))
        if nodes:
            method[label] = sorted({n.key.upper() for n in nodes}) if label == "聚合" else sorted({
                col.name for node in nodes for col in node.find_all(exp.Column)
            })
    return tree.sql(dialect="mysql", comments=False), method


class LongTermMemory:
    def __init__(self, store: BaseStore, user_id: str, scope: str):
        if not user_id.strip() or not scope.strip():
            raise ValueError("长期记忆需要用户和数据源标识")
        self.store = store
        self.namespace = ("dataagent", hashlib.sha256(
            json.dumps([user_id, scope]).encode()).hexdigest())

    def remember(self, key: str, value: str) -> None:
        if not re.fullmatch(r"[\w-]{1,32}", key) or not 1 <= len(value.strip()) <= 200:
            raise ValueError("偏好名限 1–32 个文字、数字、下划线或短横线，内容限 1–200 字")
        prefs = self.namespace + ("prefs",)
        if not self.store.get(prefs, f"pref:{key}") and len(self.store.search(prefs, limit=8)) >= 8:
            raise ValueError("最多保存 8 项偏好，请先用 /forget 移除旧偏好")
        self.store.put(prefs, f"pref:{key}", {"value": value.strip()})

    def forget(self, key: str) -> None:
        kind = "prefs" if key.startswith("pref:") else "cases"
        self.store.delete(self.namespace + (kind,), key)

    def items(self) -> dict:
        result = {}
        for kind, limit in [("prefs", 8), ("cases", 50)]:
            for item in self.store.search(self.namespace + (kind,), limit=limit):
                result[item.key] = item.value
        return result

    def clear(self) -> None:
        while batch := self.items():
            for key in batch:
                self.forget(key)

    def learn(self, question: str, messages: list[dict]) -> None:
        calls = {}
        methods, queries, tags = [], [], topics(question)
        for msg in messages:
            if msg["role"] == "assistant":
                calls.update({c["id"]: c["function"] for c in msg.get("tool_calls", [])})
            if msg["role"] != "tool" or not json.loads(msg["content"])["ok"]:
                continue
            fn = calls[msg["tool_call_id"]]
            name = fn["name"]
            args = json.loads(fn["arguments"])
            if name == "query_sql":
                pattern, method = query_method(args["sql"])
                if len(pattern) <= 900:
                    queries.append({"analysis": method, "sql_template": pattern})
                    tags.update(topics(pattern))
            elif name == "get_metric":
                name += "(" + args["metric_name"] + ")"
                tags.update(topics(name))
            elif name == "describe_table":
                name += "(" + args["table_name"] + ")"
            if name not in methods:
                methods.append(name)
        if not queries:
            return
        record = {"topics": sorted(tags), "method": methods, "queries": queries[-3:]}
        key = "case:" + hashlib.sha256(json.dumps(record).encode()).hexdigest()[:16]
        cases = self.namespace + ("cases",)
        self.store.put(cases, key, record)
        records = self.store.search(cases, limit=51)
        if len(records) > 50:
            oldest = min(records, key=lambda item: item.updated_at)
            self.store.delete(cases, oldest.key)

    def recall(self, question: str) -> dict:
        tags = topics(question)
        prefs, ranked = {}, []
        for key, item in self.items().items():
            if key.startswith("pref:"):
                prefs[key[5:]] = item["value"]
            elif key.startswith("case:"):
                score = len(tags.intersection(item["topics"]))
                if score:
                    ranked.append((score, item))
        result = {}
        if prefs:
            result["用户偏好"] = prefs
        if ranked:
            ranked.sort(key=lambda pair: pair[0], reverse=True)
            result["历史分析方法"] = [item for _, item in ranked[:2]]
        return result
