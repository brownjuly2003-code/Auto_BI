"""E5: what a Greenplum/Greengage fork changes in the role and plan facts (ADR 0013).

Live, on Greengage 6.32.0 (the 9.4.26 kernel), Greengage 7.5.1 (the 12.22 kernel) and
PostgreSQL 16.15:

* a role granted INSERT, UPDATE and DELETE on a materialized view wrote it on Greengage 6
  (`INSERT 0 1`, `UPDATE 92`, `DELETE 92`; `TRUNCATE` refused, `42809`); 7.5.1 and 16.15
  refused each;
* a role holding INSERT on a partition or on an inheritance child of a mart wrote the mart's
  rows through it, the mart's own grants SELECT only (all three);
* Greengage 7.5.1 plans a scan node's rows per segment (`46` of 91 on two segments); 6.32.0
  plans the table (`91`), an external table at `1000000` and a table never analysed at 1 row
  under ORCA; `pg_stat_last_operation` holds an `ANALYZE` row for every analysed relation.

Every other test of the role facts runs against a vanilla `version()` and no descendant.
"""

from __future__ import annotations

import re
from typing import Any

import pytest

from auto_bi.verification import environment_probe as probe
from auto_bi.verification.environment import check_access, check_cost
from auto_bi.verification.environment_probe import collect
from tests.test_environment_probe import (
    DESCENDANTS,
    GG6,
    GG7,
    VANILLA,
    WRITE_STATEMENT,
    FakeEngine,
    RefusingEngine,
    priced,
)
from tests.test_postgres_column_write_privileges import (
    MART,
    column_sql,
    descendants_sql,
    no_table_writes,
    pg_questions,
    role_engine,
    table_sql,
)
from tests.test_postgres_relation_kinds import (
    EVERY_WRITE,
    MATVIEW,
    MATVIEW_CLEAN,
    TABLE_CLEAN,
    granted,
    kind_engine,
)
from tests.test_postgres_set_role_reach import reachable, reachable_on, role_row

SERVER = (
    "SELECT pg_catalog.version() AS version, "
    "pg_catalog.current_setting('server_version_num')::int AS kernel_num"
)
GG6_MATVIEW = (
    f"{MART} is a materialized view whose write grants count as a table's: Greengage Database "
    "6.32.0 runs on the PostgreSQL 9.4 kernel, where a materialized view takes INSERT, UPDATE "
    "and DELETE (Greengage 6.32.0, live)"
)
#: The clean evidence where the mart is a materialized view on a fork before 12: its
#: TRUNCATE grant was not counted, and the evidence names it rather than deny the grant.
GG6_MATVIEW_CLEAN = (
    "no INSERT, UPDATE, DELETE or TRUNCATE privilege on any in-scope mart but a materialized "
    "view, no INSERT, UPDATE or DELETE privilege on a materialized view and no INSERT or UPDATE "
    "privilege on any of their columns"
)
GG6_UNTRUNCATED = (
    f"{MART} is a materialized view, whose TRUNCATE grant was not counted: a kernel before 12 "
    "refuses a TRUNCATE of a materialized view (Greengage 6.32.0, `42809`, live)"
)
#: `version()` of the vanilla PostgreSQL 9.4.26 built from source (F3), its kernel 90426.
VANILLA_94 = "PostgreSQL 9.4.26 on x86_64-apple-darwin, compiled by Apple clang 15.0.0, 64-bit"
UNANSWERED_MATVIEW = (
    f"{MART} is a materialized view whose write grants count as a table's: version() went "
    "unanswered, so this server is not known to refuse its writes"
)


def on(engine: FakeEngine, server: dict[str, Any] | None) -> FakeEngine:
    """`engine`, whose `version()` answers as `server` does (`None`: an empty answer)."""
    engine.answers["version() AS version"] = [] if server is None else [server]
    return engine


def observe(engine: Any, scope: Any = None) -> Any:
    scope = scope or pg_questions()
    facts = collect(engine, scope, engine="greengage", target="stand")
    assert not any(WRITE_STATEMENT.match(sql) for sql in engine.asked)
    return scope, facts


# --- A. a materialized view on a fork before the 12 kernel ----------------------------------


def test_matview_write_grants_count_on_a_fork_before_the_12_kernel() -> None:
    engine = on(kind_engine("m", **EVERY_WRITE), GG6)

    scope, facts = observe(engine)

    assert facts.role.read_only is False
    assert facts.role.evidence == (
        f"granted INSERT on {MART}; UPDATE on {MART}; DELETE on {MART}; {GG6_MATVIEW}"
    )
    assert [item.code for item in check_access(scope, facts)] == ["access.role_writable"]
    assert column_sql(MART) in engine.asked
    assert engine.asked.count(SERVER) == 1


def clean_columns(engine: FakeEngine) -> FakeEngine:
    engine.answers[column_sql(MART)] = [{"column_insert": False, "column_update": False}]
    return engine


def test_truncate_alone_is_no_write_of_a_matview_on_a_fork_before_12() -> None:
    """Greengage 6.32.0 took INSERT, UPDATE and DELETE of a materialized view and refused its
    TRUNCATE (`42809`, live), so a TRUNCATE grant alone writes nothing there."""
    engine = clean_columns(on(kind_engine("m", truncate=True), GG6))

    scope, facts = observe(engine)

    assert facts.role.read_only is True
    assert facts.role.evidence == (
        f"{GG6_MATVIEW_CLEAN}; SET ROLE reaches no other role; {GG6_UNTRUNCATED}; {GG6_MATVIEW}"
    )
    assert check_access(scope, facts) == []


def test_truncate_alone_reached_through_set_role_is_no_write_on_a_fork_before_12() -> None:
    engine = clean_columns(on(kind_engine("m"), GG6))
    reachable(engine, [{"name": "writer", "superuser": False}])
    reachable_on(engine, MART, ["writer"], [{**role_row("writer", truncate=True), "relkind": "m"}])

    _, facts = observe(engine)

    assert facts.role.read_only is True
    assert facts.role.evidence.endswith(GG6_MATVIEW)


def test_an_unanswered_truncate_of_a_matview_on_a_fork_before_12_is_not_missed() -> None:
    engine = clean_columns(on(kind_engine("m", truncate=None), GG6))

    _, facts = observe(engine)

    assert facts.role.read_only is True


def test_truncate_alone_counts_when_the_server_went_unanswered() -> None:
    """Which server it is is not known, so neither is whether it refuses a TRUNCATE."""
    engine = clean_columns(on(kind_engine("m", truncate=True), None))

    _, facts = observe(engine)

    assert facts.role.read_only is False
    assert facts.role.evidence == f"granted TRUNCATE on {MART}; {UNANSWERED_MATVIEW}"


#: The shape Greenplum 6 gives `version()` (not run here: no Greenplum stand was built).
GREENPLUM6 = {
    "version": "PostgreSQL 9.4.24 (Greenplum Database 6.26.0 build commit:0000000) on "
    "x86_64-unknown-linux-gnu",
    "kernel_num": 90424,
}


def test_a_greenplum_server_is_a_fork_too() -> None:
    engine = on(kind_engine("m", **EVERY_WRITE), GREENPLUM6)

    _, facts = observe(engine)

    assert facts.role.read_only is False
    assert facts.role.evidence.endswith(
        "Greenplum Database 6.26.0 runs on the PostgreSQL 9.4 kernel, where a materialized "
        "view takes INSERT, UPDATE and DELETE (Greengage 6.32.0, live)"
    )


def test_matview_column_grants_count_on_a_fork_before_the_12_kernel() -> None:
    engine = on(kind_engine("m"), GG6)  # `kind_engine` grants INSERT and UPDATE on columns

    _, facts = observe(engine)

    assert facts.role.read_only is False
    assert facts.role.evidence == (
        f"granted INSERT on columns of {MART}; UPDATE on columns of {MART}; {GG6_MATVIEW}"
    )


@pytest.mark.parametrize(
    "server",
    [GG7, {**GG7, "kernel_num": 120000}, VANILLA, {"version": VANILLA_94, "kernel_num": 90426}],
)
def test_matview_write_grants_stay_uncounted_where_the_view_refuses_them(
    server: dict[str, Any],
) -> None:
    """Greengage 7.5.1 refuses each write (`42809`, live), as PostgreSQL 16.15 and 9.4.26 do."""
    engine = on(kind_engine("m", **EVERY_WRITE), server)

    _, facts = observe(engine)

    assert facts.role.read_only is True
    assert facts.role.evidence == (
        f"{MATVIEW_CLEAN}; SET ROLE reaches no other role; {MART} is {MATVIEW}"
    )
    assert column_sql(MART) not in engine.asked


@pytest.mark.parametrize(
    "answer",
    [
        None,
        {"version": "", "kernel_num": 90426},
        {"version": GG6["version"]},
        {"version": GG6["version"], "kernel_num": "90426"},
        {"version": GG6["version"], "kernel_num": True},
        {"version": None, "kernel_num": 120022},
        # a banner that does not read as PostgreSQL's (finding 1 of the E5 review)
        {"version": "90426", "kernel_num": 90426},
        {"version": "PostgreSQL 16.4", "kernel_num": 160004},
        {"version": "EnterpriseDB 16.4 on x86_64-pc-linux-gnu", "kernel_num": 160004},
        # a banner whose major is not the kernel's
        {**GG6, "kernel_num": 120022},
        {**VANILLA, "kernel_num": 90426},
        {"version": VANILLA_94, "kernel_num": 90500},
        {"version": "PostgreSQL 9 on x86_64-pc-linux-gnu", "kernel_num": 90426},
    ],
)
def test_an_unanswered_version_counts_matview_grants(answer: dict[str, Any] | None) -> None:
    engine = on(kind_engine("m", insert=True), answer)

    _, facts = observe(engine)

    assert facts.role.read_only is False
    assert facts.role.evidence == (
        f"granted INSERT on {MART}; UPDATE on columns of {MART}; {UNANSWERED_MATVIEW}"
    )


def test_a_refused_version_counts_matview_grants() -> None:
    engine = RefusingEngine(on(kind_engine("m", delete=True), GG7), "version()", sqlstate="42501")

    _, facts = observe(engine)

    assert facts.role.evidence == (
        f"granted DELETE on {MART}; INSERT on columns of {MART}; UPDATE on columns of {MART}; "
        f"{UNANSWERED_MATVIEW}"
    )


def test_a_clean_matview_on_a_fork_before_12_says_why_its_grants_counted() -> None:
    engine = on(kind_engine("m"), GG6)
    engine.answers[column_sql(MART)] = [{"column_insert": False, "column_update": False}]

    _, facts = observe(engine)

    assert facts.role.read_only is True
    assert facts.role.evidence == (
        f"{GG6_MATVIEW_CLEAN}; SET ROLE reaches no other role; {GG6_UNTRUNCATED}; {GG6_MATVIEW}"
    )


def test_a_role_set_role_reaches_writes_a_matview_on_a_fork_before_12() -> None:
    engine = on(kind_engine("m"), GG6)
    engine.answers[column_sql(MART)] = [{"column_insert": False, "column_update": False}]
    reachable(engine, [{"name": "writer", "superuser": False}])
    reachable_on(engine, MART, ["writer"], [{**role_row("writer", insert=True), "relkind": "m"}])

    _, facts = observe(engine)

    assert facts.role.read_only is False
    assert facts.role.evidence == (
        f"granted INSERT on {MART} through SET ROLE writer; {GG6_MATVIEW}"
    )
    assert engine.asked.count(SERVER) == 1


def test_a_table_mart_never_asks_what_the_server_is() -> None:
    engine = role_engine(insert=True)

    observe(engine)

    assert SERVER not in engine.asked


# --- B. partitions and inheritance children ------------------------------------------------


def child(name: str, oid: int = 1, **answers: Any) -> dict[str, Any]:
    """A descendant's row: every write answer false unless a test turns one on."""
    row: dict[str, Any] = {
        "oid": oid,
        "schema": "dm",
        "relname": name,
        **dict.fromkeys(("insert", "update", "delete", "truncate"), False),
        "column_insert": False,
        "column_update": False,
        "owner_name": "mart_owner",
        "owns_mart": False,
        "schema_owner_name": "schema_owner",
        "owns_schema": False,
    }
    row.update(answers)
    return row


def clean_engine(*rows: dict[str, Any]) -> FakeEngine:
    engine = role_engine()
    engine.answers[DESCENDANTS] = list(rows)
    return engine


@pytest.mark.parametrize("privilege", ["insert", "delete", "update", "truncate"])
def test_a_write_on_a_descendant_is_a_write_on_the_mart(privilege: str) -> None:
    """A declarative partition and an inheritance child are worded alike: both are rows of the
    mart, which `pg_inherits` lists the same way."""
    engine = clean_engine(child("sales_daily_2026_09", **{privilege: True}))

    scope, facts = observe(engine)

    assert facts.role.read_only is False
    assert facts.role.evidence == (
        f"granted {privilege.upper()} on dm.sales_daily_2026_09, a descendant of {MART}"
    )
    assert [item.code for item in check_access(scope, facts)] == ["access.role_writable"]
    assert engine.asked.count(descendants_sql(MART)) == 1


@pytest.mark.parametrize("privilege", ["insert", "update"])
def test_a_column_write_on_a_descendant_is_a_write_on_the_mart(privilege: str) -> None:
    engine = clean_engine(child("legacy", **{f"column_{privilege}": True}))

    _, facts = observe(engine)

    assert facts.role.evidence == (
        f"granted {privilege.upper()} on columns of dm.legacy, a descendant of {MART}"
    )


def test_a_table_grant_on_a_descendant_covers_its_column_answer() -> None:
    engine = clean_engine(child("legacy", insert=True, column_insert=True))

    _, facts = observe(engine)

    assert facts.role.evidence == f"granted INSERT on dm.legacy, a descendant of {MART}"


@pytest.mark.parametrize(
    ("flag", "owner", "kind"),
    [
        ("owns_mart", "owner_name", "ownership"),
        ("owns_schema", "schema_owner_name", "schema ownership"),
    ],
)
def test_owning_a_descendant_is_a_write_on_the_mart(flag: str, owner: str, kind: str) -> None:
    engine = clean_engine(child("legacy", **{flag: True, owner: "gate_ro"}))

    _, facts = observe(engine)

    assert facts.role.evidence == (
        f"granted {kind} of dm.legacy, a descendant of {MART}, by gate_ro, held through current "
        "role gate_ro (USAGE)"
    )


def test_many_descendants_are_counted_past_the_first_three() -> None:
    engine = clean_engine(*(child(f"p{n}", oid=n, insert=True) for n in range(1, 7)))

    _, facts = observe(engine)

    assert facts.role.evidence == (
        f"granted INSERT on dm.p1, dm.p2, dm.p3 and 3 more, descendants of {MART}"
    )


def test_clean_descendants_are_counted_in_the_evidence() -> None:
    engine = clean_engine(child("p1", oid=11), child("p2", oid=12))

    _, facts = observe(engine)

    assert facts.role.read_only is True
    assert facts.role.evidence == (
        "no INSERT, UPDATE, DELETE or TRUNCATE privilege on any in-scope mart or any of their "
        "2 descendants and no INSERT or UPDATE privilege on any of their columns; SET ROLE "
        "reaches no other role"
    )


def test_one_clean_descendant_is_named_in_the_singular() -> None:
    _, facts = observe(clean_engine(child("p1")))

    assert "any of their 1 descendant and" in facts.role.evidence


def test_refused_descendants_are_unreported() -> None:
    engine = RefusingEngine(role_engine(), "pg_inherits", sqlstate="42501")

    scope, facts = observe(engine)

    assert facts.role.read_only is False
    assert facts.role.evidence == (
        f"unreported write privileges on the descendants of {MART}, so read-only access is not "
        "established"
    )
    assert [item.code for item in check_access(scope, facts)] == ["access.role_writable"]


@pytest.mark.parametrize("field", ["insert", "column_update", "owns_schema", "owner_name"])
def test_an_unanswered_descendant_privilege_is_unreported(field: str) -> None:
    engine = clean_engine(child("p1", **{field: None}))

    _, facts = observe(engine)

    assert facts.role.read_only is False
    assert "dm.p1, a descendant of dm.sales_daily" in facts.role.evidence
    assert facts.role.evidence.startswith("unreported ")


@pytest.mark.parametrize(
    "broken", [{"oid": None}, {"oid": True}, {"oid": "x1"}, {"schema": ""}, {"relname": None}]
)
def test_a_descendant_without_a_name_is_unreported(broken: dict[str, Any]) -> None:
    engine = clean_engine(child("p1", **broken))

    _, facts = observe(engine)

    assert facts.role.evidence == (
        f"unreported the name of a descendant of {MART}, so read-only access is not established"
    )


def test_a_matview_answer_never_exempts_a_descendant() -> None:
    """A descendant's kind is not asked: the exemption is the mart's, on a server that refuses
    the view's writes."""
    engine = clean_engine(child("p1", insert=True, relkind="m"))

    _, facts = observe(engine)

    assert facts.role.evidence == f"granted INSERT on dm.p1, a descendant of {MART}"
    assert "relkind" not in descendants_sql(MART)


def test_descendants_are_asked_once_per_distinct_mart() -> None:
    scope = pg_questions()
    scope.tables.append(scope.tables[0].model_copy())
    engine = clean_engine()

    observe(engine, scope)

    assert engine.asked.count(descendants_sql(MART)) == 1


# --- B. the same through SET ROLE -----------------------------------------------------------


def reached_sql(oids: str) -> str:
    holder = "r.oid"
    privileges = ", ".join(
        f"pg_catalog.has_table_privilege({holder}, c.oid, '{privilege}') AS {privilege.lower()}"
        for privilege in ("INSERT", "UPDATE", "DELETE", "TRUNCATE")
    )
    columns = ", ".join(
        f"pg_catalog.has_any_column_privilege({holder}, c.oid, '{privilege}') AS "
        f"column_{privilege.lower()}"
        for privilege in ("INSERT", "UPDATE")
    )
    return (
        f"SELECT r.rolname AS name, c.oid AS oid, {privileges}, {columns}, "
        "pg_catalog.pg_get_userbyid(c.relowner) AS owner_name, "
        f"pg_catalog.pg_has_role({holder}, c.relowner, 'USAGE') AS owns_mart, "
        "pg_catalog.pg_get_userbyid(n.nspowner) AS schema_owner_name, "
        f"pg_catalog.pg_has_role({holder}, n.nspowner, 'USAGE') AS owns_schema "
        "FROM pg_catalog.pg_roles r CROSS JOIN pg_catalog.pg_class c "
        "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
        f"WHERE r.rolname IN ('writer') AND c.oid IN ({oids}) ORDER BY r.rolname, c.oid"
    )


def reached_engine(*rows: dict[str, Any]) -> FakeEngine:
    engine = clean_engine(child("p1", oid=11), child("p2", oid=12))
    reachable(engine, [{"name": "writer", "superuser": False}])
    reachable_on(engine, MART, ["writer"], [{**role_row("writer"), "relkind": "r"}])
    engine.answers[reached_sql("11, 12")] = list(rows)
    return engine


def test_a_role_set_role_reaches_writes_a_descendant() -> None:
    engine = reached_engine(
        {**child("p1", oid=11, delete=True), "name": "writer"},
        {**child("p2", oid=12), "name": "writer"},
    )

    _, facts = observe(engine)

    assert facts.role.read_only is False
    assert facts.role.evidence == (
        f"granted DELETE on dm.p1, a descendant of {MART}, through SET ROLE writer"
    )
    assert engine.asked.count(reached_sql("11, 12")) == 1


def test_a_reached_role_clean_on_every_descendant_stays_read_only() -> None:
    engine = reached_engine(
        {**child("p1", oid=11), "name": "writer"}, {**child("p2", oid=12), "name": "writer"}
    )

    _, facts = observe(engine)

    assert facts.role.read_only is True
    assert "any of their 2 descendants" in facts.role.evidence


def test_a_descendant_missing_from_the_reached_answer_is_unreported() -> None:
    engine = reached_engine({**child("p1", oid=11), "name": "writer"})

    _, facts = observe(engine)

    assert facts.role.evidence == (
        f"unreported write privileges of writer on dm.p2, a descendant of {MART}, so read-only "
        "access is not established"
    )


def test_a_refused_reached_descendant_question_is_unreported() -> None:
    engine = RefusingEngine(reached_engine(), "CROSS JOIN pg_catalog.pg_class c", sqlstate="42501")

    _, facts = observe(engine)

    assert facts.role.evidence == (
        f"unreported write privileges of writer on the descendants of {MART}, so read-only "
        "access is not established"
    )


def test_a_reached_role_is_not_asked_about_descendants_there_are_none_of() -> None:
    engine = clean_engine()
    reachable(engine, [{"name": "writer", "superuser": False}])
    reachable_on(engine, MART, ["writer"], [{**role_row("writer"), "relkind": "r"}])

    observe(engine)

    assert not any("CROSS JOIN pg_catalog.pg_class c" in sql for sql in engine.asked)


# --- C. the plan's scan estimate on a fork --------------------------------------------------


def scan(relation: str = "sales_daily", rows: int = 91, **node: Any) -> dict[str, Any]:
    return {"Node Type": "Seq Scan", "Relation Name": relation, "Plan Rows": rows, **node}


def planned(server: dict[str, Any] | None, *scans: dict[str, Any], analysed: Any = ...) -> Any:
    """A Greengage engine whose plan for the reference query scans `scans` under a Gather."""
    engine = on(role_engine(), server)
    document = [
        {
            "Plan": {
                "Node Type": "Gather Motion",
                "Plan Rows": 91,
                "Plans": [{"Node Type": "HashAggregate", "Plan Rows": 91, "Plans": list(scans)}],
            }
        }
    ]
    engine.answers["EXPLAIN (FORMAT JSON)"] = [{"QUERY PLAN": document}]
    engine.answers["EXPLAIN (VERBOSE, FORMAT JSON)"] = [{"QUERY PLAN": document}]
    if analysed is not ...:
        engine.answers["pg_stat_last_operation o"] = analysed
    return engine


def cost(engine: Any) -> tuple[Any, Any]:
    scope = priced(dialect="postgres")
    facts = collect(engine, scope, engine="greengage", target="stand")
    assert not any(WRITE_STATEMENT.match(sql) for sql in engine.asked)
    return facts.plans[0], [item.code for item in check_cost(scope, facts)]


def explained(engine: Any) -> list[str]:
    return [sql.split(" SELECT ", 1)[0] for sql in engine.asked if sql.startswith("EXPLAIN")]


ANALYSED = [{"schema": "dm", "relname": "sales_daily", "analyzed": True}]


def analysed_sql(listed: str) -> str:
    """Whether each scanned relation, and each relation below it at any depth, was analysed."""
    return (
        "SELECT n.nspname AS schema, c.relname AS relname, EXISTS (SELECT 1 FROM "
        "pg_catalog.pg_inherits k WHERE k.inhparent = c.oid) AS parent, EXISTS (SELECT 1 FROM "
        "pg_catalog.pg_stat_last_operation o WHERE o.classid = "
        "'pg_catalog.pg_class'::pg_catalog.regclass AND o.objid = c.oid "
        "AND o.staactionname = 'ANALYZE') AS analyzed "
        "FROM (WITH RECURSIVE tree(oid) AS (SELECT c.oid FROM pg_catalog.pg_class c "
        "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
        f"WHERE (n.nspname, c.relname) IN ({listed}) UNION SELECT i.inhrelid "
        "FROM pg_catalog.pg_inherits i JOIN tree t ON i.inhparent = t.oid) SELECT oid FROM tree) d "
        "JOIN pg_catalog.pg_class c ON c.oid = d.oid "
        "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace ORDER BY n.nspname, c.relname"
    )


def test_a_vanilla_plan_is_read_as_before() -> None:
    engine = planned(VANILLA, scan(rows=600))

    plan, codes = cost(engine)

    assert plan.scanned_rows == 600
    assert plan.evidence == "EXPLAIN (FORMAT JSON): 600 row(s) estimated scanning sales_daily"
    assert explained(engine) == ["EXPLAIN (FORMAT JSON)"]
    assert not any("pg_stat_last_operation" in sql for sql in engine.asked)
    assert codes == []


@pytest.mark.parametrize("server", [GG7, {**GG7, "kernel_num": 120000}])
def test_a_fork_on_the_12_kernel_plans_per_segment_and_is_not_read(
    server: dict[str, Any],
) -> None:
    engine = planned(server, scan(rows=46))

    plan, codes = cost(engine)

    assert plan.scanned_rows is None
    assert plan.evidence == (
        "Greengage Database 7.5.1 plans the rows a scan reads per segment, not per table "
        "(Greengage 7.5.1, live), and the gate does not scale them back, so its estimate is "
        "not read"
    )
    assert explained(engine) == ["EXPLAIN (FORMAT JSON)"]
    assert codes == ["cost.not_estimated"]


def test_a_fork_before_12_reads_an_analysed_plan_with_verbose() -> None:
    engine = planned(GG6, scan(Schema="dm"), analysed=ANALYSED)

    plan, codes = cost(engine)

    assert plan.scanned_rows == 91
    assert plan.evidence == (
        "EXPLAIN (VERBOSE, FORMAT JSON): 91 row(s) estimated scanning sales_daily"
    )
    assert explained(engine) == ["EXPLAIN (VERBOSE, FORMAT JSON)"]
    assert [sql for sql in engine.asked if "pg_stat_last_operation" in sql] == [
        analysed_sql("('dm', 'sales_daily')")
    ]
    assert codes == []


@pytest.mark.parametrize("node", ["External Scan", "Foreign Scan"])
def test_a_fork_before_12_does_not_read_an_external_scan(node: str) -> None:
    engine = planned(
        GG6, scan(Schema="dm"), scan("ext", 1000000, Schema="dm", **{"Node Type": node})
    )

    plan, codes = cost(engine)

    assert plan.scanned_rows is None
    assert plan.evidence.startswith("the plan reads ext through an external or foreign scan")
    assert "over_budget" not in " ".join(codes)
    assert codes == ["cost.not_estimated"]
    assert not any("pg_stat_last_operation" in sql for sql in engine.asked)


@pytest.mark.parametrize(
    "analysed",
    [
        [{"schema": "dm", "relname": "sales_daily", "analyzed": False}],
        [{"schema": "dm", "relname": "sales_daily", "analyzed": None}],
        [],
        [{"schema": "dm", "relname": "other", "analyzed": True}],
    ],
)
def test_a_fork_before_12_does_not_read_a_relation_never_analysed(analysed: Any) -> None:
    engine = planned(GG6, scan(Schema="dm"), analysed=analysed)

    plan, codes = cost(engine)

    assert plan.scanned_rows is None
    assert plan.evidence.startswith("pg_stat_last_operation holds no ANALYZE of dm.sales_daily,")
    assert codes == ["cost.not_estimated"]


def test_every_scanned_relation_must_be_analysed() -> None:
    engine = planned(
        GG6,
        scan("p1", 40, Schema="dm"),
        scan("p2", 51, Schema="dm"),
        analysed=[
            {"schema": "dm", "relname": "p1", "analyzed": True},
            {"schema": "dm", "relname": "p2", "analyzed": False},
        ],
    )

    plan, _ = cost(engine)

    assert plan.scanned_rows is None
    assert "no ANALYZE of dm.p2," in plan.evidence


def test_a_refused_last_operation_question_is_no_reading() -> None:
    engine = RefusingEngine(
        planned(GG6, scan(Schema="dm")), "pg_stat_last_operation", sqlstate="42501"
    )

    plan, codes = cost(engine)

    assert plan.scanned_rows is None
    assert plan.evidence.startswith("the engine refused pg_stat_last_operation")
    assert codes == ["cost.not_estimated"]


def test_a_scan_without_a_schema_is_no_reading_on_a_fork_before_12() -> None:
    engine = planned(GG6, scan(), analysed=ANALYSED)

    plan, _ = cost(engine)

    assert plan.scanned_rows is None
    assert plan.evidence.startswith("the plan did not name the schema of sales_daily")


@pytest.mark.parametrize("answer", [None, {"version": "PostgreSQL 16.4", "kernel_num": None}])
def test_an_unanswered_version_asks_the_plan_and_does_not_read_it(answer: Any) -> None:
    engine = planned(answer, scan(rows=600))

    plan, codes = cost(engine)

    assert plan.scanned_rows is None
    assert plan.evidence.startswith("version() went unanswered")
    assert explained(engine) == ["EXPLAIN (FORMAT JSON)"]
    assert codes == ["cost.not_estimated"]


def test_the_server_is_asked_once_for_the_matview_and_every_plan() -> None:
    engine = planned(GG6, scan(Schema="dm"), analysed=ANALYSED)
    engine.answers[table_sql(MART)] = granted("m")
    scope = priced(dialect="postgres")
    scope.plans.append(scope.plans[0].model_copy(update={"metric_ref": "metric://sales/x@1"}))

    facts = collect(engine, scope, engine="greengage", target="stand")

    assert [plan.scanned_rows for plan in facts.plans] == [91, 91]
    assert engine.asked.count(SERVER) == 1


def test_a_plan_for_another_dialect_never_asks_the_server() -> None:
    engine = planned(GG6, scan(Schema="dm"))

    collect(engine, priced(dialect="clickhouse"), engine="greengage", target="stand")

    assert SERVER not in engine.asked


# --- E5 review r1: the server banner (finding 1) ------------------------------------------

#: Vanilla banners, each with the kernel number its server reports. A compiler path after ` on `
#: that says Greenplum is the platform's business, not the product's.
VANILLA_BANNERS = [
    (
        "PostgreSQL 16.4 (Ubuntu 16.4-1.pgdg22.04+1) on x86_64-pc-linux-gnu, compiled by gcc "
        "(Ubuntu 11.4.0-1ubuntu1~22.04) 11.4.0, 64-bit",
        160004,
    ),
    (
        "PostgreSQL 16.4 (Homebrew) on aarch64-apple-darwin23.4.0, compiled by Apple clang "
        "version 15.0.0 (clang-1500.3.9.4), 64-bit",
        160004,
    ),
    ("PostgreSQL 16.15 on x86_64-pc-linux-gnu, compiled by gcc (GCC) 11.4.0, 64-bit", 160015),
    (
        "PostgreSQL 16.15 on x86_64-pc-linux-gnu, compiled by /opt/Greenplum/bin/gcc (GCC) "
        "11.4.0, 64-bit",
        160015,
    ),
    ("PostgreSQL 17beta1 on x86_64-pc-linux-gnu, compiled by gcc (GCC) 13.2.0, 64-bit", 170000),
    (VANILLA_94, 90426),
]


@pytest.mark.parametrize(("banner", "kernel"), VANILLA_BANNERS)
def test_a_vanilla_banner_is_read_as_vanilla(banner: str, kernel: int) -> None:
    engine = planned({"version": banner, "kernel_num": kernel}, scan(rows=600))

    plan, codes = cost(engine)

    assert plan.scanned_rows == 600
    assert explained(engine) == ["EXPLAIN (FORMAT JSON)"]
    assert codes == []
    assert probe._pg_server({"version": banner, "kernel_num": kernel}) == probe._PgServer(
        fork=None, version_num=kernel
    )


@pytest.mark.parametrize(
    ("answer", "fork"),
    [
        (GG6, "Greengage Database 6.32.0"),
        (GG7, "Greengage Database 7.5.1"),
        (GREENPLUM6, "Greenplum Database 6.26.0"),
    ],
)
def test_a_fork_is_named_by_its_product_field(answer: dict[str, Any], fork: str) -> None:
    assert probe._pg_server(answer) == probe._PgServer(fork=fork, version_num=answer["kernel_num"])


def test_a_fork_that_does_not_name_greenplum_or_greengage_reads_as_vanilla() -> None:
    """A known boundary: the product field is all the gate reads, and Cloudberry's says
    Cloudberry."""
    banner = "PostgreSQL 14.4 (Apache Cloudberry 1.6.0 build 1) on x86_64-pc-linux-gnu, 64-bit"

    server = probe._pg_server({"version": banner, "kernel_num": 140004})

    assert server == probe._PgServer(fork=None, version_num=140004)


#: A banner that names its kernel after something else: read from its first character, it is
#: not the banner the gate knows, however vanilla its tail reads.
KERNEL_SECOND = "Greengage Database 6.32.0 on PostgreSQL 9.4.26 on x86_64-unknown-linux-gnu"


@pytest.mark.parametrize(
    "answer",
    [
        {"version": "90426", "kernel_num": 90426},
        {**GG6, "kernel_num": 120022},
        {"version": KERNEL_SECOND, "kernel_num": 90426},
    ],
)
def test_an_unreadable_banner_is_no_reading_of_the_plan(answer: dict[str, Any]) -> None:
    """`version()` answering `90426` said nothing about the product, a 6.32.0 banner over a
    12.22 kernel contradicts itself, and a banner that does not begin with `PostgreSQL` is not
    read from its middle: the matview rule counts the grants (above) and the plan rule reads
    nothing."""
    engine = planned(answer, scan(rows=600))

    plan, codes = cost(engine)

    assert plan.scanned_rows is None
    assert plan.evidence.startswith("version() went unanswered")
    assert codes == ["cost.not_estimated"]


# --- E5 review r1: catalog names under a hostile search_path (finding 2) -------------------

#: The catalogs and functions the questions E5 added name; each must come through `pg_catalog.`.
CATALOG_NAMES = (
    "pg_inherits",
    "pg_class",
    "pg_namespace",
    "pg_roles",
    "pg_stat_last_operation",
    "pg_get_userbyid",
    "pg_has_role",
    "has_table_privilege",
    "has_any_column_privilege",
    "to_regclass",
    "version",
    "current_setting",
    "regclass",
)
UNQUALIFIED = re.compile(
    r"(?<![\w.'])(" + "|".join(CATALOG_NAMES) + r")\b(?=\s*\(|\s+[a-z]\b|\s*$|\s+(?:ON|WHERE)\b)"
    r"|::(?!pg_catalog\.)(?!int\b)(\w+)"
)


class ShadowingEngine:
    """A session whose `search_path` puts a schema of the role's first, where a relation named
    `pg_inherits` is empty: an unqualified question reads it, a qualified one the catalog."""

    def __init__(self, inner: FakeEngine) -> None:
        self.inner = inner
        self.asked = inner.asked

    def __call__(self, sql: str) -> list[dict[str, Any]]:
        if re.search(r"(?<!pg_catalog\.)\bpg_inherits\b", sql):
            self.asked.append(sql)
            return []
        return self.inner(sql)


def test_a_shadowed_pg_inherits_does_not_hide_a_written_descendant() -> None:
    engine = ShadowingEngine(clean_engine(child("p1", insert=True)))

    scope, facts = observe(engine)

    assert facts.role.read_only is False
    assert facts.role.evidence == f"granted INSERT on dm.p1, a descendant of {MART}"
    assert [item.code for item in check_access(scope, facts)] == ["access.role_writable"]


def e5_questions() -> list[str]:
    """Every question E5 added, asked in one run: the server, the descendants of the current
    role and of a reached one, and the analysed relations of an older fork's plan."""
    engine = planned(GG6, scan(Schema="dm"), analysed=ANALYSED)
    engine.answers[table_sql(MART)] = granted("m")
    engine.answers[DESCENDANTS] = [child("p1", oid=11)]
    reachable(engine, [{"name": "writer", "superuser": False}])
    reachable_on(engine, MART, ["writer"], [{**role_row("writer"), "relkind": "m"}])
    collect(engine, priced(dialect="postgres"), engine="greengage", target="stand")
    markers = ("version()", "pg_inherits", "pg_stat_last_operation", "CROSS JOIN")
    return [sql for sql in engine.asked if any(marker in sql for marker in markers)]


def test_every_question_e5_added_names_its_catalogs_through_pg_catalog() -> None:
    asked = e5_questions()

    assert len(asked) == 4
    assert {sql for sql in asked if UNQUALIFIED.search(sql)} == set()


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT version() AS version",
        "SELECT 1 FROM pg_inherits i",
        "SELECT 1 FROM pg_catalog.pg_class c JOIN pg_namespace n ON true",
        "SELECT has_table_privilege(r.oid, c.oid, 'INSERT')",
        "SELECT 'pg_class'::regclass",
    ],
)
def test_the_qualification_check_sees_an_unqualified_name(sql: str) -> None:
    assert UNQUALIFIED.search(sql)


# --- E5 review r1: a dynamic scan reads the leaves (finding 3) -----------------------------


def leaf(name: str, analysed: bool = True, parent: bool = False) -> dict[str, Any]:
    return {"schema": "dm", "relname": name, "parent": parent, "analyzed": analysed}


def dynamic(analysed: list[dict[str, Any]]) -> Any:
    """ORCA's plan of a partitioned mart on Greengage 6.32.0 (live): one `Dynamic Seq Scan`
    naming only the root, under a `Sequence` with its `Partition Selector`."""
    return planned(
        GG6,
        {
            "Node Type": "Sequence",
            "Plan Rows": 41,
            "Plans": [
                {"Node Type": "Partition Selector", "Plan Rows": 100},
                scan("multi", 41, Schema="dm", **{"Node Type": "Dynamic Seq Scan"}),
            ],
        },
        analysed=analysed,
    )


def test_a_dynamic_scan_over_a_leaf_never_analysed_is_not_read() -> None:
    engine = dynamic(
        [
            leaf("multi", parent=True),
            leaf("multi_1_prt_1", analysed=False, parent=True),
            leaf("multi_1_prt_1_2_prt_s1"),
            leaf("multi_1_prt_1_2_prt_new", analysed=False),
        ]
    )

    plan, codes = cost(engine)

    assert plan.scanned_rows is None
    assert plan.evidence.startswith(
        "pg_stat_last_operation holds no ANALYZE of dm.multi_1_prt_1_2_prt_new, "
    )
    assert codes == ["cost.not_estimated"]
    assert [sql for sql in engine.asked if "pg_stat_last_operation" in sql] == [
        analysed_sql("('dm', 'multi')")
    ]


def test_a_dynamic_scan_over_analysed_leaves_is_read() -> None:
    """`ANALYZE` of the root writes no row for a middle level of legacy subpartitions, which
    holds no rows (Greengage 6.32.0, live)."""
    engine = dynamic(
        [
            leaf("multi", parent=True),
            leaf("multi_1_prt_1", analysed=False, parent=True),
            leaf("multi_1_prt_1_2_prt_s1"),
            leaf("multi_1_prt_1_2_prt_other"),
        ]
    )

    plan, codes = cost(engine)

    assert plan.scanned_rows == 41
    assert codes == []


def test_a_scanned_relation_never_analysed_is_not_read_though_it_has_children() -> None:
    engine = dynamic([leaf("multi", analysed=False, parent=True), leaf("multi_1_prt_1")])

    plan, _ = cost(engine)

    assert plan.scanned_rows is None
    assert "no ANALYZE of dm.multi," in plan.evidence


def test_a_descendant_whose_name_went_unreported_is_not_read() -> None:
    engine = dynamic([leaf("multi", parent=True), {"parent": False, "analyzed": False}])

    plan, _ = cost(engine)

    assert plan.scanned_rows is None
    assert "no ANALYZE of a relation whose name went unreported," in plan.evidence


# --- E5 review r1: the shape of an older fork's plan (findings 4 and 5) ---------------------


def tree(server: dict[str, Any] | None, root: dict[str, Any], analysed: Any = ...) -> Any:
    """An engine whose plan is `root`, under nothing."""
    engine = on(role_engine(), server)
    document = [{"Plan": root}]
    engine.answers["EXPLAIN (FORMAT JSON)"] = [{"QUERY PLAN": document}]
    engine.answers["EXPLAIN (VERBOSE, FORMAT JSON)"] = [{"QUERY PLAN": document}]
    if analysed is not ...:
        engine.answers["pg_stat_last_operation o"] = analysed
    return engine


def node(kind: str, rows: int, *plans: dict[str, Any], **fields: Any) -> dict[str, Any]:
    return {"Node Type": kind, "Plan Rows": rows, **fields, "Plans": list(plans)}


def analysed(*names: str) -> list[dict[str, Any]]:
    return [leaf(name) for name in names]


def nested_loop(inner: dict[str, Any]) -> dict[str, Any]:
    """600 outer rows, each joined to a parametrized two-row index scan: 1800 rows read, while
    the scans' estimates sum to 602."""
    return node(
        "Nested Loop",
        1200,
        scan("orders", 600, Schema="dm", **{"Parent Relationship": "Outer"}),
        inner,
    )


INNER_INDEX = scan("lines", 2, Schema="dm", **{"Node Type": "Index Scan"})
BITMAP = node(
    "Bitmap Heap Scan",
    1,
    node("Bitmap Index Scan", 50000, **{"Index Name": "lines_idx"}),
    **{"Relation Name": "lines", "Schema": "dm", "Recheck Cond": "(x = 1)"},
)


@pytest.mark.parametrize(
    ("root", "reason"),
    [
        (
            node(
                "Append",
                50012,
                scan("heap", 12, Schema="dm"),
                node("Foreign Scan", 50000),
            ),
            "the plan reads a relation it does not name through an external or foreign scan",
        ),
        (
            node("Append", 50012, scan("heap", 12, Schema="dm"), node("Function Scan", 50000)),
            "the plan has a Function Scan that names no relation",
        ),
        (
            nested_loop({**INNER_INDEX, "Parent Relationship": "Inner"}),
            "the plan runs its Index Scan of lines in the inner side of a Nested Loop",
        ),
        (
            nested_loop(INNER_INDEX),
            "the plan runs its Index Scan of lines in the inner side of a Nested Loop",
        ),
        (
            node(
                "Seq Scan",
                600,
                {**node("Aggregate", 1, INNER_INDEX), "Parent Relationship": "SubPlan"},
                **{"Relation Name": "orders", "Schema": "dm"},
            ),
            "the plan runs its Index Scan of lines in a SubPlan",
        ),
        (
            node("Aggregate", 1, BITMAP),
            "the plan reads through a Bitmap Heap Scan of lines, whose row estimate counts the "
            "rows left after its recheck",
        ),
        (
            node("Aggregate", 1, {**BITMAP, "Node Type": "Dynamic Bitmap Heap Scan"}),
            "the plan reads through a Dynamic Bitmap Heap Scan of lines, whose row estimate "
            "counts the rows left after its recheck",
        ),
    ],
)
def test_a_plan_whose_shape_is_not_a_sum_of_table_reads_is_not_read_on_a_fork_before_12(
    root: dict[str, Any], reason: str
) -> None:
    engine = tree(GG6, root, analysed=analysed("heap", "orders", "lines"))

    plan, codes = cost(engine)

    assert plan.scanned_rows is None
    assert plan.evidence.startswith(reason)
    assert codes == ["cost.not_estimated"]
    assert not any("pg_stat_last_operation" in sql for sql in engine.asked)


def test_a_hash_join_of_two_analysed_tables_is_read_on_a_fork_before_12() -> None:
    """The control: a join whose scans each run once, under a `Subquery Scan` and a `Hash`."""
    root = node(
        "Subquery Scan",
        600,
        node(
            "Hash Join",
            600,
            scan("orders", 600, Schema="dm", **{"Parent Relationship": "Outer"}),
            node("Hash", 50, scan("stores", 50, Schema="dm"), **{"Parent Relationship": "Inner"}),
        ),
    )
    engine = tree(GG6, root, analysed=analysed("orders", "stores"))

    plan, codes = cost(engine)

    assert plan.scanned_rows == 650
    assert codes == []


@pytest.mark.parametrize(
    ("root", "rows"),
    [
        (nested_loop({**INNER_INDEX, "Parent Relationship": "Inner"}), 602),
        (node("Aggregate", 1, BITMAP), 1),
    ],
)
def test_vanilla_reads_the_same_shapes_as_before(root: dict[str, Any], rows: int) -> None:
    """Vanilla is not changed by E5; its reading of these shapes is in the backlog."""
    plan, codes = cost(tree(VANILLA, root))

    assert plan.scanned_rows == rows
    assert codes == []


# --- E5 review r1: descendants by oid, and their names (finding 8) -------------------------


def test_a_descendant_reached_by_two_paths_is_named_once() -> None:
    """A diamond: `UNION` asks for each relation once; an answer that still repeats one is
    read once."""
    grandchild = child("grandchild", oid=7, schema="archive", insert=True)
    engine = clean_engine(grandchild, dict(grandchild))

    _, facts = observe(engine)

    assert facts.role.evidence == f"granted INSERT on archive.grandchild, a descendant of {MART}"
    assert ") UNION SELECT i.inhrelid" in descendants_sql(MART)
    assert "UNION ALL" not in descendants_sql(MART)


def test_a_descendant_shared_by_two_marts_is_counted_once() -> None:
    other = "dm.sales_weekly"
    scope = pg_questions()
    scope.tables.append(scope.tables[0].model_copy(update={"table": other}))
    engine = clean_engine(child("shared", oid=9))
    engine.answers[table_sql(other)] = [no_table_writes()]

    _, facts = observe(engine, scope)

    assert facts.role.read_only is True
    assert "any of their 1 descendant and" in facts.role.evidence


def test_descendant_names_that_would_read_alike_are_quoted() -> None:
    engine = clean_engine(
        child("c", oid=1, schema="a.b", insert=True),
        child("b.c", oid=2, schema="a", insert=True),
        child('x"y', oid=3, schema="Sales", insert=True),
    )

    _, facts = observe(engine)

    assert facts.role.evidence == (
        f'granted INSERT on "a.b".c, a."b.c", "Sales"."x""y", descendants of {MART}'
    )


# --- E5 review r1: which reason is said (finding 9) ----------------------------------------


@pytest.mark.parametrize(
    ("server", "reason"),
    [
        (GG7, "Greengage Database 7.5.1 plans the rows a scan reads per segment"),
        (None, "version() went unanswered"),
    ],
)
def test_the_server_reason_comes_before_a_filter_and_an_empty_plan(
    server: dict[str, Any] | None, reason: str
) -> None:
    for engine in (
        planned(server, scan(rows=46, Filter="(store_id = 1)")),
        planned(server, node("Result", 1, **{"One-Time Filter": "false"})),
    ):
        plan, codes = cost(engine)

        assert plan.scanned_rows is None
        assert plan.evidence.startswith(reason)
        assert codes == ["cost.not_estimated"]


def test_a_written_descendant_is_said_before_an_unanswered_one() -> None:
    """The mart's own rule since before E5: what was granted is said; what went unanswered is
    said only when nothing was granted."""
    engine = clean_engine(child("p1", oid=1, insert=True), child("p2", oid=2, column_update=None))

    _, facts = observe(engine)

    assert facts.role.read_only is False
    assert facts.role.evidence == f"granted INSERT on dm.p1, a descendant of {MART}"


# --- E5 review r1: an oid as the catalog answers it (finding 14) ---------------------------


@pytest.mark.parametrize("oid", ["²", "١٢", 0, -1, 4294967296, "4294967296", 1.5, "", " 7"])
def test_a_descendant_with_a_malformed_oid_is_unreported(oid: Any) -> None:
    engine = clean_engine(child("p1", oid=oid))

    _, facts = observe(engine)

    assert facts.role.evidence == (
        f"unreported the name of a descendant of {MART}, so read-only access is not established"
    )


@pytest.mark.parametrize("oid", [7, "7", 4294967295, "4294967295"])
def test_an_oid_in_range_names_a_descendant(oid: Any) -> None:
    _, facts = observe(clean_engine(child("p1", oid=oid)))

    assert facts.role.read_only is True


def test_a_reached_row_is_read_by_an_oid_answered_as_digits() -> None:
    """A driver may hand an oid back as text; the reached role's row is still that descendant's."""
    engine = reached_engine(
        {**child("p1", oid="11", delete=True), "name": "writer"},
        {**child("p2", oid="12"), "name": "writer"},
    )

    _, facts = observe(engine)

    assert facts.role.evidence == (
        f"granted DELETE on dm.p1, a descendant of {MART}, through SET ROLE writer"
    )


def test_a_reached_row_with_a_malformed_oid_is_unreported() -> None:
    engine = reached_engine(
        {**child("p1", oid="²", delete=True), "name": "writer"},
        {**child("p2", oid=12), "name": "writer"},
    )

    _, facts = observe(engine)

    assert facts.role.evidence == (
        f"unreported write privileges of writer on dm.p1, a descendant of {MART}, so read-only "
        "access is not established"
    )


# --- E5 review r2: a banner MSVC wrote (finding A1) ----------------------------------------

#: Vanilla PostgreSQL built for Windows with MSVC: no platform, no product field, the compiler
#: right after the version and its tail (a pre-release's `beta1`, `rc1`).
MSVC_BANNERS = [
    ("PostgreSQL 13.2, compiled by Visual C++ build 1914, 64-bit", 130002),
    ("PostgreSQL 9.6.24, compiled by Visual C++ build 1800, 64-bit", 90624),
    ("PostgreSQL 15beta1, compiled by Visual C++ build 1914, 64-bit", 150000),
    ("PostgreSQL 16rc1, compiled by Visual C++ build 1937, 32-bit", 160000),
]


@pytest.mark.parametrize(("banner", "kernel"), MSVC_BANNERS)
def test_an_msvc_banner_reads_as_vanilla(banner: str, kernel: int) -> None:
    unix = banner.split(",", 1)[0] + " on x86_64-pc-linux-gnu, compiled by gcc (GCC) 11.4.0, 64-bit"
    evidence = []
    for answer in (banner, unix):
        engine = on(kind_engine("m", **EVERY_WRITE), {"version": answer, "kernel_num": kernel})

        _, facts = observe(engine)

        assert facts.role.read_only is True
        evidence.append(facts.role.evidence)
    assert (
        evidence[0]
        == evidence[1]
        == (f"{MATVIEW_CLEAN}; SET ROLE reaches no other role; {MART} is {MATVIEW}")
    )
    plan, codes = cost(planned({"version": banner, "kernel_num": kernel}, scan(rows=600)))
    assert plan.scanned_rows == 600
    assert codes == []
    assert probe._pg_server({"version": banner, "kernel_num": kernel}) == probe._PgServer(
        fork=None, version_num=kernel
    )


@pytest.mark.parametrize(
    "answer",
    [
        # the major is not the kernel's
        {"version": MSVC_BANNERS[0][0], "kernel_num": 90624},
        {"version": MSVC_BANNERS[1][0], "kernel_num": 130002},
        # `, compiled by Visual C++` not right after the version
        {
            "version": "PostgreSQL 9.4.26 (Greengage Database 6.32.0 build 1), compiled by "
            "Visual C++ build 1914, 64-bit",
            "kernel_num": 90426,
        },
        {
            "version": "PostgreSQL 13.2 , compiled by Visual C++ build 1914, 64-bit",
            "kernel_num": 130002,
        },
        {
            "version": "PostgreSQL 13.2,x, compiled by Visual C++ build 1914, 64-bit",
            "kernel_num": 130002,
        },
        # cut off before the build number or the word size, or a word size MSVC never wrote
        {"version": "PostgreSQL 9.4.26, compiled by Visual C++ build ", "kernel_num": 90426},
        {
            "version": "PostgreSQL 9.4.26, compiled by Visual C++ build , 64-bit",
            "kernel_num": 90426,
        },
        {"version": "PostgreSQL 9.4.26, compiled by Visual C++ build 1914", "kernel_num": 90426},
        {"version": "PostgreSQL 9.4.26, compiled by Visual C++ build 1914, ", "kernel_num": 90426},
        {
            "version": "PostgreSQL 9.4.26, compiled by Visual C++ build 1914, 128-bit",
            "kernel_num": 90426,
        },
        {"version": "PostgreSQL 13.2, compiled by gcc 11.4.0, 64-bit", "kernel_num": 130002},
    ],
)
def test_an_msvc_banner_that_does_not_read_is_no_answer(answer: dict[str, Any]) -> None:
    engine = on(kind_engine("m", insert=True), answer)

    _, facts = observe(engine)

    assert probe._pg_server(answer) is None
    assert facts.role.read_only is False
    assert facts.role.evidence == (
        f"granted INSERT on {MART}; UPDATE on columns of {MART}; {UNANSWERED_MATVIEW}"
    )


# --- E5 review r2: the recursive side of a Recursive Union (finding A2) --------------------


def recursive(base: dict[str, Any], step: dict[str, Any]) -> dict[str, Any]:
    """The shape Greengage 6.32.0 gave a recursive walk over 600 edges (live, under ORCA and
    the planner alike): `base` its non-recursive side, `step` its recursive one."""
    return node(
        "Aggregate",
        1,
        node(
            "Subquery Scan",
            101,
            node("Recursive Union", 101, base, step, **{"Parent Relationship": "Subquery"}),
        ),
    )


def step(*below: dict[str, Any], **fields: Any) -> dict[str, Any]:
    """The recursive side: a join of the work table with what lies `below` its Hash."""
    return node(
        "Hash Join",
        10,
        node("WorkTable Scan", 10, **{"CTE Name": "walk", "Parent Relationship": "Outer"}),
        node("Hash", 600, *below, **{"Parent Relationship": "Inner"}),
        **fields,
    )


EDGES = scan("edges", 600, Schema="dm", **{"Parent Relationship": "Outer"})
BASE = scan("edges", 1, Schema="dm", **{"Parent Relationship": "Outer"})
RECURSIVE_REASON = (
    "the plan runs its Seq Scan of edges in the recursive side of a Recursive Union, once for "
    "each round of the recursion, so its row estimate is not what the query reads"
)


@pytest.mark.parametrize(
    "root",
    [
        recursive(
            BASE, step(node("Broadcast Motion", 1200, EDGES), **{"Parent Relationship": "Inner"})
        ),
        # the plan does not say which side is which: the second child is the recursive one
        recursive(
            {**BASE, "Parent Relationship": None},
            step(node("Broadcast Motion", 1200, EDGES)),
        ),
    ],
)
def test_a_scan_on_the_recursive_side_is_not_read_on_a_fork_before_12(root: dict[str, Any]) -> None:
    engine = tree(GG6, root, analysed=analysed("edges"))

    plan, codes = cost(engine)

    assert plan.scanned_rows is None
    assert plan.evidence.startswith(RECURSIVE_REASON)
    assert codes == ["cost.not_estimated"]


def test_a_scan_on_the_non_recursive_side_is_read_on_a_fork_before_12() -> None:
    root = recursive(
        {**EDGES, "Parent Relationship": "Outer"},
        step(
            node("Values Scan", 2, **{"Parent Relationship": "Outer"}),
            **{"Parent Relationship": "Inner"},
        ),
    )
    engine = tree(GG6, root, analysed=analysed("edges"))

    plan, codes = cost(engine)

    assert plan.scanned_rows == 600
    assert codes == []


def test_vanilla_reads_a_recursive_union_as_before() -> None:
    root = recursive(BASE, step(EDGES, **{"Parent Relationship": "Inner"}))

    plan, codes = cost(tree(VANILLA, root))

    assert plan.scanned_rows == 601
    assert codes == []


# --- E5 review r2: an oid past what int() takes (finding A3) -------------------------------

TOO_LONG = "9" * 4301


def test_a_descendant_whose_oid_is_past_int_is_unreported() -> None:
    _, facts = observe(clean_engine(child("p1", oid=TOO_LONG)))

    assert facts.role.evidence == (
        f"unreported the name of a descendant of {MART}, so read-only access is not established"
    )


def test_a_reached_row_whose_oid_is_past_int_is_unreported() -> None:
    engine = reached_engine(
        {**child("p1", oid=TOO_LONG, delete=True), "name": "writer"},
        {**child("p2", oid=12), "name": "writer"},
    )

    _, facts = observe(engine)

    assert facts.role.evidence == (
        f"unreported write privileges of writer on dm.p1, a descendant of {MART}, so read-only "
        "access is not established"
    )


@pytest.mark.parametrize("oid", ["0" * 30 + "7", "0" * 30 + "4294967295"])
def test_leading_zeros_do_not_count_against_an_oid(oid: str) -> None:
    _, facts = observe(clean_engine(child("p1", oid=oid)))

    assert facts.role.read_only is True


# --- E5 review r2: TRUNCATE on an older fork's materialized view (finding A4) --------------


def test_a_reached_clean_matview_on_a_fork_before_12_does_not_deny_truncate() -> None:
    engine = clean_columns(on(kind_engine("m"), GG6))
    reachable(engine, [{"name": "writer", "superuser": False}])
    reachable_on(engine, MART, ["writer"], [{**role_row("writer", truncate=True), "relkind": "m"}])

    _, facts = observe(engine)

    assert facts.role.read_only is True
    assert facts.role.evidence == (
        f"{GG6_MATVIEW_CLEAN}, for this role or any role SET ROLE reaches (writer); "
        f"{GG6_UNTRUNCATED}; {GG6_MATVIEW}"
    )


def test_a_clean_matview_on_an_unanswered_server_keeps_its_clean_evidence() -> None:
    """The control: which server it is is not known, so its TRUNCATE grant was counted, and the
    evidence denies one as it did."""
    engine = clean_columns(on(kind_engine("m"), None))

    _, facts = observe(engine)

    assert facts.role.read_only is True
    assert facts.role.evidence == (
        f"{TABLE_CLEAN}; SET ROLE reaches no other role; {UNANSWERED_MATVIEW}"
    )


def test_a_table_mart_on_a_fork_before_12_keeps_its_clean_evidence() -> None:
    """The control: no materialized view, so the evidence is the one it was."""
    engine = clean_columns(on(kind_engine("r"), GG6))
    reachable(engine, [{"name": "writer", "superuser": False}])
    reachable_on(engine, MART, ["writer"], [{**role_row("writer"), "relkind": "r"}])

    _, facts = observe(engine)

    assert facts.role.read_only is True
    assert facts.role.evidence == (
        f"{TABLE_CLEAN}, for this role or any role SET ROLE reaches (writer)"
    )
    assert observe(clean_columns(on(kind_engine("r"), GG6)))[1].role.evidence == (
        f"{TABLE_CLEAN}; SET ROLE reaches no other role"
    )


# --- E5 review r2: a descendant of two marts (finding A5) ----------------------------------


def two_marts() -> tuple[Any, str]:
    other = "dm.sales_weekly"
    scope = pg_questions()
    scope.tables.append(scope.tables[0].model_copy(update={"table": other}))
    return scope, other


def test_a_written_descendant_of_two_marts_is_named_once_for_each() -> None:
    scope, other = two_marts()
    engine = clean_engine(child("shared", oid=9, insert=True))
    engine.answers[table_sql(other)] = [no_table_writes()]

    _, facts = observe(engine, scope)

    assert facts.role.read_only is False
    assert facts.role.evidence == (
        f"granted INSERT on dm.shared, a descendant of {MART}; "
        f"INSERT on dm.shared, a descendant of {other}"
    )


def test_a_reached_write_on_a_descendant_of_two_marts_is_named_once_for_each() -> None:
    scope, other = two_marts()
    engine = clean_engine(child("shared", oid=9))
    engine.answers[table_sql(other)] = [no_table_writes()]
    reachable(engine, [{"name": "writer", "superuser": False}])
    for mart in (MART, other):
        reachable_on(engine, mart, ["writer"], [{**role_row("writer"), "relkind": "r"}])
    engine.answers[reached_sql("9")] = [{**child("shared", oid=9, insert=True), "name": "writer"}]

    _, facts = observe(engine, scope)

    assert facts.role.read_only is False
    assert facts.role.evidence == (
        f"granted INSERT on dm.shared, a descendant of {MART}, through SET ROLE writer; "
        f"INSERT on dm.shared, a descendant of {other}, through SET ROLE writer"
    )


# --- E5 review r3: leading zeros past what int() takes (r1 finding 14) ---------------------

PADDED = "0" * 4301


def test_a_descendant_oid_behind_leading_zeros_past_int_is_read() -> None:
    _, facts = observe(clean_engine(child("p1", oid=PADDED + "9", insert=True)))

    assert facts.role.evidence == f"granted INSERT on dm.p1, a descendant of {MART}"
    assert probe._pg_oid(PADDED + "9") == 9


def test_a_reached_oid_behind_leading_zeros_past_int_is_read() -> None:
    engine = reached_engine(
        {**child("p1", oid=PADDED + "11", delete=True), "name": "writer"},
        {**child("p2", oid=PADDED + "12"), "name": "writer"},
    )

    _, facts = observe(engine)

    assert facts.role.evidence == (
        f"granted DELETE on dm.p1, a descendant of {MART}, through SET ROLE writer"
    )


@pytest.mark.parametrize("zeros", ["0", "0" * 11, PADDED])
def test_a_string_of_zeros_is_no_oid(zeros: str) -> None:
    _, facts = observe(clean_engine(child("p1", oid=zeros)))
    assert facts.role.evidence == (
        f"unreported the name of a descendant of {MART}, so read-only access is not established"
    )

    engine = reached_engine(
        {**child("p1", oid=zeros, delete=True), "name": "writer"},
        {**child("p2", oid=12), "name": "writer"},
    )
    _, facts = observe(engine)
    assert facts.role.evidence == (
        f"unreported write privileges of writer on dm.p1, a descendant of {MART}, so read-only "
        "access is not established"
    )
