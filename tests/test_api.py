from unittest.mock import Mock

from fastapi.testclient import TestClient
from data_agent.api.main import create_app
from data_agent.agent.runtime import Agent
from data_agent.llm.client import Turn, ModelError, ToolCall, Function
from data_agent.tools import build_registry


def test_api():
    model=Mock()
    model.chat.side_effect=[Turn(content="你好"),Turn(tool_calls=[ToolCall(id="a",function=Function(name="list_tables",arguments="{}"))]),Turn(content="orders"),ModelError("不可用")]
    headers={"Authorization":"Bearer test"}
    body={"question":"列出表","thread_id":"alice"}
    with TestClient(create_app(Agent(model,build_registry()), "test")) as client:
        assert client.get("/health").status_code==200
        assert client.post("/agent/query",json=body).status_code==401
        assert client.post("/agent/stream",json=body).status_code==401
        assert client.post("/agent/query",json=body,headers=headers).json()["answer"]=="你好"
        response=client.post("/agent/stream",json=body,headers=headers)
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.text.index("event: start") < response.text.index("event: progress") < response.text.index("event: report") < response.text.index("event: done")
        assert model.chat.call_args.args[0][2]["content"]=="你好"
        response=client.post("/agent/stream",json=body,headers=headers)
        assert "event: error" in response.text and "event: done" in response.text


def test_web_and_stream_report():
    import json
    from data_agent.query.executor import QueryResult

    model = Mock()
    sql = "SELECT region, SUM(amount) AS revenue FROM orders WHERE status='paid' GROUP BY region"
    model.chat.side_effect = [
        Turn(tool_calls=[ToolCall(id="sql", function=Function(
            name="query_sql", arguments=json.dumps({"sql": sql})
        ))]),
        Turn(tool_calls=[ToolCall(id="chart", function=Function(
            name="charts", arguments=json.dumps(dict(source="E1", x="region", y="revenue",
                                                     title="区域营收", kind="pie"))
        ))]),
        Turn(content="华东营收最高 [E1]"),
    ]
    rows = [{"region": "华东", "revenue": "12500.00"}, {"region": "华南", "revenue": "6000.00"}]
    executor = Mock(return_value=QueryResult(columns=["region", "revenue"], rows=rows, executed_sql=sql))
    token = "private-test-token"
    with TestClient(create_app(Agent(model, build_registry(executor)), token)) as client:
        for path in ("/", "/style.css", "/app.js", "/charts.js", "/logo.svg"):
            resource = client.get(path)
            assert resource.status_code == 200 and token not in resource.text
        assert client.get("/.env").status_code == 404
        response = client.post("/agent/stream", headers={"Authorization": f"Bearer {token}"},
                               json={"thread_id": "web-test", "question": "按区域列出营收"})
        block = next(b for b in response.text.split("\n\n") if b.startswith("event: report"))
        report = json.loads(block.split("data: ", 1)[1])
        assert report["evidence"]["E1"]["data"]["rows"] == rows
        assert report["evidence"]["E1"]["data"]["executed_sql"] == sql
        assert report["trace"][0]["evidence_id"] == "E1"
        assert report["trace"][1]["evidence_id"] == "E2"
        assert report["evidence"]["E2"]["data"]["source"] == "E1"
        assert report["evidence"]["E2"]["data"]["kind"] == "pie"
