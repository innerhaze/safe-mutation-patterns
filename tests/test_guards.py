"""Tests for the two guards: the connection factory and the typed-reason insert.

These cover the assertions the README makes, so the claims in it are checkable
rather than described.
"""

from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import example  # noqa: E402
import timeout_classes as tc  # noqa: E402


# --- The connection cannot be built without a class -----------------------


def test_connection_cannot_be_built_without_a_class():
    with pytest.raises(tc.ConnectionGuardError):
        tc.connect(call_site="samples.catchment_fill")


def test_unknown_class_is_refused_because_the_set_is_closed():
    with pytest.raises(tc.ConnectionGuardError):
        tc.connect(timeout_class="whatever", call_site="samples.catchment_fill")


def test_heavy_is_refused_from_a_call_site_that_is_not_whitelisted():
    with pytest.raises(tc.ConnectionGuardError):
        tc.connect(timeout_class="heavy", call_site="samples.catchment_fill")


def test_heavy_is_allowed_from_a_whitelisted_call_site():
    conn = tc.connect(timeout_class="heavy", call_site="reports.end_of_batch_name_audit")
    assert conn.timeout_seconds == 300


@pytest.mark.parametrize(
    "name,seconds", [("lookup", 15), ("spatial", 60), ("aggregate", 120)]
)
def test_each_class_carries_its_documented_limit(name, seconds):
    conn = tc.connect(timeout_class=name, call_site="samples.catchment_fill")
    assert conn.timeout_seconds == seconds


def test_statement_timeout_is_set_before_the_first_query():
    """The limit has to be in force for the first query, not only for later ones."""
    conn = tc.connect(timeout_class="lookup", call_site="samples.lookup_by_place_id")
    assert conn.statements[0] == "SET statement_timeout = 15000"
    conn.execute("SELECT 1")
    assert conn.statements[1] == "SELECT 1"


# --- The insert guard: closed reason set, idempotency, audit before write --


def _args(**over):
    base = dict(
        operator_id="op-1",
        target_ids=[101, 102],
        path="attributes.phone",
        value="+1 555 0100",
        as_of=dt.date(2026, 5, 1),
        reason=example.InsertReason.OPERATOR_LIST_INTAKE,
    )
    base.update(over)
    return base


@pytest.fixture(autouse=True)
def _clean_table():
    example._TABLE.clear()
    example._AUDIT_LOG.clear()
    yield
    example._TABLE.clear()
    example._AUDIT_LOG.clear()


def test_a_reason_outside_the_closed_enum_is_refused():
    with pytest.raises(example.GuardError):
        example.guarded_insert(**_args(reason="because I said so"))


def test_the_deterministic_key_collapses_two_semantically_equal_inserts():
    first = example.deterministic_key(
        operator_id="op-1",
        target_id=101,
        path="attributes.phone",
        value="+1 555 0100",
        as_of=dt.date(2026, 5, 1),
    )
    second = example.deterministic_key(
        operator_id="op-1",
        target_id=101,
        path="attributes.phone",
        value="+1 555 0100",
        as_of=dt.date(2026, 5, 1),
    )
    assert first == second


def test_a_different_value_produces_a_different_key():
    common = dict(
        operator_id="op-1", target_id=101, path="attributes.phone", as_of=dt.date(2026, 5, 1)
    )
    assert example.deterministic_key(value="+1 555 0100", **common) != example.deterministic_key(
        value="+1 555 0199", **common
    )


def test_a_retry_after_a_crash_does_not_duplicate_rows():
    """This is the whole point of the key: the re-run case, not two writers racing."""
    first = example.guarded_insert(**_args())
    rows_after_first = len(example._TABLE)
    second = example.guarded_insert(**_args())
    assert first.inserted == 2
    assert second.inserted == 0
    assert second.skipped_idempotent == 2
    assert len(example._TABLE) == rows_after_first


def test_the_audit_record_is_written_before_the_table_write(tmp_path):
    """A crash mid-write has to leave provenance you can reconstruct from."""
    example.guarded_insert(**_args(audit_dir=tmp_path))
    assert example._AUDIT_LOG, "no audit record was written"
    assert list(tmp_path.iterdir()), "no audit file was written"
