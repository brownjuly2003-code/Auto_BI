"""`decision verify --dwh greengage` against a live Greengage 6.32.0 or 7.5.1 (ADR 0013, E5).

The Greengage half of `tests/test_decision_live_postgres.py`, whose product, mart, gate role,
CLI runs and readings it imports: the same 91 rows, laid out as a Greengage cluster lays them
(every table `DISTRIBUTED BY` a column named here, never the engine's default), and asked of
a real cluster. It needs a cluster of its own: an admin connection given by
`AUTO_BI_LIVE_GG_HOST`, `AUTO_BI_LIVE_GG_PORT`, `AUTO_BI_LIVE_GG_ADMIN_USER` and
`AUTO_BI_LIVE_GG_ADMIN_PASSWORD`. For each test it creates database `decision_live`, its schema
`dm` and a read-only gate role, and drops them at the end; a cluster that already has that
database or one of those roles is refused, not reused. A server whose `version()` names
neither Greengage 6.32.0 nor 7.5.1 is refused too: those two are where these answers were
seen (docs/pilot/2026-11-20-e5-greengage/README.md).

Without `AUTO_BI_LIVE_GG_HOST` the file is skipped. **No CI job runs it**: the clusters were
built from source on the Mac, once (the pilot record says how), and nothing keeps the file
running there.

What differs between the two releases is the gate's reading, not the cluster's rows:

* Greengage 6.32.0 (the 9.4.26 kernel) plans a scan of the whole table, and the gate reads it
  — but not that of an external table or of a table `pg_stat_last_operation` holds no
  `ANALYZE` for (a partition added after the root's `ANALYZE` included), and a materialized
  view takes the writes granted on it there;
* Greengage 7.5.1 (the 12.22 kernel) plans a scan per segment, which the gate does not read:
  every run declaring `max_scanned_rows` answers `cost.not_estimated` on it, and that is its
  clean run.
"""

from __future__ import annotations

import os
import secrets
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.test_decision_live_postgres import (
    CLEAN,
    DATABASE,
    DAY,
    GATE_USER,
    ROWS,
    VIEW_CLEAN,
    WRITER_USER,
    Run,
    Server,
    Stand,
    _drift,
    _product,
    _role,
    _signed_in,
    _verify,
)

pytestmark = pytest.mark.integration

DWH = "greengage"
#: The releases whose answers the file records, as `version()` names them.
RELEASES = ("Greengage Database 6.32.0", "Greengage Database 7.5.1")
COLUMNS = (
    "date date, store_id integer, region text, category text, revenue numeric(18,2), "
    "gross_margin numeric(18,2)"
)
#: The distribution of the mart; `store_id` is never retyped here, so no drift meets it.
DISTRIBUTED = "DISTRIBUTED BY (store_id)"

SCHEMA = (
    "CREATE SCHEMA dm",
    "CREATE TABLE dm.stores (id integer) DISTRIBUTED BY (id)",
    "INSERT INTO dm.stores VALUES (1)",
    f"CREATE TABLE dm.sales_daily ({COLUMNS}) {DISTRIBUTED}",
    f"INSERT INTO dm.sales_daily SELECT date '{DAY}' - g, 1, 'msk', 'all', 100000, 45205.40 "
    f"FROM generate_series(0, {ROWS - 1}) g",
    "ANALYZE dm.sales_daily",
    f"GRANT USAGE ON SCHEMA dm TO {GATE_USER}",
    f"GRANT SELECT ON ALL TABLES IN SCHEMA dm TO {GATE_USER}",
)

#: A run whose plan estimate is not read, against a product that declares a rows ceiling.
PER_SEGMENT_COST = {"dwh.cost": ("review", "cost.not_estimated")}
#: Greengage 7.5.1's clean run: its per-segment estimate is never read.
PER_SEGMENT = {**CLEAN, **PER_SEGMENT_COST}


@dataclass(frozen=True)
class Cluster(Stand):
    #: `Greengage Database 6.32.0` or `Greengage Database 7.5.1`
    release: str

    @property
    def per_segment(self) -> bool:
        return self.version >= 120000

    @property
    def coordinator(self) -> str:
        """Where an `EXECUTE` external table runs one copy: 7 renamed `MASTER`."""
        return "COORDINATOR" if self.per_segment else "MASTER"


def _server() -> Server:
    host = os.environ.get("AUTO_BI_LIVE_GG_HOST", "")
    if not host:
        pytest.skip("AUTO_BI_LIVE_GG_HOST is not set: no Greengage cluster of its own")
    return Server(
        host=host,
        port=int(os.environ.get("AUTO_BI_LIVE_GG_PORT", "5432")),
        admin_user=os.environ.get("AUTO_BI_LIVE_GG_ADMIN_USER", "gpadmin"),
        admin_password=os.environ.get("AUTO_BI_LIVE_GG_ADMIN_PASSWORD", ""),
    )


@pytest.fixture
def cluster() -> Iterator[Cluster]:
    server = _server()
    root = server.connect("postgres")
    try:
        named = root.execute("SELECT version()").fetchone()[0]
        [release] = [release for release in RELEASES if f"({release} " in named] or [None]
        assert release is not None, f"{named[:80]}: the recorded answers are of {RELEASES}"
        version = int(root.execute("SHOW server_version_num").fetchone()[0])
        taken = root.execute(
            "SELECT (SELECT count(*) FROM pg_database WHERE datname = %s) + "
            "(SELECT count(*) FROM pg_roles WHERE rolname IN (%s, %s))",
            (DATABASE, GATE_USER, WRITER_USER),
        ).fetchone()[0]
        if taken:
            pytest.fail(
                f"{server.host}:{server.port} already has database {DATABASE} or role "
                f"{GATE_USER}/{WRITER_USER}: this check builds its own and does not touch "
                "someone else's"
            )
        password = secrets.token_hex(16)
        root.execute(_role(GATE_USER, password))
        try:
            root.execute(f"CREATE DATABASE {DATABASE}")
            try:
                admin = server.connect(DATABASE)
                try:
                    for statement in SCHEMA:
                        admin.execute(statement)
                    yield Cluster(
                        server=server,
                        admin=admin,
                        gate_password=password,
                        version=version,
                        release=release,
                    )
                finally:
                    admin.close()
            finally:
                # neither kernel has `DROP DATABASE … WITH (FORCE)`, which came with 13
                root.execute(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = %s AND pid <> pg_backend_pid()",
                    (DATABASE,),
                )
                root.execute(f"DROP DATABASE IF EXISTS {DATABASE}")
        finally:
            root.execute(f"DROP ROLE IF EXISTS {GATE_USER}, {WRITER_USER}")
    finally:
        root.close()


def _changed(run: Run, cluster: Cluster) -> dict[str, tuple[str, str]]:
    """Each check whose answer differs from the release's clean run."""
    clean = PER_SEGMENT if cluster.per_segment else CLEAN
    assert set(run.checks) == set(clean), sorted(set(run.checks) ^ set(clean))
    return {key: value for key, value in run.checks.items() if clean[key] != value}


def _clean_verdict(cluster: Cluster) -> str:
    return "needs_review" if cluster.per_segment else "pass"


def _moved(cluster: Cluster, sql: str) -> None:
    """The mart's rows moved into a table built by `sql`, under the mart's name."""
    cluster.run("ALTER TABLE dm.sales_daily RENAME TO sales_daily_rows")
    cluster.run(sql)
    if not sql.startswith(("CREATE MATERIALIZED VIEW", "CREATE EXTERNAL")):
        cluster.run("INSERT INTO dm.sales_daily SELECT * FROM dm.sales_daily_rows")
    cluster.run(f"GRANT SELECT ON dm.sales_daily TO {GATE_USER}")


def _plan(run: Run) -> dict[str, object]:
    [plan] = run.cost["plans"]
    return plan


PER_SEGMENT_EVIDENCE = (
    "Greengage Database 7.5.1 plans the rows a scan reads per segment, not per table "
    "(Greengage 7.5.1, live), and the gate does not scale them back, so its estimate is not read"
)


def _read_or_per_segment(run: Run, cluster: Cluster) -> None:
    """6.32.0 read the analysed plan as the table's 91 rows; 7.5.1 read nothing."""
    plan = _plan(run)
    if cluster.per_segment:
        assert plan.get("scanned_rows") is None
        assert plan["evidence"] == PER_SEGMENT_EVIDENCE
    else:
        assert plan["scanned_rows"] == ROWS
        assert str(plan["evidence"]).startswith("EXPLAIN (VERBOSE, FORMAT JSON): 91 row(s)")


def test_a_clean_cluster(cluster: Cluster, tmp_path: Path) -> None:
    run = _verify(cluster, _product(cluster, tmp_path, dwh=DWH), dwh=DWH)

    assert _changed(run, cluster) == {}
    _read_or_per_segment(run, cluster)
    [execution] = run.cost["executions"]
    assert execution["checked_bounds"] == ["timeout_ms"]
    assert run.verdict == _clean_verdict(cluster)


@pytest.mark.parametrize("storage", ["appendonly=true", "appendonly=true, orientation=column"])
def test_an_append_optimized_mart_is_the_mart(
    cluster: Cluster, tmp_path: Path, storage: str
) -> None:
    root = _product(cluster, tmp_path, dwh=DWH)
    _moved(cluster, f"CREATE TABLE dm.sales_daily ({COLUMNS}) WITH ({storage}) {DISTRIBUTED}")
    cluster.run("ANALYZE dm.sales_daily")

    run = _verify(cluster, root, dwh=DWH)

    assert _changed(run, cluster) == {}
    _read_or_per_segment(run, cluster)
    assert run.verdict == _clean_verdict(cluster)


#: Four months, June to September 2026, in the legacy syntax both releases take.
MONTHS = (
    "PARTITION BY RANGE (date) (START (date '2026-06-01') INCLUSIVE "
    "END (date '2026-10-01') EXCLUSIVE EVERY (INTERVAL '1 month'))"
)
#: The partition holding September, as the legacy syntax names it.
SEPTEMBER = "dm.sales_daily_1_prt_4"


def _partitioned(cluster: Cluster) -> None:
    _moved(cluster, f"CREATE TABLE dm.sales_daily ({COLUMNS}) {DISTRIBUTED} {MONTHS}")
    cluster.run("ANALYZE dm.sales_daily")


def test_a_partitioned_mart_is_the_mart(cluster: Cluster, tmp_path: Path) -> None:
    root = _product(cluster, tmp_path, dwh=DWH)
    _partitioned(cluster)

    run = _verify(cluster, root, dwh=DWH)

    assert _changed(run, cluster) == {}
    assert "or any of their 4 descendants" in run.access["role"]["evidence"]
    if not cluster.per_segment:
        assert _plan(run)["scanned_rows"] == ROWS
    assert run.verdict == _clean_verdict(cluster)


def test_a_partition_added_after_the_analyze_is_not_priced(
    cluster: Cluster, tmp_path: Path
) -> None:
    """6.32.0's plan of the mart names only its root, which was analysed; the October
    partition added since has no `ANALYZE` row of its own, so its estimate is not read (E5
    review r1)."""
    root = _product(cluster, tmp_path, dwh=DWH)
    _partitioned(cluster)
    cluster.run(
        "ALTER TABLE dm.sales_daily ADD PARTITION "
        "START (date '2026-10-01') INCLUSIVE END (date '2026-11-01') EXCLUSIVE"
    )

    run = _verify(cluster, root, dwh=DWH)

    assert _changed(run, cluster) == ({} if cluster.per_segment else PER_SEGMENT_COST)
    assert "or any of their 5 descendants" in run.access["role"]["evidence"]
    plan = _plan(run)
    assert plan.get("scanned_rows") is None
    if not cluster.per_segment:
        assert str(plan["evidence"]).startswith(
            "pg_stat_last_operation holds no ANALYZE of dm.sales_daily_1_prt_"
        )


def test_a_role_that_can_write_a_partition_blocks(cluster: Cluster, tmp_path: Path) -> None:
    """The partition's INSERT lands in the mart (91 → 92 before the rollback), the mart's own
    grants SELECT only."""
    root = _product(cluster, tmp_path, dwh=DWH)
    _partitioned(cluster)
    cluster.run(f"GRANT INSERT ON {SEPTEMBER} TO {GATE_USER}")
    with _signed_in(cluster, GATE_USER) as gate, gate.transaction(force_rollback=True):
        gate.execute(
            f"INSERT INTO {SEPTEMBER} (date, store_id, revenue) VALUES (date '{DAY}', 1, 1)"
        )
        assert gate.execute("SELECT count(*) FROM dm.sales_daily").fetchone()[0] == ROWS + 1

    run = _verify(cluster, root, dwh=DWH)

    assert run.checks["dwh.access"] == ("block", "access.role_writable")
    assert run.access["role"]["evidence"] == (
        f"granted INSERT on {SEPTEMBER}, a descendant of dm.sales_daily"
    )
    assert run.verdict == "block"


#: What 6.32.0 says of a materialized view's write grants, which it lets through.
COUNTED = (
    "dm.sales_daily is a materialized view whose write grants count as a table's: Greengage "
    "Database 6.32.0 runs on the PostgreSQL 9.4 kernel, where a materialized view takes INSERT, "
    "UPDATE and DELETE (Greengage 6.32.0, live)"
)


def test_write_grants_on_a_materialized_view_mart(cluster: Cluster, tmp_path: Path) -> None:
    """6.32.0 writes the view (91 → 92 before the rollback) and blocks; 7.5.1 refuses the
    write (`42809`) and runs clean, as PostgreSQL 16 does."""
    import psycopg

    root = _product(cluster, tmp_path, dwh=DWH)
    _moved(
        cluster,
        f"CREATE MATERIALIZED VIEW dm.sales_daily AS SELECT * FROM dm.sales_daily_rows "
        f"{DISTRIBUTED}",
    )
    cluster.run(f"GRANT INSERT, UPDATE, DELETE ON dm.sales_daily TO {GATE_USER}")
    cluster.run("ANALYZE dm.sales_daily")
    insert = f"INSERT INTO dm.sales_daily (date, store_id, revenue) VALUES (date '{DAY}', 1, 1)"
    with _signed_in(cluster, GATE_USER) as gate, gate.transaction(force_rollback=True):
        if cluster.per_segment:
            with pytest.raises(psycopg.errors.WrongObjectType):
                gate.execute(insert)
        else:
            gate.execute(insert)
            assert gate.execute("SELECT count(*) FROM dm.sales_daily").fetchone()[0] == ROWS + 1

    run = _verify(cluster, root, dwh=DWH)

    if cluster.per_segment:
        assert _changed(run, cluster) == {}
        assert run.access["role"]["evidence"] == VIEW_CLEAN
        assert run.verdict == "needs_review"
    else:
        assert run.checks["dwh.access"] == ("block", "access.role_writable")
        assert run.access["role"]["evidence"] == (
            "granted INSERT on dm.sales_daily; UPDATE on dm.sales_daily; DELETE on "
            f"dm.sales_daily; {COUNTED}"
        )
        assert run.verdict == "block"


def test_a_readable_external_mart_is_not_priced(cluster: Cluster, tmp_path: Path) -> None:
    """6.32.0 plans an external table at 1000000 rows whatever it holds: no reading, so no
    `cost.over_budget` against the ceiling of 1000. The file sits in the database's own
    directory on the coordinator, which `DROP DATABASE` removes."""
    from psycopg import sql

    root = _product(cluster, tmp_path, dwh=DWH)
    directory = cluster.admin.execute(
        "SELECT current_setting('data_directory') || '/' || "
        "regexp_replace(pg_relation_filepath('dm.sales_daily'), '/[^/]*$', '')"
    ).fetchone()[0]
    rows = f"{directory}/sales_daily.csv"
    cluster.run(sql.SQL("COPY dm.sales_daily TO {} WITH CSV").format(sql.Literal(rows)))
    command = sql.Literal(f"cat {rows}").as_string(cluster.admin)
    _moved(
        cluster,
        f"CREATE EXTERNAL WEB TABLE dm.sales_daily ({COLUMNS}) EXECUTE {command} "
        f"ON {cluster.coordinator} FORMAT 'CSV'",
    )

    run = _verify(cluster, root, dwh=DWH)

    assert _changed(run, cluster) == ({} if cluster.per_segment else PER_SEGMENT_COST)
    assert "cost.over_budget" not in run.findings["dwh.cost"]
    plan = _plan(run)
    assert plan.get("scanned_rows") is None
    if not cluster.per_segment:
        assert str(plan["evidence"]).startswith(
            "the plan reads sales_daily through an external or foreign scan"
        )


def test_a_mart_never_analysed_is_not_priced(cluster: Cluster, tmp_path: Path) -> None:
    """6.32.0 estimates a table it never analysed at 1 row under ORCA. Loading the rows
    analyses the table unless `gp_autostats_mode` is `none` (its default on 6 is
    `on_no_stats`), so the load turns it off."""
    root = _product(cluster, tmp_path, dwh=DWH)
    cluster.run("SET gp_autostats_mode = none")
    _moved(cluster, f"CREATE TABLE dm.sales_daily ({COLUMNS}) {DISTRIBUTED}")
    cluster.run("RESET gp_autostats_mode")

    run = _verify(cluster, root, dwh=DWH)

    assert _changed(run, cluster) == ({} if cluster.per_segment else PER_SEGMENT_COST)
    plan = _plan(run)
    assert plan.get("scanned_rows") is None
    if not cluster.per_segment:
        assert str(plan["evidence"]).startswith(
            "pg_stat_last_operation holds no ANALYZE of dm.sales_daily,"
        )


def test_a_role_set_role_reaches_that_can_write_blocks(cluster: Cluster, tmp_path: Path) -> None:
    """A `NOINHERIT` gate role holds none of its member role's INSERT, and may `SET ROLE` to
    it and write."""
    root = _product(cluster, tmp_path, dwh=DWH)
    cluster.run(f"ALTER ROLE {GATE_USER} NOINHERIT")
    cluster.run(f"CREATE ROLE {WRITER_USER} NOLOGIN")
    cluster.run(f"GRANT USAGE ON SCHEMA dm TO {WRITER_USER}")
    cluster.run(f"GRANT SELECT, INSERT ON dm.sales_daily TO {WRITER_USER}")
    cluster.run(f"GRANT {WRITER_USER} TO {GATE_USER}")

    run = _verify(cluster, root, dwh=DWH)

    assert run.checks["dwh.access"] == ("block", "access.role_writable")
    assert run.access["role"]["evidence"] == (
        f"granted INSERT on dm.sales_daily through SET ROLE {WRITER_USER}"
    )
    assert run.verdict == "block"


def test_a_drift_of_a_column_outside_the_distribution_is_graded(
    cluster: Cluster, tmp_path: Path
) -> None:
    """A wider numeric still takes `sum` and `trunc`, as on PostgreSQL 16; the distribution
    column is not the one retyped (Greengage refuses that, `0A000`)."""
    root = _product(cluster, tmp_path, dwh=DWH)
    _drift(cluster, "ALTER TABLE dm.sales_daily ALTER COLUMN revenue TYPE numeric(38,4)")

    run = _verify(cluster, root, dwh=DWH)

    assert _changed(run, cluster) == {"dwh.physical": ("review", "physical.type_drift")}
    _read_or_per_segment(run, cluster)
    assert run.verdict == "needs_review"
