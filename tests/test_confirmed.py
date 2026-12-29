"""A release already out can be confirmed with a newer TeslaMate by a record on main, with no new release."""

import json

import pytest

from garagebooks import confirmed

ENTRY = {"0.7.0": {"teslamate": "4.6.0", "migration": 20261208120000}}


class Clock:
    now = 0.0

    def __call__(self):
        return self.now


def answering(body):
    calls = []

    def fetch():
        calls.append(1)
        if isinstance(body, Exception):
            raise body
        return body if isinstance(body, bytes) else json.dumps(body).encode()

    return fetch, calls


def test_the_migration_recorded_for_this_release_is_returned():
    fetch, _ = answering(ENTRY)
    assert confirmed.Confirmed("0.7.0", fetch=fetch).migration() == 20261208120000


@pytest.mark.parametrize("body", [
    {"0.6.0": ENTRY["0.7.0"]}, {}, [], b"<html>", {"0.7.0": {"migration": "20261208120000"}},
    {"0.7.0": {"migration": True}}, {"0.7.0": 5}, OSError("offline"),
], ids=["another-release", "empty", "a-list", "not-json", "text", "bool", "not-an-entry", "offline"])
def test_anything_else_confirms_nothing(body):
    fetch, _ = answering(body)
    assert confirmed.Confirmed("0.7.0", fetch=fetch).migration() is None


@pytest.mark.parametrize(("version", "enabled"), [("dev-abc", True), ("", True), ("0.7.0", False)],
                         ids=["edge-build", "local-build", "switched-off"])
def test_it_never_asks_without_a_release_version_or_when_switched_off(version, enabled):
    fetch, calls = answering(ENTRY)
    assert confirmed.Confirmed(version, fetch=fetch, enabled=enabled).migration() is None
    assert not calls


@pytest.mark.parametrize(("body", "wait"), [(ENTRY, confirmed.TTL_SECONDS), (OSError("offline"), confirmed.RETRY_SECONDS)],
                         ids=["answer", "failure"])
def test_it_asks_again_only_when_the_answer_is_stale(body, wait):
    fetch, calls = answering(body)
    clock = Clock()
    record = confirmed.Confirmed("0.7.0", fetch=fetch, clock=clock)
    record.migration()
    clock.now = wait - 1
    record.migration()
    assert len(calls) == 1
    clock.now = wait + 1
    record.migration()
    assert len(calls) == 2


def test_the_record_in_the_repository_is_well_formed():
    for version, entry in json.loads((confirmed_file()).read_text()).items():
        assert confirmed.updates.parse(version), version
        assert entry["teslamate"].count(".") == 2 and entry["migration"] > 20200101000000


def confirmed_file():
    from pathlib import Path
    return Path(__file__).resolve().parent.parent / "compatibility.json"
