"""Searching through a service, and what happens if it does not want to."""

import httpx2 as httpx
import pytest

from flow.server.models import ToolCall
from flow.server.models.base import Message, Reply
from flow.server.search import Search

from .test_agent import browsers, code, flow, sandbox, say  # noqa: F401

FOUND = {
    "type": "search",
    "web": {"results": [{"title": "A <b>desk</b>", "url": "https://a.test/", "description": "x &amp; y"}]},
}  # fmt: skip


def look_up(query: str) -> Reply:
    call = ToolCall("s1", "search_web", {"query": query, "count": 5})
    return Reply(Message("assistant", tool_calls=(call,)), stop="tools")


@pytest.fixture
def service(flow):  # noqa: F811
    """Answers in turn, the last one for ever."""
    flow.asked = []
    flow.answers = [httpx.Response(200, json=FOUND)]

    def receive(request: httpx.Request) -> httpx.Response:
        flow.asked.append(request)
        answer = flow.answers.pop(0) if len(flow.answers) > 1 else flow.answers[0]
        return httpx.Response(answer.status_code, content=answer.content, headers=answer.headers)

    flow.server.search.transport = httpx.MockTransport(receive)
    return flow


async def test_the_model_can_search_without_the_browser(service):
    await service.begin("x", say("ok"))
    await service.finish()
    assert "search_web" not in [tool.name for tool in service.model.tools]
    assert 'search("some words")' in service.model.system

    saved = await service.http.put("/api/search", json={"kind": "brave", "api_key": "secret-key"})
    assert saved.json() == {"kind": "brave", "url": "", "has_key": True}
    assert "secret-key" not in service.server.settings.file.read_text()
    limited = httpx.Response(429, headers={"retry-after": "0.1"})
    service.answers = [limited, httpx.Response(200, json=FOUND)]
    await service.begin("desk", look_up("a  good desk"), say("ok"))
    await service.finish()
    asked = service.asked[-1]
    assert asked.headers["x-subscription-token"] == "secret-key"
    assert dict(asked.url.params) == {"q": "a good desk", "count": "5"} and len(service.asked) == 3
    assert service.model.seen[-1][-1].text == "1. A desk\n   https://a.test/\n   x & y"
    assert "call search_web" in service.model.system
    assert service.events("code")[0]["code"] == 'search_web("a  good desk")'


async def test_a_search_that_does_not_work(service):
    service.server.settings.search = {"kind": "brave", "api_key": "k"}
    service.answers = [httpx.Response(429, headers={"retry-after": "9999"})]
    await service.begin("desk", look_up("desk"), say("ok"))
    await service.finish()
    told = service.model.seen[-1][-1]
    assert told.is_error and "used up for now. Use the browser instead" in told.text


async def test_setting_it_up(service):
    async def put(**body):
        return await service.http.put("/api/search", json=body)

    service.answers = [httpx.Response(200, json={"results": [{"title": "t", "url": "u"}]})]
    saved = await put(kind="searxng", url="http://10.0.0.2:8080/search?q=x")
    assert saved.json()["url"] == "http://10.0.0.2:8080"
    assert str(service.asked[-1].url) == "http://10.0.0.2:8080/search?q=weather&format=json"
    service.answers = [httpx.Response(403)]
    assert (
        "Add json to search.formats" in (await put(kind="searxng", url="http://x")).json()["error"]
    )
    assert "address like" in (await put(kind="searxng", url="nothing")).json()["error"]
    assert (await put(kind="brave")).json()["error"] == "Enter the key."
    service.answers = [httpx.Response(422)]
    assert "did not accept the key" in (await put(kind="brave", api_key="x")).json()["error"]
    assert service.server.settings.search["kind"] == "searxng"  # nothing broken is kept
    assert not (await service.http.delete("/api/search")).json()["kind"]
    assert not Search(service.server.settings).on


async def test_passes_can_be_forgotten(flow):  # noqa: F811
    assert (await flow.http.get("/api/browser/settings")).json()["passes"] == ["shop.test"]
    assert (await flow.http.delete("/api/browser/passes")).status_code == 204
    assert (await flow.http.get("/api/browser/settings")).json()["passes"] == []
