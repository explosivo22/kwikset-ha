"""Record the live updates a real account gets when its Home is shared, then unshared.

Not part of CI. It signs in to a real Kwikset account, so run it yourself:

    python script/capture_sharing_events.py [--out sharing_events.json] [--wait 30]

It subscribes to the account's ``onManageHome`` and ``onManageUser`` live updates,
invites an email address you give as a member of the chosen Home's Locks, waits, removes
it again, and waits once more. The invitee receives Kwikset's invite email, so give an
address you control. Every update received is written to ``--out`` with personal data
(emails, names, phone numbers) replaced and Home IDs renamed ``home-0001``,
``home-0002``, ... in the order they appear, so the file can go into the fixtures.
Tokens and passwords are never printed or written.
"""

import argparse
import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
import getpass
import json
from pathlib import Path
import time
from typing import Any

import aiohttp
from aiokwikset import (
    AccessLevel,
    HomeEvent,
    KwiksetAuth,
    KwiksetClient,
    MFARequiredError,
    UserEvent,
)

# Keys of onManageHome and onManageUser that carry personal data, and what replaces them
_PERSONAL: dict[str, str] = {
    "email": "user1@example.com",
    "sharedwith": "user2@example.com",
    "firstname": "First",
    "lastname": "Last",
    "phonenumber": "+10000000000",
    "homename": "Home 1",
    "sharedbyname": "Name1",
    "updatesharedbyname": "Name1",
}


@dataclass(slots=True)
class Recorder:
    """Collects each live update, redacted, with the seconds since recording started."""

    start: float = field(default_factory=time.monotonic)
    home_ids: dict[str, str] = field(default_factory=dict)
    # Any: each update is the JSON the cloud sent
    updates: list[dict[str, Any]] = field(default_factory=list)

    def redact(self, raw: Mapping[str, Any]) -> dict[str, Any]:
        """Return an update with personal data replaced and Home IDs renamed."""
        redacted: dict[str, Any] = {}
        for key, value in raw.items():
            if key in _PERSONAL and value:
                redacted[key] = _PERSONAL[key]
            elif key == "homeid" and isinstance(value, str) and value:
                number = self.home_ids.setdefault(value, str(len(self.home_ids) + 1))
                redacted[key] = f"home-{int(number):04d}"
            else:
                redacted[key] = value
        return redacted

    def add(self, kind: str, raw: Mapping[str, Any]) -> None:
        """Record one update and say what arrived."""
        update = self.redact(raw)
        after = round(time.monotonic() - self.start, 1)
        self.updates.append({"after_s": after, "kind": kind, "update": update})
        print(
            f"  t={after:5.1f}s {kind}: operationtype={update.get('operationtype')}"
            f" homeid={update.get('homeid')}"
        )

    def home(self, event: HomeEvent) -> None:
        """Record a Home live update."""
        self.add("onManageHome", event.raw)

    def user(self, event: UserEvent) -> None:
        """Record an account live update."""
        self.add("onManageUser", event.raw)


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


async def _capture(out: Path, wait: float) -> None:
    """Sign in, share and unshare a Home, and write the updates it brought."""
    async with aiohttp.ClientSession() as session:
        auth = KwiksetAuth(session)
        client = KwiksetClient(auth, session)
        try:
            await _sign_in(auth)
            homes = await client.homes.list()
            for number, home in enumerate(homes, 1):
                print(f"  {number}: {home.name}")
            home_id = homes[int(await _ask("Home to share (number): ")) - 1].home_id
            locks = [
                lock.device_id
                for lock in (await client.homes.get_devices(home_id)).locks
            ]
            before = len(await client.homes.list_shared_users(home_id))
            invitee = await _ask(
                "Email to invite (one you control; it gets an invite): "
            )
            if (
                await _ask(
                    f"Invite it as a member of {len(locks)} lock(s), then remove it? [y/N] "
                )
                != "y"
            ):
                return

            recorder = Recorder()
            # The chosen Home is home-0001, as in the other fixtures
            recorder.home_ids[home_id] = "1"
            stop_home = await client.subscriptions.subscribe_home(recorder.home)
            stop_user = await client.subscriptions.subscribe_user(recorder.user)
            try:
                print("Inviting")
                await client.homes.invite_user(
                    home_id, invitee, AccessLevel.MEMBER, "Capture", locks
                )
                await asyncio.sleep(wait)
                during = len(await client.homes.list_shared_users(home_id))
                print("Removing")
                await client.homes.remove_user(home_id, invitee)
                await asyncio.sleep(wait)
                after = len(await client.homes.list_shared_users(home_id))
            finally:
                await stop_home()
                await stop_user()
            print(f"Shared users: {before} before, {during} invited, {after} removed")
            out.write_text(
                json.dumps(recorder.updates, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            print(f"Wrote {len(recorder.updates)} update(s) to {out}")
        finally:
            await client.close()
            await auth.close()


def main() -> None:
    """Parse the arguments and run the capture."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=Path("sharing_events.json"))
    parser.add_argument(
        "--wait", type=float, default=30.0, help="seconds to wait after each change"
    )
    args = parser.parse_args()
    asyncio.run(_capture(args.out, args.wait))


if __name__ == "__main__":
    main()
