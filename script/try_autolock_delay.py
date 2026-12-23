"""Check on a real Lock whether a delay sent with auto-lock off is kept (open item 1).

Not part of CI. It signs in to a real Kwikset account and changes a Lock's setting, so
run it yourself:

    python script/try_autolock_delay.py [--wait 20]

With auto-lock off on the chosen Lock, it sends ``set_autolock(device_id, False, delay)``
with a delay the Lock doesn't hold, as the Auto-lock delay select does, then reports
what the Lock's live updates, the Home's device list and the Lock's details say the
delay is. It then sends the Lock's old delay back, still with auto-lock off. The bolt
never moves and auto-lock stays off throughout. Tokens and passwords are never printed.

If the delay reads back as sent, the select can show and keep it while auto-lock is off.
If it reads back as 0, open item 1's fallback applies: the select is unavailable while
auto-lock is off. Record the result in docs/specs/0.9.0-rewrite.md, Open items.
"""

import argparse
import asyncio
import getpass

import aiohttp
from aiokwikset import (
    AutoLockDelay,
    DeviceEvent,
    KwiksetAuth,
    KwiksetClient,
    MFARequiredError,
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


async def _read_back(client: KwiksetClient, home_id: str, device_id: str) -> None:
    """Print the delay and auto-lock state the device list and the details report."""
    home = await client.homes.get_devices(home_id)
    listed = next(lock for lock in home.locks if lock.device_id == device_id)
    details = await client.devices.get(device_id)
    print(
        f"  device list: autolock={listed.autolock_enabled} "
        f"delay={listed.autolock_delay}"
    )
    print(
        f"  details:     autolock={details.autolock_enabled} "
        f"delay={details.autolock_delay}"
    )


async def _try(wait: float) -> None:
    """Sign in, send a delay with auto-lock off, read it back, and put the old one back."""
    async with aiohttp.ClientSession() as session:
        auth = KwiksetAuth(session)
        client = KwiksetClient(auth, session)
        try:
            await _sign_in(auth)
            await client.homes.get_user()
            homes = await client.homes.list()
            for number, home in enumerate(homes, 1):
                print(f"  {number}: {home.name}")
            home_id = homes[int(await _ask("Home (number): ")) - 1].home_id
            locks = (await client.homes.get_devices(home_id)).locks
            for number, lock in enumerate(locks, 1):
                print(
                    f"  {number}: {lock.name} (autolock={lock.autolock_enabled}, "
                    f"delay={lock.autolock_delay})"
                )
            lock = locks[int(await _ask("Lock (number): ")) - 1]
            if lock.autolock_enabled is not False:
                print(
                    "Turn auto-lock off on this Lock in the app first, then run again"
                )
                return
            old_delay = lock.autolock_delay
            delay = int(
                AutoLockDelay.S180
                if old_delay != AutoLockDelay.S180
                else AutoLockDelay.S60
            )
            answer = await _ask(
                f"Send a delay of {delay} s with auto-lock off to {lock.name}, "
                f"then {old_delay} s back? [y/N] "
            )
            if answer.casefold() != "y":
                print("Nothing sent")
                return

            def _on_event(event: DeviceEvent) -> None:
                if event.device_id == lock.device_id and (
                    event.autolock_delay is not None
                    or event.autolock_enabled is not None
                ):
                    print(
                        f"  live update: autolock={event.autolock_enabled} "
                        f"delay={event.autolock_delay}"
                    )

            stop = await client.subscriptions.subscribe_device(_on_event)
            try:
                print(f"Sending {delay} s with auto-lock off")
                await client.commands.set_autolock(lock.device_id, False, delay)
                await asyncio.sleep(wait)
                print("Read back:")
                await _read_back(client, home_id, lock.device_id)
                print(f"Putting {old_delay} s back")
                await client.commands.set_autolock(lock.device_id, False, old_delay)
                await asyncio.sleep(wait)
                await _read_back(client, home_id, lock.device_id)
            finally:
                await stop()
        finally:
            await client.close()
            await auth.close()


def main() -> None:
    """Parse the arguments and run the check."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--wait", type=float, default=20.0, help="seconds to wait after each command"
    )
    args = parser.parse_args()
    asyncio.run(_try(args.wait))


if __name__ == "__main__":
    main()
