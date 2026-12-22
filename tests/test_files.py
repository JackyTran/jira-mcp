import os

import pytest

from jira_mcp import files
from jira_mcp.client import JiraError
from jira_mcp.files import create_download, read_upload, safe_name


@pytest.fixture
def root(tmp_path):
    (tmp_path / "secret.txt").write_text("secret")
    folder = tmp_path / "root"
    folder.mkdir()
    return folder.resolve()


def test_reads_relative_and_absolute_paths_inside(root):
    (root / "sub").mkdir()
    (root / "sub" / "a.txt").write_bytes(b"hi")
    assert read_upload(root, "sub/a.txt") == ("a.txt", b"hi")
    assert read_upload(root, str(root / "sub" / "a.txt")) == ("a.txt", b"hi")


@pytest.mark.parametrize("name", ["../secret.txt", "link.txt", "linked/secret.txt", "/etc/hosts"])
def test_never_reads_outside(root, name):
    (root / "link.txt").symlink_to(root.parent / "secret.txt")
    (root / "linked").symlink_to(root.parent, target_is_directory=True)
    with pytest.raises(JiraError, match="outside"):
        read_upload(root, name)


def test_sibling_folder_with_same_prefix_is_outside(root):
    sibling = root.parent / "root-other"
    sibling.mkdir()
    (sibling / "x").write_text("x")
    with pytest.raises(JiraError, match="outside"):
        read_upload(root, "../root-other/x")


@pytest.mark.parametrize("name", ["missing", ".", "bad\x00name"])
def test_not_a_file(root, name):
    with pytest.raises(JiraError):
        read_upload(root, name)


def test_upload_limit(root, monkeypatch):
    monkeypatch.setattr(files, "MAX_UPLOAD_BYTES", 3)
    (root / "big").write_bytes(b"1234")
    with pytest.raises(JiraError, match="limit"):
        read_upload(root, "big")


def test_download_never_replaces(root):
    (root / "a.tar.gz").write_text("mine")
    path, handle = create_download(root, "a.tar.gz")
    handle.close()
    assert path.name == "a (1).tar.gz"
    assert (root / "a.tar.gz").read_text() == "mine"


def test_download_does_not_follow_a_dangling_link(root):
    (root / "a.txt").symlink_to(root.parent / "planted")
    path, handle = create_download(root, "a.txt")
    handle.close()
    assert path.name == "a (1).txt" and not (root.parent / "planted").exists()


@pytest.mark.parametrize(
    ("wanted", "expected"),
    [
        ("report.pdf", "report.pdf"),
        ("../../x.txt", "x.txt"),
        ("..\\..\\x.txt", "x.txt"),
        ("/etc/passwd", "passwd"),
        (".mcp.json", "mcp.json"),
        ("..", "attachment"),
        ("", "attachment"),
        ("CON.txt", "attachment_CON.txt"),
        ("a\x00b:c.txt", "a_b_c.txt"),
        ("tệp tin.docx", "tệp tin.docx"),
        ("exe\u202efdp.x", "exe_fdp.x"),
    ],
)
def test_safe_name(wanted, expected):
    assert safe_name(wanted) == expected


def test_long_names_are_shortened(root):
    name = safe_name("é" * 300 + ".pdf")
    assert len(os.fsencode(name)) <= 200 and name.endswith(".pdf")
    create_download(root, name)[1].close()
