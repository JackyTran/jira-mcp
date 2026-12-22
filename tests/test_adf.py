import pytest

from jira_mcp.adf import from_markdown, to_markdown


def para(*content):
    return {"type": "paragraph", "content": list(content)}


def text(value, *marks):
    node = {"type": "text", "text": value}
    if marks:
        node["marks"] = [{"type": m} for m in marks]
    return node


def doc(*content):
    return {"type": "doc", "version": 1, "content": list(content)}


@pytest.mark.parametrize(
    "source",
    [
        "Hello **bold** and *italic* and ~~gone~~ and `code`",
        "# Title\n\nBody",
        "- one\n- two\n\n  - nested\n- three",
        "3. three\n4. four",
        "0. zero",
        "- a\n\n* b",
        "```python\nx = 1\n\n- not a list\n```",
        "> quoted\n>\n> more",
        "| a | b |\n| --- | --- |\n| 1 | **2** |",
        "[site](https://example.com/a_b)",
        "https://example.com/a_b_c",
        "[@Ann Lee](accountid:712020:abc-def)",
        "one\\\ntwo",
        "---",
        "snake_case and 2 \\* 3 and \\[x\\]",
        "\\# not a heading",
        "1\\. not a list",
        "***both***",
        "- item\n\n  ```\n  code\n  ```",
        "",
    ],
)
def test_round_trip(source):
    markdown, lost = to_markdown(from_markdown(source))
    assert (markdown, lost) == (source, [])


@pytest.mark.parametrize(
    "literal",
    [
        "*",
        "a * b * c",
        "_x_",
        "# x",
        "- x",
        "+ x",
        "1. x",
        "> x",
        "`x`",
        "[a](b)",
        "~~x~~",
        "\\",
        "&amp;",
        "a|b",
        "===",
        "<b>x</b>",
        "x_",
    ],
)
def test_literal_text_survives(literal):
    markdown, lost = to_markdown(doc(para(text(literal))))
    assert lost == []
    assert from_markdown(markdown) == doc(para(text(literal)))


def test_emphasis_with_outer_spaces():
    markdown, _ = to_markdown(doc(para(text("a"), text(" b ", "strong"), text("c"))))
    assert markdown == "a **b** c"


def test_single_newline_is_kept():
    assert from_markdown("a\nb")["content"][0]["content"][1] == {"type": "hardBreak"}


def test_bare_url_is_linked_without_trailing_punctuation():
    nodes = from_markdown("See https://example.com/x.")["content"][0]["content"]
    assert nodes[1]["text"] == "https://example.com/x"
    assert nodes[1]["marks"][0]["attrs"]["href"] == "https://example.com/x"
    assert nodes[2] == {"type": "text", "text": "."}


def test_relative_link_becomes_text():
    nodes = from_markdown("[doc](./a.md)")["content"][0]["content"]
    assert nodes == [text("doc"), text(" (./a.md)")]


def test_lists_and_quotes_hold_only_blocks_adf_allows():
    source = "- # Head\n\n  > quote\n\n  | a | b |\n  | - | - |\n  | 1 | 2 |\n-\n\n> # H\n>\n> ---"
    allowed = {"paragraph", "bulletList", "orderedList", "codeBlock"}

    def check(node):
        if node["type"] in ("listItem", "blockquote"):
            assert node["content"], node
            assert {c["type"] for c in node["content"]} <= allowed
        if node["type"] == "text":
            assert node["text"]
        for child in node.get("content", []):
            check(child)

    check(from_markdown(source))


@pytest.mark.parametrize(
    ("node", "lost"),
    [
        ({"type": "panel", "attrs": {"panelType": "info"}, "content": [para(text("hi"))]}, "panel"),
        ({"type": "mediaSingle", "content": [{"type": "media", "attrs": {}}]}, "media"),
        (para(text("x", "textColor")), "textColor"),
        (para({"type": "status", "attrs": {"text": "DONE"}}), "status"),
        (
            {
                "type": "taskList",
                "content": [
                    {"type": "taskItem", "attrs": {"state": "DONE"}, "content": [text("t")]}
                ],
            },
            "taskList",
        ),
        (
            {
                "type": "table",
                "content": [
                    {
                        "type": "tableRow",
                        "content": [
                            {
                                "type": "tableHeader",
                                "attrs": {"colspan": 2},
                                "content": [para(text("a"))],
                            }
                        ],
                    }
                ],
            },
            "merged table cells",
        ),
    ],
)
def test_unsupported_content_is_reported(node, lost):
    markdown, found = to_markdown(doc(node))
    assert lost in found
    assert markdown


def test_non_adf_values():
    assert to_markdown(None) == ("", [])
    assert to_markdown("plain") == ("plain", [])
