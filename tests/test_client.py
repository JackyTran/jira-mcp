import base64
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx
import pytest
from conftest import TOKEN, Seq, make_config

from jira_mcp.client import JiraClient, JiraError
from jira_mcp.policy import Access

PATH = "/rest/api/3/thing"


@pytest.fixture
def client(fake, sleeps):
    return JiraClient(make_config(), httpx.MockTransport(fake.handle))


async def post(client, idempotent=False):
    return await client.request("POST", PATH, Access.WRITE, json={}, idempotent=idempotent)


async def test_basic_auth_goes_to_the_site(client, fake):
    fake.on("GET", PATH, {"ok": 1})
    assert await client.get(PATH) == {"ok": 1}
    request = fake.requests[0]
    assert request.url.host == "example.atlassian.net"
    expected = base64.b64encode(f"me@example.com:{TOKEN}".encode()).decode()
    assert request.headers["authorization"] == f"Basic {expected}"


async def test_scoped_token_uses_gateway_and_lookup_sends_no_credentials(fake, sleeps):
    fake.on("GET", "/_edge/tenant_info", {"cloudId": "abc-123"})
    fake.on("GET", "/ex/jira/abc-123" + PATH, {"ok": 1})
    config = make_config(JIRA_TOKEN_TYPE="scoped")
    await JiraClient(config, httpx.MockTransport(fake.handle)).get(PATH)
    lookup, call = fake.requests
    assert "authorization" not in lookup.headers
    assert call.url.host == "api.atlassian.com"


async def test_bad_cloud_id_lookup_is_reported(fake, sleeps):
    fake.on("GET", "/_edge/tenant_info", {"cloudId": "../evil"})
    config = make_config(JIRA_TOKEN_TYPE="scoped")
    with pytest.raises(JiraError, match="JIRA_CLOUD_ID"):
        await JiraClient(config, httpx.MockTransport(fake.handle)).get(PATH)


async def test_redirects_are_not_followed(client, fake):
    fake.on("GET", PATH, httpx.Response(302, headers={"location": "https://evil.test/"}))
    with pytest.raises(JiraError, match="302"):
        await client.get(PATH)
    assert len(fake.requests) == 1


async def test_rate_limit_waits_at_least_retry_after(client, fake, sleeps):
    fake.on("POST", PATH, Seq([httpx.Response(429, headers={"retry-after": "5"}), {"ok": 1}]))
    assert await post(client) == {"ok": 1}
    assert len(sleeps) == 1 and sleeps[0] >= 5


async def test_rate_limit_accepts_http_date(client, fake, sleeps):
    when = format_datetime(datetime.now(UTC) + timedelta(seconds=10), usegmt=True)
    fake.on("GET", PATH, Seq([httpx.Response(429, headers={"retry-after": when}), {"ok": 1}]))
    await client.get(PATH)
    assert 8 < sleeps[0] < 11


async def test_long_rate_limit_is_returned_to_the_caller(client, fake, sleeps):
    fake.on("GET", PATH, httpx.Response(429, headers={"retry-after": "120"}))
    with pytest.raises(JiraError, match="120 seconds"):
        await client.get(PATH)
    assert sleeps == [] and len(fake.requests) == 1


async def test_total_rate_limit_wait_is_capped(client, fake, sleeps):
    fake.on("GET", PATH, httpx.Response(429, headers={"retry-after": "20"}))
    with pytest.raises(JiraError, match="rate limit"):
        await client.get(PATH)
    assert len(sleeps) == 1


@pytest.mark.parametrize("failure", [httpx.ReadTimeout("x"), (503, {})])
async def test_create_with_unknown_outcome_is_never_repeated(client, fake, failure):
    fake.on("POST", PATH, failure)
    with pytest.raises(JiraError, match="outcome is unknown"):
        await post(client)
    assert len(fake.requests) == 1


async def test_unsent_create_is_retried(client, fake):
    fake.on("POST", PATH, Seq([httpx.ConnectError("x"), {"ok": 1}]))
    assert await post(client) == {"ok": 1}


@pytest.mark.parametrize("failure", [httpx.ReadTimeout("x"), (502, {})])
async def test_reads_are_retried_up_to_the_limit(client, fake, failure):
    fake.on("GET", PATH, failure)
    with pytest.raises(JiraError) as error:
        await client.get(PATH)
    assert len(fake.requests) == 3
    assert "unknown" not in str(error.value)


async def test_error_includes_jira_messages_and_hint_but_not_token(client, fake):
    body = {"errorMessages": [f"bad {TOKEN}"], "errors": {"priority": "is invalid"}}
    fake.on("GET", PATH, body, status=403)
    with pytest.raises(JiraError) as error:
        await client.get(PATH)
    text = str(error.value)
    assert "priority: is invalid" in text and "permission" in text and TOKEN not in text


async def test_failed_login_answered_anonymously_is_an_error(client, fake):
    headers = {"x-seraph-loginreason": "AUTHENTICATED_FAILED"}
    fake.on("GET", PATH, httpx.Response(200, json=[], headers=headers))
    with pytest.raises(JiraError, match="expired or revoked"):
        await client.get(PATH)


async def test_non_json_reply(client, fake):
    fake.on("GET", PATH, httpx.Response(200, text="<html>"))
    with pytest.raises(JiraError, match="not JSON"):
        await client.get(PATH)


async def test_logs_hold_no_secrets(client, fake, caplog):
    caplog.set_level("DEBUG", logger="jira_mcp")
    fake.on("GET", PATH, {"private": "issue text"})
    await client.get(PATH, {"query": "private search"})
    assert PATH in caplog.text
    assert TOKEN not in caplog.text and "private" not in caplog.text
