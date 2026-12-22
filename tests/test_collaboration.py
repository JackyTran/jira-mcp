import httpx
import pytest
from conftest import Seq

from jira_mcp.adf import from_markdown

API = "/rest/api/3"
ANN = {"accountId": "a1", "displayName": "Ann", "accountType": "atlassian"}
BOB = {"accountId": "b1", "displayName": "Bob", "accountType": "atlassian"}
BLOCKS = {"id": "1", "name": "Blocks", "outward": "blocks", "inward": "is blocked by"}
RELATES = {"id": "2", "name": "Relates", "outward": "relates to", "inward": "relates to"}
PANEL = {"type": "doc", "version": 1, "content": [{"type": "panel", "content": []}]}


@pytest.fixture
def links(fake):
    """A Jira that stores links the way it documents them."""
    stored = []

    def create(request):
        body = fake.sent("POST", "/issueLink")[-1]
        kind = next(t for t in (BLOCKS, RELATES) if t["id"] == body["type"]["id"])
        stored.append((kind, body["inwardIssue"]["key"], body["outwardIssue"]["key"]))
        return 201, None

    def read(request):
        key = request.url.path.rsplit("/", 1)[-1]
        shown = []
        for number, (kind, source, target) in enumerate(stored):
            if key == source:
                shown.append({"id": str(number), "type": kind, "outwardIssue": {"key": target}})
            elif key == target:
                shown.append({"id": str(number), "type": kind, "inwardIssue": {"key": source}})
        return {"key": key, "fields": {"issuelinks": shown}}

    fake.on("GET", f"{API}/issueLinkType", {"issueLinkTypes": [BLOCKS, RELATES]})
    fake.on("POST", f"{API}/issueLink", create)
    fake.on("GET", f"{API}/issue/ABC-\\d+", read)
    return stored


@pytest.mark.parametrize(
    ("relation", "source", "target"),
    [("blocks", "ABC-1", "ABC-2"), ("Is  blocked by", "ABC-2", "ABC-1")],
)
async def test_link_direction(call, links, relation, source, target):
    error, data = await call(
        "jira_link_issues", issue="ABC-1", relation=relation, other_issue="abc-2"
    )
    assert not error and data["link_id"] == "0"
    assert links == [(BLOCKS, source, target)]
    _, shown = await call("jira_get_issue", issue="ABC-1")
    assert shown["issuelinks"][0]["relation"] == " ".join(relation.lower().split())


async def test_symmetric_and_unknown_relations(call, links, fake):
    args = {"issue": "ABC-1", "other_issue": "ABC-2"}
    assert (await call("jira_link_issues", relation="relates to", **args))[1]["link_id"] == "0"
    error, text = await call("jira_link_issues", relation="likes", **args)
    assert error and "blocks / is blocked by; relates to" in text and len(links) == 1


async def test_reversed_link_is_reported(call, links, fake):
    shown = {"id": "9", "type": BLOCKS, "inwardIssue": {"key": "ABC-2"}}
    fake.on("GET", f"{API}/issue/ABC-1", {"fields": {"issuelinks": [shown]}})
    error, text = await call(
        "jira_link_issues", issue="ABC-1", relation="blocks", other_issue="ABC-2"
    )
    assert error and "opposite direction (link 9)" in text


async def test_failed_read_back_still_reports_the_link(call, links, fake):
    fake.on("GET", f"{API}/issue/ABC-1", {}, status=403)
    error, data = await call(
        "jira_link_issues", issue="ABC-1", relation="blocks", other_issue="ABC-2"
    )
    assert not error and "Link created" in data["note"]


async def test_unlink_and_web_link(call, fake):
    link = {
        "id": "5",
        "type": BLOCKS,
        "inwardIssue": {"key": "A-1"},
        "outwardIssue": {"key": "A-2"},
    }
    fake.on("GET", f"{API}/issueLink/5", link)
    fake.on("DELETE", f"{API}/issueLink/5")
    fake.on("POST", f"{API}/issue/A-1/remotelink", {"id": 7}, status=201)
    assert (await call("jira_unlink_issues", "full", link_id="5"))[1]["issues"] == ["A-1", "A-2"]
    _, data = await call("jira_add_web_link", issue="A-1", url="https://a.test/x", title="T")
    assert data["web_link_id"] == 7
    assert (await call("jira_add_web_link", issue="A-1", url="javascript:x", title="T"))[0]


WORKLOG = f"{API}/issue/ABC-1/worklog"


async def test_add_worklog_uses_the_users_time_zone(call, fake):
    fake.on("GET", f"{API}/myself", {**ANN, "timeZone": "Asia/Ho_Chi_Minh"})
    fake.on("POST", WORKLOG, {"id": "3", "timeSpent": "3h"}, status=201)
    await call(
        "jira_add_worklog", issue="ABC-1", time_spent="3h", started="2026-01-31T09:30", comment="c"
    )
    assert fake.sent("POST")[0] == {
        "timeSpent": "3h",
        "started": "2026-01-31T09:30:00.000+0700",
        "comment": from_markdown("c"),
    }
    assert dict(fake.requests[-1].url.params) == {"adjustEstimate": "auto"}
    await call("jira_add_worklog", issue="ABC-1", time_spent="1d 4h", remaining_estimate="2h")
    assert fake.sent("POST")[1] == {"timeSpent": "1d 4h"}
    assert dict(fake.requests[-1].url.params) == {"adjustEstimate": "new", "newEstimate": "2h"}


@pytest.mark.parametrize(
    "bad", [{"time_spent": "soon"}, {"time_spent": "1h", "started": "yesterday"}]
)
async def test_bad_worklog_input(call, fake, bad):
    assert (await call("jira_add_worklog", issue="ABC-1", **bad))[0]
    assert fake.sent("POST") == []


async def test_time_without_a_known_zone_is_refused(call, fake):
    fake.on("GET", f"{API}/myself", ANN)
    error, text = await call(
        "jira_add_worklog", issue="ABC-1", time_spent="1h", started="2026-01-31"
    )
    assert error and "offset" in text


async def test_add_worklog_is_not_repeated_after_a_timeout(call, fake):
    fake.on("POST", WORKLOG, httpx.ReadTimeout("x"))
    error, text = await call("jira_add_worklog", issue="ABC-1", time_spent="1h")
    assert error and "unknown" in text and len(fake.sent("POST")) == 1


async def test_update_worklog_keeps_what_was_not_given(call, fake):
    current = {
        "id": "3",
        "started": "2026-01-01T00:00:00.000+0000",
        "timeSpentSeconds": 3600,
        "comment": PANEL,
        "visibility": {"type": "role", "value": "Dev"},
    }
    fake.on("GET", f"{WORKLOG}/3", current)
    fake.on("PUT", f"{WORKLOG}/3", {"timeSpent": "2h"})
    await call("jira_update_worklog", issue="ABC-1", worklog_id="3", time_spent="2h")
    expected = {k: current[k] for k in ("started", "comment", "visibility")}
    assert fake.sent("PUT")[0] == {**expected, "timeSpent": "2h"}

    error, text = await call("jira_update_worklog", issue="ABC-1", worklog_id="3", comment="x")
    assert error and "panel" in text
    await call(
        "jira_update_worklog",
        issue="ABC-1",
        worklog_id="3",
        comment="x",
        overwrite_rich_content=True,
    )
    assert fake.sent("PUT")[1]["timeSpentSeconds"] == 3600
    assert (await call("jira_update_worklog", issue="ABC-1", worklog_id="3"))[0]


async def test_list_and_delete_worklog(call, fake):
    entry = {"id": "3", "author": ANN, "timeSpent": "1h", "timeSpentSeconds": 3600}
    fake.on("GET", WORKLOG, {"worklogs": [entry], "total": 1})
    fake.on("DELETE", f"{WORKLOG}/3")
    _, data = await call("jira_list_worklogs", issue="ABC-1")
    assert data["worklogs"][0]["seconds"] == 3600 and not data["has_more"]
    error, _ = await call(
        "jira_delete_worklog", "full", issue="ABC-1", worklog_id="3", remaining_estimate="leave"
    )
    assert not error and fake.requests[-1].url.params["adjustEstimate"] == "leave"


INFO = {"id": 9, "filename": "../data.bin", "size": 5, "mimeType": "x/y"}


async def test_attachment_round_trip(call, fake, tmp_path):
    content = bytes(range(256)) * 50
    (tmp_path / "files" / "tệp.bin").write_bytes(content)
    fake.on("POST", f"{API}/issue/ABC-1/attachments", [{**INFO, "id": "9"}])
    error, data = await call("jira_upload_attachment", issue="ABC-1", file="tệp.bin")
    assert not error and data["attached"][0]["id"] == "9"
    request = fake.requests[-1]
    assert request.headers["x-atlassian-token"] == "no-check"
    assert content in request.content and b'name="file"' in request.content

    fake.on("GET", f"{API}/attachment/9", {**INFO, "size": len(content)})
    fake.on("GET", f"{API}/attachment/content/9", httpx.Response(200, content=content))
    error, data = await call("jira_download_attachment", "read-only", attachment_id="9")
    assert not error
    assert fake.requests[-1].url.params["redirect"] == "false"
    saved = tmp_path / "files" / "data.bin"
    assert data["saved_to"] == str(saved.resolve()) and saved.read_bytes() == content


class Broken(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b"partial"
        raise httpx.ReadError("x")


async def test_interrupted_download_restarts_cleanly(call, fake, tmp_path):
    fake.on("GET", f"{API}/attachment/9", INFO)
    replies = Seq([httpx.Response(200, stream=Broken()), httpx.Response(200, content=b"12345")])
    fake.on("GET", f"{API}/attachment/content/9", replies)
    assert not (await call("jira_download_attachment", attachment_id="9"))[0]
    assert (tmp_path / "files" / "data.bin").read_bytes() == b"12345"


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(200, content=b"123"),
        httpx.Response(403, json={}),
        httpx.Response(303, headers={"location": "https://elsewhere.test/"}),
    ],
)
async def test_failed_download_leaves_no_file(call, fake, tmp_path, reply):
    fake.on("GET", f"{API}/attachment/9", INFO)
    fake.on("GET", f"{API}/attachment/content/9", reply)
    assert (await call("jira_download_attachment", attachment_id="9"))[0]
    assert list((tmp_path / "files").iterdir()) == []


async def test_upload_outside_the_folder_sends_nothing(call, fake, tmp_path):
    (tmp_path / "secret").write_text("x")
    error, text = await call("jira_upload_attachment", issue="ABC-1", file="../secret")
    assert error and "outside" in text and fake.requests == []


async def test_delete_attachment(call, fake):
    fake.on("GET", f"{API}/attachment/9", INFO)
    fake.on("DELETE", f"{API}/attachment/9")
    assert not (await call("jira_delete_attachment", "full", attachment_id="9"))[0]


WATCHERS = f"{API}/issue/ABC-1/watchers"


def search(request):
    return [u for u in (ANN, BOB) if u["displayName"] == request.url.params["query"]]


async def test_watchers(call, fake):
    fake.on("GET", f"{API}/user/search", search)
    fake.on("GET", WATCHERS, {"watchCount": 1, "watchers": [ANN]})
    fake.on("POST", WATCHERS)
    fake.on("DELETE", WATCHERS)
    error, data = await call("jira_update_watchers", issue="ABC-1", add=["Ann"], remove=["Bob"])
    assert not error and data["watchers"] == [{"name": "Ann", "accountId": "a1"}]
    assert fake.sent("POST") == ["a1"]
    deleted = next(r for r in fake.requests if r.method == "DELETE")
    assert dict(deleted.url.params) == {"accountId": "b1"}


async def test_watcher_errors(call, fake):
    fake.on("GET", f"{API}/user/search", search)
    fake.on("POST", WATCHERS)
    fake.on("DELETE", WATCHERS, {}, status=403)
    error, _ = await call("jira_update_watchers", issue="ABC-1", add=["Ann", "Nobody"])
    assert error and fake.sent("POST") == []
    error, text = await call("jira_update_watchers", issue="ABC-1", add=["Ann"], remove=["Bob"])
    assert error and "Already applied: added Ann" in text
    assert (await call("jira_update_watchers", issue="ABC-1", add=["Ann"], remove=["Ann"]))[0]
    assert (await call("jira_update_watchers", issue="ABC-1"))[0]
