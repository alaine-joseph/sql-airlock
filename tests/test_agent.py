import asyncio
import json
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from airlock.agent import adk_callback, guard
from airlock.demo import POLICY, connect
from airlock.mcp_server import read_only, timed, tools
from evals.metrics import POLICY as SHOP

SHOP_FILE = Path(__file__).parent.parent / "examples/shop.json"
OK = "SELECT id FROM orders ORDER BY id LIMIT 2"


def test_the_tool_runs_only_what_opens():
    ran, seen, db = [], [], connect()
    ask = guard(POLICY, lambda sql: ran.append(sql) or db.execute(sql).fetchall(), conn=db, log=lambda q, s, v: seen.append(v.status))
    assert ask("Orders", OK) == {"status": "ok", "sql": ran[0], "rows": [[1], [2]]}
    assert ask("Orders", "SELECT nope FROM orders")["next_step"].startswith("Correct")
    assert ask("Mail", "SELECT email FROM customers")["status"] == "refused"
    assert ask("Clean up", "DROP TABLE orders")["status"] == "refused"
    assert "Fix the query" in ask("Sales last month", "SELECT SUM(total) FROM orders")["next_step"]
    assert len(ran) == 1 and seen == ["OPEN", "SEALED", "SEALED", "SEALED", "CLARIFY"]


def test_the_second_model_is_asked_only_when_it_matters():
    asked = []
    ask = guard(POLICY, lambda sql: [], second=lambda q: asked.append(q) or "SELECT id FROM orders WHERE total > 3")
    assert ask("Mail", "SELECT email FROM customers")["status"] == "refused" and not asked
    answer = ask("Big orders", "SELECT id FROM orders WHERE total > 5")
    assert asked == ["Big orders"] and answer["example"]["rows"]["orders"]
    json.dumps(answer)


def context():
    return SimpleNamespace(state={"question": "Orders", "role": "germany", "country": "DE"})


def test_adk_callback():
    before = adk_callback(SHOP, lambda c: c.state["question"], role_of=lambda c: c.state["role"], user_of=lambda c: {"country": c.state["country"]})
    args = {"query": "SELECT id FROM customers"}
    assert before(None, args, context()) is None and "'DE'" in args["query"]
    assert before(None, {"query": "SELECT name FROM customers"}, context())["status"] == "refused"
    assert before(None, {"city": "Pune"}, context()) is None


def test_inside_the_real_adk():
    pytest.importorskip("google.adk")
    from google.adk.agents import LlmAgent
    from google.adk.models import BaseLlm, LlmResponse
    from google.adk.runners import InMemoryRunner
    from google.genai import types

    ran, wanted = [], ["SELECT email FROM customers", OK]

    class Scripted(BaseLlm):
        """Stands in for a model: tries a forbidden query, then an honest one, then stops."""
        model: str = "scripted"

        async def generate_content_async(self, llm_request, stream=False):
            if wanted:
                part = types.Part(function_call=types.FunctionCall(name="execute_sql", args={"query": wanted.pop(0)}))
            else:
                part = types.Part(text="done")
            yield LlmResponse(content=types.Content(role="model", parts=[part]))

    def execute_sql(query: str) -> dict:
        """Run SQL."""
        ran.append(query)
        return {"rows": connect().execute(query).fetchall()}

    agent = LlmAgent(name="analyst", model=Scripted(), tools=[execute_sql], before_tool_callback=adk_callback(POLICY, lambda c: "Orders"))

    async def talk():
        runner = InMemoryRunner(agent=agent, app_name="shop")
        session = await runner.session_service.create_session(app_name="shop", user_id="u")
        message = types.Content(role="user", parts=[types.Part(text="Orders")])
        return [e async for e in runner.run_async(user_id="u", session_id=session.id, new_message=message)]

    events = asyncio.run(talk())
    answers = [r.response for e in events for r in e.get_function_responses()]
    assert answers[0]["status"] == "refused" and answers[1]["rows"] and len(ran) == 1 and "email" not in ran[0]


@pytest.fixture
def shop_db(tmp_path):
    path = tmp_path / "shop.db"
    with sqlite3.connect(path) as db:
        shop = connect()
        shop.commit()
        shop.backup(db)
    return str(path)


def test_the_file_is_read_only_and_slow_queries_stop(shop_db):
    db = read_only(shop_db)
    with pytest.raises(sqlite3.OperationalError):
        db.execute("DELETE FROM orders")
    with pytest.raises(sqlite3.OperationalError):
        timed(db, 0.1)("WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM r) SELECT COUNT(*) FROM r")


def test_the_description_hides_what_the_role_cannot_see(shop_db):
    describe, _ = tools(SHOP, read_only(shop_db), "germany", {"country": "DE"})
    assert describe()["tables"].keys() == {"customers", "orders"}
    assert describe()["tables"]["customers"].keys() == {"id", "country", "created_at"}


def test_a_real_mcp_client(shop_db):
    pytest.importorskip("mcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def talk():
        server = StdioServerParameters(command=sys.executable, args=["-m", "airlock.mcp_server", str(SHOP_FILE), shop_db, "--role", "analyst"])
        async with stdio_client(server) as (read, write), ClientSession(read, write) as client:
            await client.initialize()
            names = [t.name for t in (await client.list_tools()).tools]
            good = await client.call_tool("query_database", {"question": "Orders", "sql": OK})
            bad = await client.call_tool("query_database", {"question": "Mail", "sql": "SELECT email FROM customers"})
            return names, good.content[0].text, bad.content[0].text

    names, good, bad = asyncio.run(talk())
    assert names == ["describe_database", "query_database"]
    assert json.loads(good)["rows"] == [[1], [2]] and json.loads(bad)["status"] == "refused"
