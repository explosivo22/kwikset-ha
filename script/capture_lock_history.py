"""Record a real account's Lock history, to learn what events it holds (open item 3).

Not part of CI. It signs in to a real Kwikset account, so run it yourself:

    python script/capture_lock_history.py [--top 200] [--out lock_history.json]

It only reads: nothing on a Lock or the account changes. For each Lock of the chosen
Home (or every Home) it reads the latest ``--top`` history events and prints:

- how many events the cloud returned against how many it holds in all;
- each kind of event seen (event, method, category, lse code, issue flag) and how
  often, marking the kinds the lock event entity fires nothing for today;
- the page's ``issues``, so we learn whether a jam shows there, in the events, or both.

Every page is written to ``--out`` with personal data replaced: users become
``Name1``, ``Name2``, ..., Lock names ``Lock 1``, ``Lock 2``, ..., and Home and device
IDs ``home-0001`` and ``device-0001`` in the order they appear, so the file can go into
the fixtures. Read it before committing it: keys this script doesn't know are kept as
the cloud sent them. Tokens and passwords are never printed or written.

Record what it found in docs/specs/0.9.0-rewrite.md, Open items.
"""

import argparse
import asyncio
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
import getpass
import json
from pathlib import Path
from typing import Any

import aiohttp
from aiokwikset import ApiError, KwiksetAuth, KwiksetClient, MFARequiredError

# The history event texts the lock event entity fires an event type for (event.py)
_FIRED = frozenset({"Locked", "Unlocked", "Jammed"})

# One kind of history event: event, method, category, lse code and issue flag
type Kind = tuple[str, str, str, str, str]


@dataclass(slots=True)
class Redactor:
    """Replaces personal data and IDs, numbering each value in the order it appears."""

    users: dict[str, str] = field(default_factory=dict)
    lock_names: dict[str, str] = field(default_factory=dict)
    home_ids: dict[str, str] = field(default_factory=dict)
    device_ids: dict[str, str] = field(default_factory=dict)

    @staticmethod
    def _number(seen: dict[str, str], value: str, template: str) -> str:
        """Return the stand-in for ``value``, giving it the next number if new."""
        if value not in seen:
            seen[value] = template.format(len(seen) + 1)
        return seen[value]

    def device_id(self, value: str) -> str:
        """Return the stand-in for a device ID."""
        return self._number(self.device_ids, value, "device-{:04d}")

    def event(self, raw: Mapping[str, Any]) -> dict[str, Any]:
        """Return one history event with its user, Lock name and IDs replaced."""
        redacted: dict[str, Any] = {}
        for key, value in raw.items():
            if not isinstance(value, str) or not value:
                redacted[key] = value
            elif key == "user":
                redacted[key] = self._number(self.users, value, "Name{}")
            elif key == "devicename":
                redacted[key] = self._number(self.lock_names, value, "Lock {}")
            elif key == "homeid":
                redacted[key] = self._number(self.home_ids, value, "home-{:04d}")
            elif key == "deviceid":
                redacted[key] = self.device_id(value)
            else:
                redacted[key] = value
        return redacted

    def page(self, raw: Mapping[str, Any]) -> dict[str, Any]:
        """Return a history page with each of its events and issues redacted."""
        redacted = dict(raw)
        for key in ("data", "issues"):
            if isinstance(items := raw.get(key), list):
                redacted[key] = [
                    self.event(item) if isinstance(item, Mapping) else item
                    for item in items
                ]
        return redacted


def _kind(raw: Mapping[str, Any]) -> Kind:
    """Return the kind of one raw history event."""
    return (
        str(raw.get("event")),
        str(raw.get("eventtype")),
        str(raw.get("eventcategory")),
        str(raw.get("lse")),
        str(raw.get("isissue")),
    )


def _print_kinds(title: str, kinds: Counter[Kind]) -> None:
    """Print each kind of event and how often it was seen, most common first."""
    print(f"\n{title}")
    if not kinds:
        print("  (none)")
        return
    print(f"  {'count':>5}  {'event':<16} {'method':<28} {'category':<18} lse  issue")
    for (event, method, category, lse, issue), count in kinds.most_common():
        mark = "" if event in _FIRED else "   <- fires nothing today"
        print(
            f"  {count:>5}  {event:<16} {method:<28} {category:<18} {lse:<4} {issue}"
            f"{mark}"
        )


async def _ask(prompt: str) -> str:
    """Return a line typed at the prompt, without blocking the event loop."""
    return (await asyncio.to_thread(input, prompt)).strip()


async def _sign_in(auth: KwiksetAuth) -> None:
    """Sign in with the email, password and, if asked, MFA code typed at the prompt."""
    email = await _ask("Kwikset account email: ")
    password = await asyncio.to_thread(getpass.getpass, "Password: ")
    try:
        await auth.login(email, password)
    except MFARequiredError as err:
        code = await _ask(f"MFA code sent by {err.challenge.medium}: ")
        await auth.verify_mfa(err.challenge, code)


async def _capture(out: Path, top: int) -> None:
    """Sign in, read each chosen Lock's history, and write what it holds."""
    async with aiohttp.ClientSession() as session:
        auth = KwiksetAuth(session)
        client = KwiksetClient(auth, session)
        try:
            await _sign_in(auth)
            homes = await client.homes.list()
            for number, home in enumerate(homes, 1):
                print(f"  {number}: {home.name}")
            choice = await _ask("Home (number, or a for all): ")
            chosen = homes if choice.lower() == "a" else [homes[int(choice) - 1]]

            redactor = Redactor()
            events: Counter[Kind] = Counter()
            issues: Counter[Kind] = Counter()
            pages: list[dict[str, Any]] = []
            for home in chosen:
                # Number the chosen Homes first, so the first is home-0001
                redactor.event({"homeid": home.home_id})
                for lock in (await client.homes.get_devices(home.home_id)).locks:
                    device_id = redactor.device_id(lock.device_id)
                    try:
                        page = await client.history.get(lock.device_id, top=top)
                    except ApiError as err:
                        print(f"{device_id}: could not read its history: {err}")
                        continue
                    data = page.raw.get("data") or []
                    page_issues = page.raw.get("issues") or []
                    events.update(_kind(item) for item in data)
                    issues.update(_kind(item) for item in page_issues)
                    print(
                        f"{device_id}: {len(page.events)} event(s) of {top} asked,"
                        f" {page.total} in all; {len(page.issues)} issue(s)"
                    )
                    pages.append(
                        {
                            "device_id": device_id,
                            "top": top,
                            "page": redactor.page(page.raw),
                        }
                    )

            _print_kinds("Kinds of event", events)
            _print_kinds("Kinds of issue", issues)
            out.write_text(
                json.dumps(pages, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            print(f"\nWrote {len(pages)} Lock history page(s) to {out}")
        finally:
            await client.close()
            await auth.close()


def main() -> None:
    """Parse the arguments and run the capture."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=Path("lock_history.json"))
    parser.add_argument(
        "--top", type=int, default=200, help="how many of each Lock's events to read"
    )
    args = parser.parse_args()
    if args.top < 1:
        parser.error("--top must be at least 1")
    asyncio.run(_capture(args.out, args.top))


if __name__ == "__main__":
    main()
