"""Convert between Markdown and Atlassian Document Format (ADF)."""

import re
from typing import Any
from urllib.parse import unquote

from markdown_it import MarkdownIt
from markdown_it.tree import SyntaxTreeNode

Node = dict[str, Any]

_parser = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])
_URL = re.compile(r"https?://[^\s<>]*[^\s<>.,;:!?'\")\]}]")
_MENTION = "accountid:"


# --- Markdown to ADF ---------------------------------------------------------


def from_markdown(text: str) -> Node:
    root = SyntaxTreeNode(_parser.parse(text))
    content = _blocks(root.children, nested=False)
    return {"type": "doc", "version": 1, "content": content or [_paragraph([])]}


def _paragraph(content: list[Node]) -> Node:
    return {"type": "paragraph", "content": content}


def _blocks(nodes: list[SyntaxTreeNode], nested: bool) -> list[Node]:
    """Convert block nodes.

    ADF permits only paragraphs, lists and code blocks inside list items and
    quotes, so when ``nested`` other blocks are reduced to those.
    """
    out: list[Node] = []
    for node in nodes:
        kind = node.type
        if kind == "paragraph":
            out.append(_paragraph(_inline_of(node)))
        elif kind == "heading":
            if nested:
                out.append(_paragraph(_inline_of(node, [{"type": "strong"}])))
            else:
                level = int(node.tag[1])
                out.append(
                    {"type": "heading", "attrs": {"level": level}, "content": _inline_of(node)}
                )
        elif kind in ("fence", "code_block"):
            block: Node = {"type": "codeBlock"}
            language = node.info.split()[0] if node.info.strip() else ""
            if language:
                block["attrs"] = {"language": language}
            if code := node.content.removesuffix("\n"):
                block["content"] = [{"type": "text", "text": code}]
            out.append(block)
        elif kind in ("bullet_list", "ordered_list"):
            out.append(_list(node))
        elif kind == "blockquote":
            inner = _blocks(node.children, nested=True)
            if nested:
                out += inner
            else:
                out.append({"type": "blockquote", "content": inner or [_paragraph([])]})
        elif kind == "hr":
            if not nested:
                out.append({"type": "rule"})
        elif kind == "table":
            out += _table(node, nested)
        else:
            out.append(_paragraph([{"type": "text", "text": node.content}] if node.content else []))
    return out


def _list(node: SyntaxTreeNode) -> Node:
    items: list[Node] = []
    for item in node.children:
        content = _blocks(item.children, nested=True)
        if not content or content[0]["type"] not in ("paragraph", "codeBlock"):
            content.insert(0, _paragraph([]))
        items.append({"type": "listItem", "content": content})
    if node.type == "bullet_list":
        return {"type": "bulletList", "content": items}
    start = int(node.attrs.get("start", 1))
    return {"type": "orderedList", "attrs": {"order": start}, "content": items}


def _table(node: SyntaxTreeNode, nested: bool) -> list[Node]:
    rows = [row for section in node.children for row in section.children]
    if nested:
        flat: list[Node] = []
        for row in rows:
            line: list[Node] = []
            for index, cell in enumerate(row.children):
                if index:
                    line.append({"type": "text", "text": " | "})
                line += _inline_of(cell)
            flat.append(_paragraph(line))
        return flat
    return [
        {
            "type": "table",
            "content": [
                {
                    "type": "tableRow",
                    "content": [
                        {
                            "type": "tableHeader" if cell.type == "th" else "tableCell",
                            "content": [_paragraph(_inline_of(cell))],
                        }
                        for cell in row.children
                    ],
                }
                for row in rows
            ],
        }
    ]


def _inline_of(node: SyntaxTreeNode, marks: list[Node] | None = None) -> list[Node]:
    out: list[Node] = []
    for child in node.children:
        out += _inline(child.children, marks or [])
    return out


def _text(text: str, marks: list[Node]) -> Node:
    node: Node = {"type": "text", "text": text}
    if marks:
        node["marks"] = [dict(mark) for mark in marks]
    return node


def _with(marks: list[Node], mark: Node) -> list[Node]:
    return marks if any(m["type"] == mark["type"] for m in marks) else [*marks, mark]


def _inline(nodes: list[SyntaxTreeNode], marks: list[Node]) -> list[Node]:
    out: list[Node] = []
    for node in nodes:
        kind = node.type
        if kind == "text":
            out += _linkify(node.content, marks)
        elif kind == "code_inline":
            # ADF allows the code mark to combine only with a link.
            links = [m for m in marks if m["type"] == "link"]
            out.append(_text(node.content, [*links, {"type": "code"}]))
        elif kind in ("softbreak", "hardbreak"):
            # Like GitHub comments, keep single newlines as line breaks.
            out.append({"type": "hardBreak"})
        elif kind in ("strong", "em"):
            out += _inline(node.children, _with(marks, {"type": kind}))
        elif kind == "s":
            out += _inline(node.children, _with(marks, {"type": "strike"}))
        elif kind == "link":
            out += _link(str(node.attrs.get("href", "")), node, marks)
        elif kind == "image":
            source = str(node.attrs.get("src", ""))
            label = node.content or source
            if label:
                out.append(_text(label, _href(marks, source)))
        elif node.content:
            out.append(_text(node.content, marks))
    return out


def _href(marks: list[Node], href: str) -> list[Node]:
    if not href.startswith(("http://", "https://", "mailto:")):
        return marks
    return _with(marks, {"type": "link", "attrs": {"href": href}})


def _link(href: str, node: SyntaxTreeNode, marks: list[Node]) -> list[Node]:
    if href.startswith(_MENTION):
        label = "".join(n.content for n in node.walk() if n.type == "text")
        account_id = unquote(href.removeprefix(_MENTION))
        return [{"type": "mention", "attrs": {"id": account_id, "text": label}}]
    with_link = _href(marks, href)
    out = _inline(node.children, with_link)
    if with_link is marks and href:
        # Jira rejects relative links, so keep the target as plain text.
        out.append(_text(f" ({href})", marks))
    return out


def _linkify(text: str, marks: list[Node]) -> list[Node]:
    if any(m["type"] == "link" for m in marks):
        return [_text(text, marks)] if text else []
    out: list[Node] = []
    position = 0
    for match in _URL.finditer(text):
        if match.start() > position:
            out.append(_text(text[position : match.start()], marks))
        out.append(_text(match.group(), _href(marks, match.group())))
        position = match.end()
    if position < len(text):
        out.append(_text(text[position:], marks))
    return out


# --- ADF to Markdown ---------------------------------------------------------


def is_adf(value: Any) -> bool:
    return isinstance(value, dict) and value.get("type") == "doc" and "content" in value


def to_markdown(doc: Any) -> tuple[str, list[str]]:
    """Return Markdown, plus the names of any features Markdown cannot preserve."""
    if not is_adf(doc):
        return ("" if doc is None else str(doc)), []
    writer = _Writer()
    text = writer.blocks(doc["content"])
    return text.strip("\n"), sorted(writer.lost)


class _Writer:
    def __init__(self) -> None:
        self.lost: set[str] = set()

    def blocks(self, nodes: list[Node]) -> str:
        parts: list[str] = []
        previous = ""
        alternate = False
        for node in nodes:
            kind = str(node.get("type"))
            # Two lists in a row merge into one unless their markers differ.
            alternate = kind == previous and not alternate
            text = self.block(node, alternate)
            if text:
                parts.append(text)
                previous = kind
        return "\n\n".join(parts)

    def block(self, node: Node, alternate: bool = False) -> str:
        kind = str(node.get("type"))
        content: list[Node] = node.get("content") or []
        attrs: Node = node.get("attrs") or {}
        for mark in node.get("marks") or []:
            self.lost.add(str(mark.get("type")))
        if kind == "paragraph":
            while content and content[-1].get("type") == "hardBreak":
                content = content[:-1]
            return _escape_line_starts(self.inline(content))
        if kind == "heading":
            text = self.inline(content).replace("\\\n", " ")
            return f"{'#' * int(attrs.get('level', 1))} {text}"
        if kind == "codeBlock":
            code = "".join(str(n.get("text", "")) for n in content)
            fence = _fence(code, 3)
            return f"{fence}{attrs.get('language') or ''}\n{code}\n{fence}"
        if kind == "blockquote":
            return _prefix(self.blocks(content), "> ", "> ")
        if kind == "rule":
            return "---"
        if kind in ("bulletList", "orderedList"):
            start = int(attrs.get("order", 1))
            lines = []
            for index, item in enumerate(content):
                if kind == "bulletList":
                    marker = "* " if alternate else "- "
                else:
                    marker = f"{start + index}{')' if alternate else '.'} "
                body = self.blocks(item.get("content") or [])
                lines.append(_prefix(body, marker, " " * len(marker)))
            return "\n".join(lines)
        if kind == "table":
            return self.table(node)
        self.lost.add(kind)
        if kind in ("taskList", "decisionList"):
            lines = []
            for item in content:
                state = (item.get("attrs") or {}).get("state")
                if item.get("type") == kind:
                    lines.append(_prefix(self.block(item), "  ", "  "))
                else:
                    box = "[x]" if state in ("DONE", "DECIDED") else "[ ]"
                    lines.append(f"- {box} {self.inline(item.get('content') or [])}")
            return "\n".join(lines)
        label = attrs.get("title") or attrs.get("panelType") or attrs.get("alt") or ""
        marker = f"[unsupported: {kind}{f' {label}' if label else ''}]"
        inner = self.blocks(content)
        return f"{marker}\n\n{inner}" if inner else marker

    def table(self, node: Node) -> str:
        rows: list[list[str]] = []
        for index, row in enumerate(node.get("content") or []):
            cells = []
            for cell in row.get("content") or []:
                attrs = cell.get("attrs") or {}
                blocks = cell.get("content") or []
                header = cell.get("type") == "tableHeader"
                if (attrs.get("colspan") or 1) > 1 or (attrs.get("rowspan") or 1) > 1:
                    self.lost.add("merged table cells")
                if attrs.get("background"):
                    self.lost.add("table cell colour")
                if header != (index == 0):
                    self.lost.add("table header layout")
                if len(blocks) > 1 or any(b.get("type") != "paragraph" for b in blocks):
                    self.lost.add("complex table cells")
                text = self.blocks(blocks)
                if "\n" in text:
                    self.lost.add("complex table cells")
                cells.append(re.sub(r"\\?\n+", " ", text).replace("|", "\\|"))
            rows.append(cells)
        if not rows:
            return ""
        width = max(len(row) for row in rows)
        lines = ["| " + " | ".join(row + [""] * (width - len(row))) + " |" for row in rows]
        lines.insert(1, "|" + " --- |" * width)
        return "\n".join(lines)

    def inline(self, nodes: list[Node]) -> str:
        merged: list[Node] = []
        for node in nodes:
            if (
                merged
                and node.get("type") == merged[-1].get("type") == "text"
                and (node.get("marks") or []) == (merged[-1].get("marks") or [])
            ):
                merged[-1] = {**node, "text": merged[-1]["text"] + node["text"]}
            else:
                merged.append(node)
        return "".join(self.inline_node(node) for node in merged)

    def inline_node(self, node: Node) -> str:
        kind = str(node.get("type"))
        attrs: Node = node.get("attrs") or {}
        if kind == "text":
            return self.text(str(node.get("text", "")), node.get("marks") or [])
        if kind == "hardBreak":
            return "\\\n"
        if kind == "mention":
            label = str(attrs.get("text") or "@user")
            return f"[{_escape(label)}]({_MENTION}{attrs.get('id', '')})"
        if kind == "emoji":
            return str(attrs.get("text") or attrs.get("shortName") or "")
        if kind == "inlineCard" and attrs.get("url"):
            return str(attrs["url"])
        self.lost.add(kind)
        label = attrs.get("text") or attrs.get("timestamp") or attrs.get("alt") or ""
        return f"[unsupported: {kind}{f' {label}' if label else ''}]"

    def text(self, text: str, marks: list[Node]) -> str:
        by_type = {str(mark.get("type")): mark for mark in marks}
        self.lost |= by_type.keys() - {"strong", "em", "strike", "code", "link"}
        if "code" in by_type:
            fence = _fence(text, 1)
            pad = " " if text.startswith("`") or text.endswith("`") else ""
            out = f"{fence}{pad}{text}{pad}{fence}"
            before = after = ""
        else:
            stripped = text.strip()
            if not stripped:
                return text
            # Markdown emphasis cannot begin or end with a space.
            start = text.index(stripped)
            before, after = text[:start], text[start + len(stripped) :]
            href = ((by_type.get("link") or {}).get("attrs") or {}).get("href")
            if href == text and len(by_type) == 1:
                return text
            out = _escape(stripped)
            for name, wrap in (("strike", "~~"), ("em", "*"), ("strong", "**")):
                if name in by_type:
                    out = f"{wrap}{out}{wrap}"
        if "link" in by_type:
            href = str((by_type["link"].get("attrs") or {}).get("href", ""))
            href = href.replace(" ", "%20").replace("(", "%28").replace(")", "%29")
            out = f"[{out}]({href})"
        return before + out + after


def _escape(text: str) -> str:
    text = re.sub(r"([\\`*\[\]])", r"\\\1", text).replace("~~", "\\~\\~")
    # Underscores inside a word, as in snake_case, are already literal.
    text = re.sub(r"(?<!\w)_|_(?!\w)", r"\\_", text)
    return re.sub(r"&(?=#?\w+;)", r"\\&", text)


def _escape_line_starts(text: str) -> str:
    text = re.sub(r"(?m)^(\s*)([#>+-]|=+\s*$)", r"\1\\\2", text)
    return re.sub(r"(?m)^(\s*\d+)([.)])(?=\s|$)", r"\1\\\2", text)


def _fence(text: str, minimum: int) -> str:
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    return "`" * (max(minimum, longest + 1) if longest >= minimum or minimum == 1 else minimum)


def _prefix(text: str, first: str, rest: str) -> str:
    lines = text.split("\n")
    out = [first + lines[0]]
    # Blank lines keep a quote's ">" but no trailing space.
    out += [rest + line if line else rest.rstrip() for line in lines[1:]]
    return "\n".join(out)
