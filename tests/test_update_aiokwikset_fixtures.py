"""Tests for script/update_aiokwikset_fixtures.py, without network access."""

import io
import json
from pathlib import Path
import tarfile
from typing import Any

import pytest

from script.update_aiokwikset_fixtures import fetch_from_pypi, find_sdist, vendor


def _sdist(files: dict[str, bytes]) -> bytes:
    """Return a gzipped tarball holding ``files``."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def test_vendor_replaces_the_fixtures(tmp_path: Path) -> None:
    """Only the sdist's top-level fixtures are copied, and stale ones go."""
    target = tmp_path / "fixtures"
    target.mkdir()
    (target / "stale.json").write_text("{}")
    sdist = _sdist(
        {
            "aiokwikset-9.9.9/tests/fixtures/users_me.json": b'{"ok": true}',
            "aiokwikset-9.9.9/tests/fixtures/nested/skip.json": b"{}",
            "aiokwikset-9.9.9/tests/fixtures/notes.txt": b"skip",
            "aiokwikset-9.9.9/src/aiokwikset/fixtures.json": b"{}",
        }
    )

    names = vendor(sdist, "9.9.9", "abc123", target)

    assert names == ["users_me.json"]
    assert sorted(path.name for path in target.iterdir()) == [
        "README.md",
        "users_me.json",
    ]
    readme = (target / "README.md").read_text()
    assert "**9.9.9**" in readme
    assert "abc123" in readme


def test_vendor_refuses_an_sdist_without_fixtures(tmp_path: Path) -> None:
    """An sdist with no fixtures leaves the folder alone."""
    sdist = _sdist({"aiokwikset-9.9.9/README.md": b"hi"})

    with pytest.raises(ValueError, match="no fixtures"):
        vendor(sdist, "9.9.9", "abc123", tmp_path)


def test_vendor_refuses_a_fixture_that_is_not_json(tmp_path: Path) -> None:
    """A fixture that doesn't parse as JSON is refused, and the old ones stay."""
    target = tmp_path / "fixtures"
    target.mkdir()
    (target / "users_me.json").write_text("{}")
    sdist = _sdist({"aiokwikset-9.9.9/tests/fixtures/bad.json": b"{"})

    with pytest.raises(json.JSONDecodeError):
        vendor(sdist, "9.9.9", "abc123", target)

    assert [path.name for path in target.iterdir()] == ["users_me.json"]


def test_find_sdist() -> None:
    """The sdist's URL and digest are picked out of the release's files."""
    release: dict[str, Any] = {
        "urls": [
            {"packagetype": "bdist_wheel", "url": "wheel", "digests": {"sha256": "w"}},
            {"packagetype": "sdist", "url": "sdist", "digests": {"sha256": "s"}},
        ]
    }

    assert find_sdist(release) == ("sdist", "s")


def test_find_sdist_refuses_a_release_without_one() -> None:
    """A release with only wheels can't be vendored."""
    with pytest.raises(ValueError, match="no sdist"):
        find_sdist({"urls": []})


def test_fetch_from_pypi_refuses_other_urls() -> None:
    """Only PyPI is ever fetched from."""
    with pytest.raises(ValueError, match="not a PyPI URL"):
        fetch_from_pypi("https://example.com/aiokwikset.tar.gz")
