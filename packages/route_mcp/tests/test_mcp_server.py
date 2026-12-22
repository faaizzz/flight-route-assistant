import json
import os
from pathlib import Path

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from route_fakes import discovery
from route_mcp.adapters.mcp_server import build_server
from starlette.testclient import TestClient

SNAPSHOT = Path(__file__).parent / "snapshots" / "tools.json"


@pytest.fixture
async def client():
    async with Client(build_server(discovery())) as c:
        yield c


async def test_list_tools_matches_the_snapshot(client):
    tools = {
        t.name: {
            "description_starts": t.description.split(".")[0][:60],
            "input": {
                "properties": sorted(t.input_schema.get("properties", {})),
                "required": t.input_schema.get("required", []),
            },
            "read_only": t.annotations.read_only_hint,
            "has_output_schema": bool(t.output_schema),
        }
        for t in await client.list_tools()
    }
    if os.environ.get("UPDATE_SNAPSHOT"):
        SNAPSHOT.parent.mkdir(exist_ok=True)
        SNAPSHOT.write_text(json.dumps(tools, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    assert tools == json.loads(SNAPSHOT.read_text(encoding="utf-8"))


async def test_structured_content_and_text_block(client):
    res = await client.call_tool(
        "find_direct_routes", {"origin": "Berlin", "destination": "Lisbon"}
    )
    assert res.structured_content["status"] == "ok"
    assert res.structured_content["results"][0]["origin"]["code"] == "SXF"
    assert json.loads(res.content[0].text)["status"] == "ok"  # JSON text block for plain clients


async def test_ambiguity_is_a_normal_result_not_an_error(client):
    res = await client.call_tool(
        "find_direct_routes", {"origin": "Portland", "destination": "Lisbon"}, raise_on_error=False
    )
    assert not res.is_error
    assert res.structured_content["status"] == "ambiguous"
    assert res.structured_content["candidates"]


async def test_invalid_input_is_a_tool_error(client):
    with pytest.raises(ToolError, match="give a query"):
        await client.call_tool("find_airports", {})
    res = await client.call_tool(
        "find_airports", {"query": "LIS", "limit": 500}, raise_on_error=False
    )
    assert res.is_error


async def test_list_destinations_tool(client):
    res = await client.call_tool(
        "list_destinations", {"origin": "LIS", "countries": ["Brazil"], "limit": 3}
    )
    data = res.structured_content
    assert data["status"] == "ok" and data["truncated"] and data["result_count"] == 3
    assert data["totals"]["countries"] == {"Brazil": data["totals"]["destinations"]}
    assert set(data["results"][0]) == {
        "code", "city", "country", "from", "airlines", "codeshare_only",
    }  # fmt: skip
    assert json.loads(res.content[0].text)["totals"] == data["totals"]
    for bad in ({"origin": "LIS", "limit": 301}, {"origin": "LIS", "limit": 0}, {"origin": ""}):
        res = await client.call_tool("list_destinations", bad, raise_on_error=False)
        assert res.is_error, bad


async def test_dataset_info_tool(client):
    res = await client.call_tool("get_dataset_info", {})
    assert res.structured_content["results"][0]["license"].startswith("Open Database")


def test_healthz_reports_dataset_version():
    app = build_server(discovery()).http_app(path="/mcp", stateless_http=True)
    with TestClient(app) as http:
        body = http.get("/healthz").json()
    assert body["status"] == "ok"
    assert body["dataset_version"] == "openflights@2e38b7b"
    assert body["counts"]["airports"] > 50
