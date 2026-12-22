# aiokwikset wire fixtures

Copied unchanged from `tests/fixtures/` in the aiokwikset **0.9.0** sdist on PyPI,
sha256 `f23974deacab8a3df8553c10834fa5351d94d79593813f0275bce004547e4983`.

Each file records one cloud request and the response the library was built against;
`appsync_messages.json` is a live-update session.

The tests turn them into real aiokwikset models (`tests/conftest.py`). Don't edit them by
hand: when the aiokwikset pin moves, refresh them with

    python script/update_aiokwikset_fixtures.py <version>
