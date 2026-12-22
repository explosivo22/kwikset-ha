"""Checks for the CODING_STANDARDS.md rules that are patterns in the source.

Ruff can't express these, so they run as tests over the package's source and
schemas. Review is left with the rules that need judgement.
"""

import ast
from pathlib import Path

import probatio
import pytest

from custom_components.kwikset import config_flow
from homeassistant.const import CONF_CODE, CONF_PASSWORD

PACKAGE = Path(__file__).parent.parent / "custom_components" / "kwikset"
MODULES = sorted(PACKAGE.glob("*.py"))
LOG_LEVELS = frozenset({"debug", "info", "warning", "error", "exception", "critical"})

# Form fields whose values must stay out of validation errors (§8, §10)
SECRET_FIELDS = frozenset({CONF_PASSWORD, CONF_CODE})


def _log_message(node: ast.AST) -> str | None:
    """Return the message if ``node`` is ``_LOGGER.<level>("...", ...)``, else None."""
    if not (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "_LOGGER"
        and node.func.attr in LOG_LEVELS
        and node.args
    ):
        return None
    first = node.args[0]
    if isinstance(first, ast.Constant) and isinstance(first.value, str):
        return first.value
    return None


def _log_messages(path: Path) -> list[tuple[int, str]]:
    """Return each ``_LOGGER.<level>("...")`` message in a module, with its line."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [
        (node.lineno, message)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and (message := _log_message(node)) is not None
    ]


def test_log_messages_are_found() -> None:
    """The scan sees the package's log calls, so an empty result means none broke a rule."""
    assert any(_log_messages(path) for path in MODULES)


@pytest.mark.parametrize("path", MODULES, ids=lambda path: path.name)
def test_log_messages_follow_the_style(path: Path) -> None:
    """Messages don't repeat "Kwikset" or end with a period (§10)."""
    broken = [
        f"{path.name}:{line}: {message!r}"
        for line, message in _log_messages(path)
        if "kwikset" in message.lower() or message.rstrip().endswith(".")
    ]
    assert not broken


def _schemas() -> list[tuple[str, probatio.Schema]]:
    """Return every schema the config flow module defines at module level."""
    return [
        (name, value)
        for name, value in vars(config_flow).items()
        if isinstance(value, probatio.Schema)
    ]


def test_schemas_are_found() -> None:
    """The scan sees the flow's schemas, so the secret check below is not vacuous."""
    assert {name for name, _ in _schemas()} >= {"CREDENTIALS_SCHEMA", "MFA_SCHEMA"}


@pytest.mark.parametrize(
    ("name", "schema"), _schemas(), ids=[name for name, _ in _schemas()]
)
def test_secret_fields_are_marked_secret(name: str, schema: probatio.Schema) -> None:
    """A password or code field is wrapped in ``probatio.Secret`` (§8)."""
    unmarked = [
        str(key)
        for key in schema.schema
        if str(key) in SECRET_FIELDS and not isinstance(key.schema, probatio.Secret)
    ]
    assert not unmarked, f"{name} leaves {unmarked} out of probatio.Secret"
