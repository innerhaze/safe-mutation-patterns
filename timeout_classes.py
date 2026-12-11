"""Timeout classes for a shared production database, named by what the query does.

The problem this solves: one global `statement_timeout` cannot bound an indexed
lookup and a full-table aggregate safely, because the same codebase issues both.
A raw seconds argument at each call site turns into a magic number that nobody
re-reads, and the author of a new call site reaches for the biggest value.

So the factory takes a class, not a number. `timeout_class="spatial"` reads as a
design decision in a code review; `timeout_seconds=60` does not. The class is
required, and the most expensive class is only available to call sites that were
whitelisted on purpose.

The connection here is a stand-in. It records the statements it would have sent
instead of opening a socket, so the behaviour is testable without a database.
All data is synthetic.
"""

from __future__ import annotations

import dataclasses
import enum


class TimeoutClass(str, enum.Enum):
    """Named by the shape of the work, with the limit that bounded it in practice."""

    # Indexed by place-id or chain-id. Should fail fast; if it does not, the
    # index is missing and that is the bug to fix.
    LOOKUP = "lookup"

    # ST_DWithin, bounding-box intersections over a modest region.
    SPATIAL = "spatial"

    # COUNT and GROUP BY over large tables, typically an end-of-batch report.
    AGGREGATE = "aggregate"

    # ILIKE on name, JSONB field filters. Unbounded in the general case, so it
    # is restricted to call sites that were reviewed for it.
    HEAVY = "heavy"


TIMEOUT_SECONDS: dict[TimeoutClass, int] = {
    TimeoutClass.LOOKUP: 15,
    TimeoutClass.SPATIAL: 60,
    TimeoutClass.AGGREGATE: 120,
    TimeoutClass.HEAVY: 300,
}

# The heaviest class is opt-in by call site, not by argument. Adding a name here
# is a code change that shows up in review, which is the point.
HEAVY_ALLOWED_CALL_SITES: frozenset[str] = frozenset(
    {
        "reports.end_of_batch_name_audit",
        "reports.jsonb_attribute_sweep",
    }
)


class ConnectionGuardError(RuntimeError):
    pass


@dataclasses.dataclass
class Connection:
    """Stand-in for a database connection. Records statements instead of sending them."""

    timeout_class: TimeoutClass
    call_site: str
    statements: list[str] = dataclasses.field(default_factory=list)

    @property
    def timeout_seconds(self) -> int:
        return TIMEOUT_SECONDS[self.timeout_class]

    def execute(self, sql: str) -> None:
        self.statements.append(sql)


def connect(*, timeout_class: TimeoutClass | str | None = None, call_site: str) -> Connection:
    """Build a connection. The class is required and `heavy` is whitelisted by call site.

    `SET statement_timeout` is issued before anything else on the connection, so
    the limit is in force for the first query and not only for later ones.
    """
    if timeout_class is None:
        raise ConnectionGuardError(
            "timeout_class is required: pick one of "
            f"{', '.join(c.value for c in TimeoutClass)} by what the query does, "
            "not by how long you think it will take"
        )

    try:
        cls = TimeoutClass(timeout_class)
    except ValueError as exc:
        raise ConnectionGuardError(
            f"unknown timeout_class {timeout_class!r}; the set is closed: "
            f"{', '.join(c.value for c in TimeoutClass)}"
        ) from exc

    if cls is TimeoutClass.HEAVY and call_site not in HEAVY_ALLOWED_CALL_SITES:
        raise ConnectionGuardError(
            f"call site {call_site!r} is not whitelisted for timeout_class=heavy. "
            "Use a narrower class, or add the call site to HEAVY_ALLOWED_CALL_SITES "
            "in a reviewed change"
        )

    conn = Connection(timeout_class=cls, call_site=call_site)
    conn.execute(f"SET statement_timeout = {TIMEOUT_SECONDS[cls] * 1000}")
    return conn


if __name__ == "__main__":
    c = connect(timeout_class="spatial", call_site="samples.catchment_fill")
    print(f"{c.call_site}: {c.timeout_class.value} -> {c.timeout_seconds}s")
    print(f"first statement on the connection: {c.statements[0]}")
    try:
        connect(call_site="samples.catchment_fill")
    except ConnectionGuardError as exc:
        print(f"\nrefused with no class: {exc}")
    try:
        connect(timeout_class="heavy", call_site="samples.catchment_fill")
    except ConnectionGuardError as exc:
        print(f"\nrefused heavy from a call site that is not whitelisted: {exc}")
