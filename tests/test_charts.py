import pytest

from data_agent.reporting.evidence import Report, current_report
from data_agent.tools import build_registry


@pytest.fixture
def query():
    report = Report(question="画图")
    token = current_report.set(report)
    try:
        report.record("query_sql", {"rows": [{"a": 1, "b": "2.00"}, {"a": 2, "b": 3}]}, {})
        yield report
    finally:
        current_report.reset(token)


def render(**options):
    args = dict(source="E1", kind="pie", x="a", y="b", title="示例图")
    return build_registry().execute("charts", args | options)


@pytest.mark.parametrize("kind", ["line", "bar", "pie", "scatter"])
def test_chart_reference(query, kind):
    assert render(kind=kind)["data"]["evidence_id"] == "E2"
    spec = query.model_dump()["evidence"]["E2"]["data"]
    assert spec == dict(source="E1", kind=kind, x="a", y="b", title="示例图")
    assert not render(source="E2")["ok"]


@pytest.mark.parametrize("options", [
    {"source": "E9"}, {"y": "unknown"}, {"x": "b"}, {"values": [1, 2]}, {"kind": "html"},
])
def test_bad_reference(query, options):
    assert not render(**options)["ok"]
    assert list(query.evidence) == ["E1"]


@pytest.mark.parametrize("value", [None, "NaN", "inf", True, -1, ""])
def test_unusable_slice(query, value):
    query.evidence["E1"]["data"]["rows"][1]["b"] = value
    assert not render()["ok"]


def test_chart_types(query):
    data = query.evidence["E1"]["data"]
    data["truncated"] = True
    assert not render()["ok"]
    data["truncated"] = False
    data["rows"][0]["a"] = "华东"
    assert not render(kind="scatter")["ok"]
    assert render()["ok"]
    data["rows"][1]["a"] = "华东"
    assert not render()["ok"]
