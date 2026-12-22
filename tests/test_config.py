import pytest
from conftest import TOKEN, make_config

from jira_mcp.config import Config, ConfigError
from jira_mcp.policy import Mode


def test_defaults():
    config = make_config(JIRA_SITE_URL="https://example.atlassian.net/")
    assert config.site_url == "https://example.atlassian.net"
    assert config.mode is Mode.READ_WRITE


def test_missing_settings_are_named():
    with pytest.raises(ConfigError, match="JIRA_EMAIL, JIRA_API_TOKEN"):
        Config.from_env({"JIRA_SITE_URL": "https://x.atlassian.net"})


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("JIRA_SITE_URL", "http://example.atlassian.net"),
        ("JIRA_SITE_URL", "https://user@example.atlassian.net"),
        ("JIRA_SITE_URL", "https://example.atlassian.net/jira"),
        ("JIRA_SITE_URL", "https://example.atlassian.net:bad"),
        ("JIRA_MODE", "everything"),
        ("JIRA_TOKEN_TYPE", "oauth"),
        ("JIRA_CLOUD_ID", "../x"),
        ("JIRA_MAX_RETRY_WAIT", "-1"),
        ("JIRA_LOG_LEVEL", "loud"),
        ("JIRA_PROJECTS", "ABC"),
        ("JIRA_FILE_ROOT", "relative/folder"),
        ("JIRA_FILE_ROOT", "/does/not/exist"),
        ("JIRA_FILE_ROOT", "/"),
        ("JIRA_API_TOKEN", TOKEN + " with space"),
    ],
)
def test_invalid_values_name_the_setting_only(name, value):
    with pytest.raises(ConfigError, match=name) as error:
        make_config(**{name: value})
    assert TOKEN not in str(error.value)


def test_repr_hides_secrets():
    assert TOKEN not in repr(make_config())
