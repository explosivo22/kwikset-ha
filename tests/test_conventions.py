"""Checks for the CODING_STANDARDS.md rules that are patterns in the source.

Ruff can't express these, so they run as tests over the package's source and
schemas. Review is left with the rules that need judgement.
"""

import ast
import itertools
import json
from pathlib import Path
import re

import probatio
import pytest

from custom_components.kwikset import config_flow, services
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
    """Return every schema the config flow and actions define at module level."""
    return [
        (name, value)
        for module in (config_flow, services)
        for name, value in vars(module).items()
        if isinstance(value, probatio.Schema)
    ]


def test_schemas_are_found() -> None:
    """The scan sees the flow's and actions' schemas, so the check below is not vacuous."""
    assert {name for name, _ in _schemas()} >= {
        "CREDENTIALS_SCHEMA",
        "MFA_SCHEMA",
        "CREATE_ACCESS_CODE_SCHEMA",
        "SET_ACCESS_CODE_ENABLED_SCHEMA",
    }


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


# Calls that start work Home Assistant doesn't tie to the config entry, so unloading
# leaves it running (§5), as (object name, attribute)
UNTIED_TASKS = frozenset(
    {
        ("asyncio", "create_task"),
        ("hass", "async_create_task"),
        ("hass", "async_create_background_task"),
    }
)

# Identifiers GLOSSARY.md's Avoid lists rule out, as whole words of a snake_case name
AVOIDED_WORDS = frozenset({"status", "passcode", "usercode"})
AVOIDED_PHRASES = (("user", "code"), ("home", "user"), ("door", "status"))
# Names that hold the term the glossary prefers: lock_status is "Lock status"
GLOSSARY_NAMES = frozenset({"lock_status", "LockStatus"})


def _owner_name(node: ast.expr) -> str | None:
    """Return the last name in ``a.b.owner``, or None for anything else."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _untied_tasks(source: str) -> list[str]:
    """Return each call in ``source`` that starts background work outside the entry."""
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if (
            isinstance(func, ast.Attribute)
            and (_owner_name(func.value), func.attr) in UNTIED_TASKS
        ):
            found.append(f"{node.lineno}: {_owner_name(func.value)}.{func.attr}")
        if (
            isinstance(func, ast.Name)
            and func.id == "Debouncer"
            and any(
                keyword.arg == "background"
                and isinstance(keyword.value, ast.Constant)
                and keyword.value.value is True
                for keyword in node.keywords
            )
        ):
            found.append(f"{node.lineno}: Debouncer(background=True)")
    return found


def _avoided(name: str) -> bool:
    """Return whether an identifier uses a word or phrase the glossary avoids."""
    if name in GLOSSARY_NAMES:
        return False
    words = name.lower().strip("_").split("_")
    pairs = set(itertools.pairwise(words))
    return bool(AVOIDED_WORDS & set(words) and "lock" not in words) or any(
        pair in pairs for pair in AVOIDED_PHRASES
    )


def _avoided_identifiers(source: str) -> list[str]:
    """Return each name ``source`` binds (variable, argument, function, class)."""
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            name, line = node.id, node.lineno
        elif isinstance(node, ast.arg):
            name, line = node.arg, node.lineno
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            name, line = node.name, node.lineno
        else:
            continue
        if _avoided(name):
            found.append(f"{line}: {name}")
    return found


@pytest.mark.parametrize("path", MODULES, ids=lambda path: path.name)
def test_background_work_belongs_to_the_entry(path: Path) -> None:
    """Background work runs through ``entry.async_create_background_task`` (§5).

    ``Debouncer(background=True)`` starts its function with HA's own background task,
    so a debounced function hands its work to the entry instead.
    """
    assert not _untied_tasks(path.read_text(encoding="utf-8"))


def test_untied_tasks_are_found() -> None:
    """The scan sees each banned call, so a clean module really uses none."""
    source = (
        "asyncio.create_task(x())\n"
        "self.hass.async_create_task(x())\n"
        "hass.async_create_background_task(x(), 'n')\n"
        "Debouncer(hass, log, cooldown=1, immediate=False, background=True)\n"
        "entry.async_create_background_task(hass, x(), 'n')\n"
    )
    assert len(_untied_tasks(source)) == 4


@pytest.mark.parametrize("path", MODULES, ids=lambda path: path.name)
def test_names_follow_the_glossary(path: Path) -> None:
    """Names use GLOSSARY.md's terms, not its Avoid words (``status`` → ``lock_status``)."""
    assert not _avoided_identifiers(path.read_text(encoding="utf-8"))


def test_avoided_identifiers_are_found() -> None:
    """The scan flags avoided names and passes the glossary's own terms."""
    source = (
        "status = 1\n"
        "def f(home_user_count, lock_status, door_status): ...\n"
        "class Passcode: ...\n"
        "last_status_at = 2\n"
    )
    assert {line.split(": ")[1] for line in _avoided_identifiers(source)} == {
        "status",
        "Passcode",
        "last_status_at",
        "home_user_count",
        "door_status",
    }


# Words GLOSSARY.md's Avoid lists rule out of user-facing text (strings.json's English,
# services.yaml's examples, README.md). MIGRATION.md and CHANGELOG.md are left out: they
# quote 0.8's names, such as "Home user count". Only those no correct sentence needs: "account", "device",
# "member" (an access level) and "PIN" have right uses and are left to review.
AVOIDED_TEXT = (
    "guest",
    "passcode",
    "user code",
    "home user",
    "door status",
    "lock state",
    "tracked code",
)


def _user_texts() -> list[tuple[str, str]]:
    """Return each user-facing text with where it is: strings.json, services.yaml, README."""
    texts: list[tuple[str, str]] = []

    def walk(where: str, node: object) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                walk(f"{where}.{key}", value)
        elif isinstance(node, str):
            texts.append((where, node))

    walk("strings", json.loads((PACKAGE / "strings.json").read_text(encoding="utf-8")))
    services_yaml = (PACKAGE / "services.yaml").read_text(encoding="utf-8")
    texts += [
        (f"services.yaml:{number}", line)
        for number, line in enumerate(services_yaml.splitlines(), 1)
        if line.strip().startswith("example:")
    ]
    readme = (PACKAGE.parent.parent / "README.md").read_text(encoding="utf-8")
    texts += [
        (f"README.md:{number}", line)
        for number, line in enumerate(readme.splitlines(), 1)
    ]
    return texts


def _avoided_in(text: str) -> list[str]:
    """Return each avoided word or phrase in a text, matched as whole words."""
    return [
        word
        for word in AVOIDED_TEXT
        if re.search(rf"\b{re.escape(word)}\b", text, re.IGNORECASE)
    ]


def test_user_text_follows_the_glossary() -> None:
    """Names, descriptions, messages and examples avoid GLOSSARY.md's Avoid words."""
    texts = _user_texts()
    assert any(where.startswith("services.yaml") for where, _ in texts)
    assert any(where.startswith("README.md") for where, _ in texts)
    found = [
        f"{where}: {words}" for where, text in texts if (words := _avoided_in(text))
    ]
    assert not found


def test_avoided_text_is_found() -> None:
    """The text scan flags an avoided word, any case, but not one inside another."""
    assert _avoided_in('example: "guest@example.com"') == ["guest"]
    assert _avoided_in("The Lock State is shown") == ["lock state"]
    assert _avoided_in("Guesthouse") == []


def _patterns(validator: object) -> list[str]:
    """Return the pattern of every ``probatio.Match`` inside a schema or validator."""
    if isinstance(validator, probatio.Match):
        return [str(validator.pattern.pattern)]
    if isinstance(validator, probatio.Schema):
        return _patterns(validator.schema)
    if isinstance(validator, dict):
        return [
            pattern
            for key, value in validator.items()
            for pattern in _patterns(key) + _patterns(value)
        ]
    if isinstance(validator, list | tuple):
        return [pattern for item in validator for pattern in _patterns(item)]
    inner = getattr(validator, "validators", None)
    return _patterns(inner) if isinstance(inner, list) else []


def test_match_patterns_are_found() -> None:
    """The scan sees the Access code patterns, so a clean result is not vacuous."""
    assert any(
        "[0-9]" in pattern for _, schema in _schemas() for pattern in _patterns(schema)
    )
    nested = probatio.Schema({"a": probatio.All(str, [probatio.Match(r"\d")])})
    assert _patterns(nested) == [r"\d"]


@pytest.mark.parametrize(
    ("name", "schema"), _schemas(), ids=[name for name, _ in _schemas()]
)
def test_match_patterns_take_ascii_digits(name: str, schema: probatio.Schema) -> None:
    r"""A schema's pattern spells digits ``[0-9]``.

    ``\d`` matches every script's digits (full-width, Arabic-Indic), which then pass
    validation and fail later in the library with an untranslated error.
    """
    assert not [pattern for pattern in _patterns(schema) if r"\d" in pattern], name


TESTS = sorted(Path(__file__).parent.glob("test_*.py"))


def _coordinator_reads(source: str) -> list[str]:
    """Return each ``<anything>.coordinator`` in ``source``, with its line."""
    return [
        f"{node.lineno}: .coordinator"
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Attribute) and node.attr == "coordinator"
    ]


@pytest.mark.parametrize("path", TESTS, ids=lambda path: path.name)
def test_tests_stay_out_of_the_coordinator(path: Path) -> None:
    """Tests drive the integration through setup, live updates and actions (§13).

    Calling the coordinator from a test skips the path a user's event or action takes,
    so the test passes while that path is broken.
    """
    if path.name == Path(__file__).name:
        return
    assert not _coordinator_reads(path.read_text(encoding="utf-8"))


def test_coordinator_reads_are_found() -> None:
    """The scan flags a read through runtime_data or through a name bound to it."""
    source = (
        "entry.runtime_data.coordinator.async_refresh()\n"
        "data = entry.runtime_data\n"
        "data.coordinator.data\n"
        "data.client\n"
    )
    assert len(_coordinator_reads(source)) == 2
