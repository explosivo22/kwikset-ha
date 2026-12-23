"""Refresh tests/fixtures/aiokwikset/ from an aiokwikset release's sdist on PyPI.

Run from the repo root with the version that manifest.json pins:

    python script/update_aiokwikset_fixtures.py 0.9.0

The sdist's sha256 is checked against PyPI's, every vendored fixture is replaced,
and the folder's README names the version they came from.
"""

import argparse
from collections.abc import Iterable
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import shutil
import tarfile
from typing import Any
import urllib.request

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "tests/fixtures/aiokwikset"
PYPI_URL = "https://pypi.org/pypi/aiokwikset/{version}/json"
TIMEOUT_SECONDS = 60

README = """\
# aiokwikset wire fixtures

Copied unchanged from `tests/fixtures/` in the aiokwikset **{version}** sdist on PyPI,
sha256 `{sha256}`.

Each file records one cloud request and the response the library was built against;
`appsync_messages.json` is a live-update session.

The tests turn them into real aiokwikset models (`tests/conftest.py`). Don't edit them by
hand: when the aiokwikset pin moves, refresh them with

    python script/update_aiokwikset_fixtures.py <version>
"""


def fetch_from_pypi(url: str) -> bytes:
    """Return the body of ``url``, which must be on PyPI over HTTPS."""
    if not url.startswith(("https://pypi.org/", "https://files.pythonhosted.org/")):
        msg = f"refusing to fetch {url}: not a PyPI URL"
        raise ValueError(msg)
    with urllib.request.urlopen(url, timeout=TIMEOUT_SECONDS) as response:
        body: bytes = response.read()
    return body


def find_sdist(release: dict[str, Any]) -> tuple[str, str]:
    """Return the sdist's URL and sha256 from a release's PyPI JSON."""
    for file in release["urls"]:
        if file["packagetype"] == "sdist":
            return file["url"], file["digests"]["sha256"]
    msg = "the release has no sdist"
    raise ValueError(msg)


def fixture_members(archive: tarfile.TarFile) -> Iterable[tuple[str, bytes]]:
    """Yield each fixture's file name and bytes, from ``<sdist>/tests/fixtures/``."""
    for member in archive.getmembers():
        path = PurePosixPath(member.name)
        if (
            member.isfile()
            and len(path.parts) == 4  # <sdist>/tests/fixtures/<file>
            and path.parts[1:3] == ("tests", "fixtures")
            and path.suffix == ".json"
        ):
            file = archive.extractfile(member)
            if file is None:
                msg = f"{member.name} can't be read"
                raise ValueError(msg)
            yield path.name, file.read()


def vendor(sdist: bytes, version: str, sha256: str, target: Path) -> list[str]:
    """Replace the fixtures in ``target`` with the sdist's; return their names."""
    with tarfile.open(fileobj=io.BytesIO(sdist), mode="r:gz") as archive:
        fixtures = dict(fixture_members(archive))
    if not fixtures:
        msg = "the sdist holds no fixtures"
        raise ValueError(msg)
    for data in fixtures.values():
        json.loads(data)  # refuse anything that isn't JSON, before touching target
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    for name, data in fixtures.items():
        (target / name).write_bytes(data)
    (target / "README.md").write_text(README.format(version=version, sha256=sha256))
    return sorted(fixtures)


def main() -> None:
    """Download the sdist of the version given and vendor its fixtures."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("version", help="the aiokwikset version, e.g. 0.9.0")
    version = parser.parse_args().version
    release = json.loads(fetch_from_pypi(PYPI_URL.format(version=version)))
    url, sha256 = find_sdist(release)
    sdist = fetch_from_pypi(url)
    if hashlib.sha256(sdist).hexdigest() != sha256:
        msg = f"the sdist's sha256 doesn't match PyPI's ({sha256})"
        raise ValueError(msg)
    names = vendor(sdist, version, sha256, FIXTURES_DIR)
    print(f"Vendored {len(names)} fixtures from aiokwikset {version}")


if __name__ == "__main__":
    main()
