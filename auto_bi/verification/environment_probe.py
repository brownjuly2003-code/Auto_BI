"""Collecting §8.2 step 7's facts from a running engine — the IO half of `environment.py`.

Catalog and plan questions go through `RunQuery`, the read-only callable introspection, the
SQL guard and the advisor already share. Exact-query cost facts arrive through the separate
bounded callable in `runtime_probe.py`, because an arbitrarily large result must never be
materialised into `RunQuery`'s list. Nothing in this module decides anything — it asks,
normalises and hands typed facts back for the pure rules to grade.

Catalog values are string literals, separate from COUNT/MAX identifiers. ClickHouse
doubles backslashes and quotes; PostgreSQL uses E strings with both doubled when a value
contains a backslash, and ordinary quoted strings otherwise. PostgreSQL relation arguments
quote schema and table separately inside that literal, preserving their case in every
privilege, ownership, column and row-security question, as presence and COUNT/MAX do.
Both engines split a mart name at its first dot into exactly two parts. COUNT/MAX
validates each part whole, so a further dot or an inner double quote is refused.
Gate PostgreSQL connections request UTF8 client encoding and
standard_conforming_strings=on and check both before each explicit execute or stream and
transaction start; result capture also checks after reading its result inside its transaction.
Transaction exit has no separate check. Literal preservation assumes those settings and a value
representable in the database encoding; callers supplying their own RunQuery must provide
its settings. Absence and PostgreSQL unreadability precede COUNT/MAX identifier quoting
when the earlier catalog questions succeed. Relation quoting does not expand the
COUNT/MAX identifier rule. The question and answer contract is pinned by
`tests/test_postgres_relation_identity.py` and `tests/test_catalog_literals.py`.

**The gate never probes by writing.** Whether the session could write is read out of the
engine's own answer, because an INSERT "just to see" is a write to somebody's warehouse, and
a gate that mutates the thing it verifies has already failed invariant 3.

Each engine is asked the question that is true *for it*, and the forms below were checked on
stands: of the pinned versions, and for ownership PostgreSQL 16.15 and the PostgreSQL 9.4.26
kernel (throwaway clusters, 2026-10-31):

* **ClickHouse 24.8.14.39** — a user declared in `users.xml` holds `GRANT INSERT, ALTER,
  DROP … ON *.*` even when its profile sets `readonly=1`, and it is the profile that makes
  the session refuse (`Code: 164 READONLY`). So the setting decides, and grants are read only
  to catch the other case: `readonly=0` with no write privilege granted is read-only too.
  `max(Date)` over an empty table answers `1970-01-01` rather than NULL, so the row count
  travels with the reading — otherwise an empty mart reads as fifty years stale.
  A role granted to the user but not enabled is absent from `system.enabled_roles`, so
  its grants are asked about through `system.role_grants` after the own grants come back
  clean: `SET ROLE` to such a role (or the HTTP `role` parameter) writes, and a switch
  does not move `readonly` on 24.8.14.39 — neither `SET ROLE` nor the `role` parameter
  applies a role's settings. A role name is an arbitrary string, so in a ClickHouse
  question it is written with every backslash and every single quote doubled: a literal
  that leaves a backslash alone names another role or none.
* **PostgreSQL 14.24** (the `numeric`/privilege behaviour Greenplum and Greengage inherit) —
  `transaction_read_only` is `off` for a SELECT-only role, so the session GUC says nothing;
  write privileges and ownership per in-scope mart are asked, and a superuser is writable
  whatever the grants say, because privileges do not apply to it. `max()` over no rows is
  NULL here, which the fact model already allows for.
  `has_table_privilege` alone misses a column-level write grant, which
  `has_any_column_privilege` reports for effective privileges (inherited groups and PUBLIC
  included). The privilege functions answer for `current_user` only, so the roles the
  session user can `SET ROLE` to (including itself behind a role default) are asked the
  same write and ownership questions, and a reachable superuser is writable.
  Ownership is read through `pg_has_role(..., 'USAGE')` for the mart and its schema,
  including inherited privileges, independently of table and column DML grants: on both
  ownership stands an owner whose own DML grants were revoked, an inheriting member of the
  owner role and `NOINHERIT` members after `SET ROLE` altered and dropped the mart and
  granted `INSERT` to the role they acted as, and the schema's owner dropped a mart and a
  view it does not own.

Column types come from each engine's own catalog in the spelling the model was written in —
`system.columns.type` on ClickHouse, `format_type(atttypid, atttypmod)` on the Postgres
family, which is the same function the Greenplum introspector wrote those types with, so the
comparison is between two spellings of one thing rather than between two conventions.

**Layout is reported only where it was verified.** ClickHouse answers engine, sorting key and
partition key from `system.tables`, and the stand confirmed the shapes (`MergeTree`,
`date, store_id`, `toYYYYMM(date)`). Greenplum keeps its distribution policy and partition
levels in catalogs no PostgreSQL stand has (`gp_distribution_policy`, `pg_partition`), and the
two releases do not keep them alike: on Greengage 6.32.0 a read-only role reads the views
`pg_partitions` and `pg_partition_rule`, and Greengage 7.5.1 has neither (both live, ADR 0013,
E5). The gate asks neither release for them, so the Postgres path leaves those facts unreported,
and `check_physical` compares nothing rather than guessing at a mismatch. What it does ask on
every kernel is `pg_inherits`: a partition or an `INHERITS` child of a mart, at any depth, is a
table whose write grants are weighed as the mart's (both releases answer it to the gate role,
live).

The security half asks what this role may reach, and here the two engines disagree about
almost every mechanism. All of it was established on the same stands, none of it by reading
documentation; the owner's exemption, the switched-off policy and the view were added on the
PostgreSQL 16.15 ownership stand:

* **columns.** ClickHouse enforces `GRANT SELECT(col)` and *hides* what it does not grant:
  `system.columns` returned five of six columns to a role granted five, so an out-of-reach
  column and a missing column are the same silence. Reach therefore comes from `system.grants`
  — including partial revokes, which is how `REVOKE SELECT(gross_margin)` after a table-wide
  grant is recorded (`is_partial_revoke = 1`) — and never from what the catalog shows.
  PostgreSQL is the opposite: `pg_attribute` lists every column whatever the grants say, and
  `has_column_privilege` answers per column.
* **readability.** `has_table_privilege(…, 'SELECT')` is **false** for a role holding only
  column grants, while that role reads the mart perfectly well; `has_any_column_privilege` is
  the honest question, and grading the narrower one would have blocked a release over a mart
  the gate had just read.
* **row policies.** ClickHouse applies a policy only to the users and roles it names — a
  session no policy names reads the whole mart, and a restrictive-only policy still filters
  (600 → 30 rows on the stand). PostgreSQL is the reverse: with `relrowsecurity` on, a row
  must pass at least one *permissive* policy, so a mart whose policies are all restrictive —
  or name other roles — answers an empty set with no error at all. That silent empty answer
  is why the switch is read as a fact instead of inferred from a row count. With the switch
  off the policies apply to nobody: a reader, the owner and a `BYPASSRLS` role each read both
  rows of a mart whose only policy admits one of the two.
* **who a policy names.** Both engines attach policies to roles as well as users
  (`apply_to_list` on ClickHouse, `polroles` including `public` on PostgreSQL), so the
  session's enabled roles decide membership, not its user name. A policy attached to a role
  the session holds was verified to filter it.
* **who escapes.** A PostgreSQL superuser or `BYPASSRLS` role is not filtered at all, and the
  role fact carries that. The per-mart `owner_bypasses_row_security` fact reads current
  ownership (including inherited privileges) together with `NOT relforcerowsecurity`: the
  owner and an inheriting member read both rows of a mart whose policy admits one, and one
  of a mart with the same policy and `FORCE ROW LEVEL SECURITY`.
  It prevents filtered or empty-policy findings for that owner even when access blocks.
  Ownership is independent of INSERT: a revoked DML grant does not establish read-only
  access. Schema ownership and ownership available only after SET ROLE do not set this
  per-mart bypass for the current role: the schema's owner and `NOINHERIT` members of the
  owner role without `SET ROLE` read one row. A view takes neither a policy nor the switch
  (`42809`), so for a view mart the fact concerns no policy of its own; the policies of its
  base tables are not asked about.

**Scanned rows are asked as a plan, never inferred from a run.** `EXPLAIN ESTIMATE` on
ClickHouse and `EXPLAIN` without `ANALYZE` on the Postgres family answer without executing
anything. Each engine has a way of answering that *looks* like zero and is not, and both were
reproduced on the stands: ClickHouse returns an empty estimate whenever the plan reads no
MergeTree part — a `count()` served from metadata, or a mart on `Memory` whose rows the query
did read — and PostgreSQL reports rows on a filtered scan *after* the filter (600 became 30
for `WHERE store_id = 1`) and no scan node at all for a mart row security has emptied. None
of those becomes a number; each becomes a sentence saying why there is none. Byte/time
ceilings use the optional `run_cost` port only after role, readability, row-security and
dialect checks; its exact SELECT mechanics and safety cap live in `runtime_probe.py`.

**A fork's plan is read by its release.** `pg_catalog.version()` is asked once per run, when
there is a plan or a materialized view, and read whole: a fork is a server whose product field —
the parenthesis right after the kernel's version — names Greenplum or Greengage, and a banner
that does not parse, or whose major is not that of `server_version_num`, counts as unanswered.
Vanilla PostgreSQL is read as before. Greengage 7.5.1 (the 12 kernel) plans the rows a scan
reads per segment — 46 of the mart's 91, live — and the gate does not scale them back, so a fork
on the 12 kernel or newer gets no reading. Greengage 6.32.0 (the 9.4 kernel) plans the whole
table and is read, through `EXPLAIN (VERBOSE, FORMAT JSON)`, whose scan nodes carry the schema,
except where its number is not a statistic or not a sum of table reads: an external table plans
at 1000000 rows whatever it holds (`External Scan`; 7.5.1 calls it a `Foreign Scan`), a table
`pg_stat_last_operation` holds no `ANALYZE` for — the scanned relation or a leaf below it — is
estimated by default (1 row under ORCA), and a scan that names no relation, runs once per outer
row or rechecks a bitmap does not count what is read. The first two are live on 6.32.0; such a
plan, an unanswered `version()` and a refused `pg_stat_last_operation` each become a sentence,
not a number.

**Writes reach a mart through its descendants, and a fork's materialized view takes them.**
A partition or an `INHERITS` child of a mart, at any depth, holds the mart's rows: an INSERT
into it is a row of the mart (PostgreSQL 16, Greengage 6.32.0 and 7.5.1, live), so its write
grants, column write grants and ownership — the role's own and those `SET ROLE` reaches — are
weighed as the mart's, and the evidence names the descendant. A materialized view refuses
INSERT, UPDATE and DELETE (`42809`) on PostgreSQL 16 and Greengage 7.5.1, and takes them on
Greengage 6.32.0 (live): its write grants are not counted only on vanilla PostgreSQL or a fork
on the 12 kernel or newer, and are counted as a table's — but `TRUNCATE`, which 6.32.0 refused
(`42809`, live) — on an older fork, and every one of them when `version()` goes unanswered.
Every catalog question these rules added names its catalogs and functions through
`pg_catalog.`, so a schema the role puts first in `search_path` cannot stand in for them.

**A refusal is an answer.** Asking about access is exactly where a read-only role runs out of
privilege, and an exception there would turn a fact about the environment into a crashed run.
`_ask` returns `None` when the engine refuses a question or the object is not there, and
raises everything else — a dead connection is not an access fact and must not be graded as
one.

**A reference query the mart no longer fits is a plan without an estimate.** ClickHouse
answers it with `47 UNKNOWN_IDENTIFIER` when a column it reads was dropped or renamed, and with
`43 ILLEGAL_TYPE_OF_ARGUMENT` when that column is now of a type the query's functions do not
take (24.8.14.39, live); PostgreSQL with `42703 undefined_column` and `42883
undefined_function` (16.15, live). That is how a mart that drifted from its model answers, and
the run ended on it: no bundle, and the drift `dwh.physical` was there to report never
reported. The plan question (`EXPLAIN ESTIMATE`, `EXPLAIN`) now keeps the code as the reason
there is no number, and the exact SELECT of that query is not sent; a `max()` of an
event-time column that is gone leaves the rows counted and undated. Only where the catalog
accounts for the code: a column the query names that `dwh.physical` grades as gone, for
`47`/`42703`, or as held as another type, for `43`/`42883` (`column_drift`, the one reading
both use). Any other such code is raised as before: over a mart that holds the query's columns
as declared, or drifted only elsewhere, it points at the query — the gate's own, or a model
that declares a type its aggregate does not take; over a column ClickHouse left out of the
catalog without saying what the role may read, the column may be hidden rather than gone. So
is every other error, and any of these codes from an exact SELECT whose plan was answered.

**A kernel without row-level security is graded by the catalogs it has.** Greenplum 6 and
Greengage 6 run on the PostgreSQL 9.4 kernel, and `pg_roles.rolbypassrls`, `pg_policy` and
`pg_class.relrowsecurity` came with 9.5. The identity question fails there with an undefined
column (SQLSTATE 42703; PostgreSQL 9.4.26, live), which is not a refusal, so the run crashed
on its first question for every role. The version is asked only after that failure — asking
it first would change what every kernel is asked — and a kernel below 9.5 is then asked its
identity without `BYPASSRLS` and no row-policy catalog for any mart. On every other kernel
the undefined column is still raised: there it is not an access fact.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime
from typing import Any, NamedTuple

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from auto_bi.engine import CLICKHOUSE, GREENPLUM, sqlglot_dialect
from auto_bi.introspect.base import RunQuery
from auto_bi.verification.environment import (
    POSTGRES_ROW_SECURITY_VERSION,
    EnvironmentFacts,
    EnvironmentQuestions,
    ExecutionFacts,
    LayoutFacts,
    PlanFacts,
    PlanQuestion,
    RoleFacts,
    RowPolicyFacts,
    TableFacts,
    TableQuestion,
    column_drift,
    denies_all_rows,
    reading_for,
)
from auto_bi.verification.query_limits import (
    CLICKHOUSE_QUERY_UNFIT,
    POSTGRES_QUERY_UNFIT,
    clickhouse_error_code,
    clickhouse_named_code,
    postgres_named_state,
    postgres_sqlstate,
)

#: Privileges that make a session capable of changing a mart. `TRUNCATE` is Postgres-only;
#: the ClickHouse path reads its own access types.
_PG_WRITE_PRIVILEGES = ("INSERT", "UPDATE", "DELETE", "TRUNCATE")

#: Column privileges exist only for SELECT, INSERT, UPDATE and REFERENCES; of those,
#: INSERT and UPDATE write (PostgreSQL 16.15, live).
_PG_COLUMN_WRITE_PRIVILEGES = ("INSERT", "UPDATE")

#: Which roles the session user can switch into with `SET ROLE` and so could write as,
#: although the current role's own write answers say nothing about them. `SET ROLE` is
#: judged by the session user, not by the current role (PostgreSQL 16.15, live): a
#: session parked on a select-only role default could `SET ROLE writer` although
#: `pg_has_role(current_user, 'writer', 'SET')` was false, and `SET ROLE NONE` returned
#: it to a session user that wrote on its own. The `SET` option of a membership exists
#: from 16; before it — and on Greenplum/Greengage — plain membership is the word, and
#: the server picks it inside the question, so one question serves every version. A
#: membership granted `WITH SET FALSE` answers neither. Roles `current_user` already
#: holds `'USAGE'` on are excluded, because their grants are already in the current
#: role's own answers — except superusers: membership passes privileges on, but not
#: `SUPERUSER`, so an inheriting member answers every own write question false while
#: `SET ROLE` into the group writes (PostgreSQL 16.15, live).
_PG_REACHABLE_ROLES = (
    "SELECT r.rolname AS name, r.rolsuper AS superuser FROM pg_roles r "
    "WHERE (r.rolsuper OR NOT pg_has_role(current_user, r.oid, 'USAGE')) AND "
    "(r.rolname = session_user OR pg_has_role(session_user, r.oid, "
    "CASE WHEN current_setting('server_version_num')::int >= 160000 "
    "THEN 'SET' ELSE 'MEMBER' END)) ORDER BY r.rolname"
)

#: ClickHouse access types that can change data or schema, as `system.grants` spells them.
_CH_WRITE_GRANTS = frozenset(
    {"ALL", "INSERT", "ALTER", "CREATE", "DROP", "TRUNCATE", "OPTIMIZE", "UNDROP TABLE"}
)

#: Which roles the session could still enable. A row with `user_name` is a role granted
#: directly to the user — what `SET ROLE` accepts — and a row with `role_name` is granted
#: to that role, enabled together with it however deep (ClickHouse 24.8.14.39, live).
#: The WHERE keeps the session's own rows beside every role-to-role row, including those
#: of roles this session cannot reach: which half a row is, is decided here, not by the
#: engine — whose access catalog does not join.
_CH_ROLE_GRANTS = (
    "SELECT user_name, role_name, granted_role_name FROM system.role_grants "
    "WHERE user_name = currentUser() OR role_name IS NOT NULL"
)

#: SQLSTATEs of a Postgres refusal: no privilege, no such table, no such schema. Everything
#: else — a dropped connection above all — is not an access fact and is re-raised.
_PG_REFUSALS = frozenset({"42501", "42P01", "3F000"})

#: ClickHouse codes of a refusal: no privilege (`497 ACCESS_DENIED`, `291
#: DATABASE_ACCESS_DENIED`), no such table (`60 UNKNOWN_TABLE`), no such database (`81
#: UNKNOWN_DATABASE`). An error that carries a code is read by it, as a Postgres one is by
#: its state: the message around the code quotes names, and a `47 UNKNOWN_IDENTIFIER` for a
#: column called `access_denied_at` is not a refusal.
_CH_REFUSALS = frozenset({60, 81, 291, 497})

#: How the two engines word a refusal, for an error that carries neither a SQLSTATE nor a
#: ClickHouse code: the code names of the set above and ClickHouse's `Not enough privileges`,
#: and the Postgres wording for drivers that lose `sqlstate`.
_REFUSED_TEXT = re.compile(
    r"ACCESS_DENIED|Not enough privileges|UNKNOWN_TABLE|UNKNOWN_DATABASE"
    r"|permission denied|must be owner|relation .* does not exist",
    re.IGNORECASE,
)


class UnsafeIdentifierError(ValueError):
    """An identifier the collector's existing SQL quoting rule cannot represent."""


class _ChSession(NamedTuple):
    """Who ClickHouse thinks is asking, and what that identity may read.

    Grants are collected once per run rather than per mart: they answer both halves of the
    role question (writable, and which columns are in reach), and asking twice would let the
    two halves disagree. `None` means the role may not read `system.grants` at all;
    an untyped row means its answer was not delivered whole.
    """

    user: str
    #: The user and its enabled roles — a policy or a grant naming any of them names it.
    principals: frozenset[str]
    roles_known: bool
    #: The enabled role names alone (`principals` also holds the user name), kept for the
    #: reach question: a role already enabled was named by the grants question.
    enabled_roles: frozenset[str]
    #: The `readonly` setting of the session, as the engine reports it (`None` if unset).
    readonly: str | None
    #: An untyped row is a gap: access_type is non-nullable Enum16 on ClickHouse
    #: 24.8.14.39 (live), so the engine cannot return one, even for a partial revoke.
    grants: list[dict[str, Any]] | None


def collect(
    run_query: RunQuery,
    questions: EnvironmentQuestions,
    *,
    engine: str,
    target: str,
    run_cost: Callable[[PlanQuestion], ExecutionFacts] | None = None,
) -> EnvironmentFacts:
    """Ask one engine everything step 7 needs to know about one environment."""
    dialect = sqlglot_dialect(engine)
    postgres = dialect == sqlglot_dialect(GREENPLUM)
    server_version_num: int | None = None
    server = _PgServerQuestion(run_query)
    if postgres:
        identity, server_version_num = _pg_identity(run_query)
        row_security = server_version_num is None
        role = _postgres_role(
            run_query, questions, identity, row_security=row_security, server=server
        )
        tables = [
            _postgres_table(run_query, item, row_security=row_security) for item in questions.tables
        ]
    else:
        session = _clickhouse_session(run_query)
        role = _clickhouse_role(run_query, session)
        tables = [_clickhouse_table(run_query, item, session) for item in questions.tables]
    unfit: dict[tuple[str, str], str] = {}  # (metric, sql) -> the code its plan was answered
    plans = [
        _estimate(
            run_query,
            item,
            dialect,
            postgres=postgres,
            drift=_plan_drift(item, questions, tables, engine=engine),
            unfit=unfit,
            server=server,
        )
        for item in questions.plans
        if item.sql
    ]
    executions = (
        [
            (
                _not_run(item, unfit[(item.metric_ref, item.sql)], postgres=postgres)
                if (item.metric_ref, item.sql) in unfit
                else run_cost(item)
            )
            for item in questions.plans
            if _may_execute(item, questions, dialect, role, tables)
        ]
        if run_cost is not None
        else []
    )
    return EnvironmentFacts(
        engine=engine,
        target=target,
        server_version_num=server_version_num,
        role=role,
        tables=tables,
        plans=plans,
        executions=executions,
    )


def _may_execute(
    question: PlanQuestion,
    questions: EnvironmentQuestions,
    dialect: str,
    role: RoleFacts,
    tables: list[TableFacts],
) -> bool:
    """Whether an exact runtime probe is both useful and safe for this question."""
    runtime_bound = (
        question.budgets.max_scanned_bytes is not None or question.budgets.timeout_ms is not None
    )
    table = reading_for(question, questions, tables)
    return bool(
        runtime_bound
        and question.sql
        and (not question.dialect or question.dialect == dialect)
        and role.read_only
        and table is not None
        and table.exists
        and table.readable
        and not denies_all_rows(table, role)
    )


def _plan_drift(
    question: PlanQuestion,
    questions: EnvironmentQuestions,
    tables: list[TableFacts],
    *,
    engine: str,
) -> dict[str, str | None]:
    """The drift `dwh.physical` grades on the table question that lists the plan's metric."""
    table = reading_for(question, questions, tables)
    if table is None:
        return {}
    [owner] = [  # `reading_for` answers a plan only through exactly one owner
        item
        for item in questions.tables
        if item.table == question.table and question.metric_ref in item.metric_refs
    ]
    return column_drift(owner, table, engine=engine)


class _Unfit(NamedTuple):
    """How an engine said a query no longer fits the mart it reads."""

    #: as a sealed fact holds it: `Code 47 UNKNOWN_IDENTIFIER`, `SQLSTATE 42703 undefined_column`
    code: str
    #: a column gone accounts for it; otherwise a column the engine now holds as another type
    gone: bool


def _unfit(error: Exception, *, postgres: bool) -> _Unfit | None:
    """The engine's answer that a query no longer fits the mart, or `None` for any other error.

    `47 UNKNOWN_IDENTIFIER` and `42703 undefined_column` name a column that is not there; `43
    ILLEGAL_TYPE_OF_ARGUMENT` and `42883 undefined_function` a function or an operator that
    does not take the type a column now has.
    """
    if postgres:
        named = postgres_named_state(error, POSTGRES_QUERY_UNFIT)
        gone = postgres_sqlstate(error) == "42703"
    else:
        named = clickhouse_named_code(error, CLICKHOUSE_QUERY_UNFIT)
        gone = clickhouse_error_code(error) == 47
    return None if named is None else _Unfit(named, gone=gone)


def _explained(unfit: _Unfit, drift: dict[str, str | None], named: set[str]) -> list[str]:
    """The drifted columns among `named` that account for the engine's answer, if any.

    A code of a column that is not there is accounted for by a column that is gone, one of a
    type a function does not take by a column the engine now holds as another type; a drift the
    query does not read, or of the other kind, explains nothing, and the code is the query's own.
    """
    return sorted(
        column
        for column, actual in drift.items()
        if column in named and (actual is None) == unfit.gone
    )


def _unfit_plan(
    error: Exception, sql: str, dialect: str, drift: dict[str, str | None], *, postgres: bool
) -> dict[str, Any]:
    """The reading of a plan the mart no longer fits; the error itself where nothing explains it.

    The drift is taken to account for the code by its kind alone: where in the query the engine
    failed is not read, so a fault of the query's own that meets a drift of that kind is read as
    the drift — hence «taken to mean» in the evidence (unanswered-engine.md, Known boundaries).
    """
    unfit = _unfit(error, postgres=postgres)
    drifted = _explained(unfit, drift, _named_columns(sql, dialect)) if unfit else []
    if unfit is None or not drifted:
        raise error
    return {
        "evidence": (
            f"{_plan_question(postgres)} answered the reference query with {unfit.code}, taken "
            "to mean the query no longer fits the mart as the engine has it "
            f"({', '.join(drifted)} drifted from the model)"
        ),
        "unfit": unfit.code,
    }


def _plan_question(postgres: bool) -> str:
    return "EXPLAIN" if postgres else "EXPLAIN ESTIMATE"


def _undated(
    error: Exception | None, question: TableQuestion, facts: TableFacts, *, postgres: bool
) -> TableFacts:
    """The rows counted without a date, where the event-time column's drift accounts for the
    `max()` the engine would not run; that error itself otherwise."""
    if error is None:
        return facts
    unfit = _unfit(error, postgres=postgres)
    drift = column_drift(question, facts, engine=GREENPLUM if postgres else CLICKHOUSE)
    if unfit is None or not _explained(unfit, drift, {question.event_time_column}):
        raise error
    return facts


def _named_columns(sql: str, dialect: str) -> set[str]:
    """Every column name the query mentions; nothing when sqlglot cannot read it."""
    try:
        tree = sqlglot.parse_one(sql, read=dialect)
    except SqlglotError:
        return set()
    return {column.name for column in tree.find_all(exp.Column)}


def _not_run(question: PlanQuestion, unfit: str, *, postgres: bool) -> ExecutionFacts:
    """The exact SELECT of a query whose plan the mart no longer fits is not sent at all."""
    return ExecutionFacts(
        metric_ref=question.metric_ref,
        evidence=(
            f"the exact SELECT was not run: {_plan_question(postgres)} of the same query "
            f"answered {unfit}, and a query the mart no longer fits measures nothing; no "
            "declared runtime bound was measured"
        ),
    )


# --- plan estimates -----------------------------------------------------------


def _estimate(
    run_query: RunQuery,
    question: PlanQuestion,
    dialect: str,
    *,
    postgres: bool,
    drift: dict[str, str | None],
    unfit: dict[tuple[str, str], str],
    server: _PgServerQuestion,
) -> PlanFacts:
    """What this engine says the metric's reference query will read.

    Nothing is executed: `EXPLAIN ESTIMATE` and `EXPLAIN` without `ANALYZE` are both plans,
    which is the only form of "how expensive is this" a read-only gate is allowed to ask.
    """
    if question.dialect and question.dialect != dialect:
        return PlanFacts(
            metric_ref=question.metric_ref,
            evidence=(
                f"the reference query was compiled for {question.dialect} and this probe is "
                f"connected to {dialect}, so its plan was not asked for"
            ),
        )
    reading = (
        _postgres_estimate(run_query, question.sql, dialect, drift, server())
        if postgres
        else _clickhouse_estimate(run_query, question.sql, dialect, drift)
    )
    code = reading.pop("unfit", None)
    if code is not None:
        unfit[(question.metric_ref, question.sql)] = code
    return PlanFacts(metric_ref=question.metric_ref, **reading)


def _clickhouse_estimate(
    run_query: RunQuery, sql: str, dialect: str, drift: dict[str, str | None]
) -> dict[str, Any]:
    """`EXPLAIN ESTIMATE` — parts, rows and marks, per table the plan reads.

    An empty answer is the trap: the stand returned one for a `count()` served out of
    metadata *and* for a mart on `Memory` whose rows the query really did read. Both mean
    "no MergeTree part in this plan", which is not a measurement of zero, so neither becomes
    a number here.

    `advisor/explain.estimate_scan` asks the same engine the same thing and is deliberately
    not called: it swallows every exception, because an advisor with no measurement still
    advises. A gate may not, and the difference is load-bearing — a refused question is a
    fact about the environment, while a dropped connection is a broken run, and one function
    cannot both report the first and raise the second.
    """
    try:
        rows = _ask(run_query, f"EXPLAIN ESTIMATE {sql}")
    except Exception as error:  # re-raised unless the mart's own drift explains it
        return _unfit_plan(error, sql, dialect, drift, postgres=False)
    if rows is None:
        return {"evidence": "the engine refused EXPLAIN ESTIMATE on the reference query"}
    if not rows:
        return {
            "evidence": (
                "EXPLAIN ESTIMATE named no part to read: a plan answered from metadata, or a "
                "mart on an engine that has no parts to report — not a reading of zero rows"
            )
        }
    scanned = sum(int(row.get("rows") or 0) for row in rows)
    parts = sum(int(row.get("parts") or 0) for row in rows)
    marks = sum(int(row.get("marks") or 0) for row in rows)
    return {
        "scanned_rows": scanned,
        "evidence": f"EXPLAIN ESTIMATE: {scanned} row(s) in {parts} part(s), {marks} mark(s)",
    }


def _postgres_estimate(
    run_query: RunQuery,
    sql: str,
    dialect: str,
    drift: dict[str, str | None],
    server: _PgServer | None,
) -> dict[str, Any]:
    """`EXPLAIN (FORMAT JSON)` — the scan nodes, never the root.

    The root of the stand's plan said `Plan Rows: 60` over a `Seq Scan` that said 600: the
    top of a plan is what comes *out*, and a budget is about what goes in. Two shapes are
    refused rather than reported: a scan carrying a `Filter` (its rows are counted after the
    filter — 600 became 30 on the stand), and a plan with no relation scan at all, which is
    what row security emptying a mart looks like (`One-Time Filter: "false"`).

    A Greenplum/Greengage fork plans as an MPP database, and its scan estimates are read only
    where they were seen to count the table. On a kernel from 12 a scan node counts one
    segment's rows, and none is read; a server that did not say what it is gets its plan asked
    and no reading either — both said before a `Filter` or an empty plan is. On an older kernel
    the plan is asked with `VERBOSE`, which names each scanned relation's schema, and read only
    when its shape is a sum of table reads (`_pg_fork_plan_shape`) and every relation it reads
    was analysed (`_pg_fork_scans_unanalysed`). A vanilla kernel is asked and read as it always
    was.
    """
    older_fork = (
        server is not None and server.fork is not None and server.version_num < _PG_KERNEL_12
    )
    question = "EXPLAIN (VERBOSE, FORMAT JSON)" if older_fork else "EXPLAIN (FORMAT JSON)"
    try:
        rows = _ask(run_query, f"{question} {sql}")
    except Exception as error:  # re-raised unless the mart's own drift explains it
        return _unfit_plan(error, sql, dialect, drift, postgres=True)
    if rows is None:
        return {"evidence": "the engine refused EXPLAIN on the reference query"}
    plan = _plan_tree(rows)
    if plan is None:
        return {"evidence": "EXPLAIN returned no plan to read"}
    unread = _pg_server_plan_unread(server)
    if unread is None and older_fork and server is not None and server.fork is not None:
        unread = _pg_fork_plan_shape(plan, server.fork)
    if unread is not None:
        return {"evidence": unread}
    scans = list(_scan_nodes(plan))
    filtered = [node for node in scans if "Filter" in node]
    if filtered:
        return {
            "evidence": (
                "the plan filters inside its scan of "
                f"{', '.join(str(node.get('Relation Name')) for node in filtered)}, so its "
                "row estimate counts what survives the filter, not what is read"
            )
        }
    if not scans:
        return {
            "evidence": (
                "the plan scans no relation at all — which is also what a mart emptied by "
                "row security plans as — so there is no reading of what it would read"
            )
        }
    if older_fork and server is not None and server.fork is not None:
        unread = _pg_fork_scans_unanalysed(run_query, scans, server.fork)
        if unread is not None:
            return {"evidence": unread}
    scanned = sum(int(node.get("Plan Rows") or 0) for node in scans)
    named = ", ".join(str(node.get("Relation Name")) for node in scans)
    return {
        "scanned_rows": scanned,
        "evidence": f"{question}: {scanned} row(s) estimated scanning {named}",
    }


#: Scans of rows the fork keeps no statistics for: a readable external table on Greengage
#: 6.32.0 (`External Scan`, live) and a foreign table (`Foreign Scan`; Greengage 7.5.1 plans its
#: external tables as these too, live).
_PG_EXTERNAL_SCANS = frozenset({"External Scan", "Foreign Scan"})

#: Scans that read no relation of their own — a subquery's, a CTE's or a literal list's rows,
#: or an index whose table the `Bitmap Heap Scan` above it names — and so name none.
_PG_UNNAMED_SCANS = frozenset(
    {"Subquery Scan", "CTE Scan", "Values Scan", "WorkTable Scan", "Bitmap Index Scan"}
)

#: A bitmap heap scan's `Plan Rows` is what survives its recheck, not the candidates it reads
#: (1 row out of 50 000 candidates is a plan PostgreSQL gives).
_PG_BITMAP_HEAP_SCANS = frozenset({"Bitmap Heap Scan", "Dynamic Bitmap Heap Scan"})


def _pg_server_plan_unread(server: _PgServer | None) -> str | None:
    """Why no plan of this server is read at all; `None` on vanilla and a fork before 12.

    * **Greengage 7.5.1** (12 kernel): a scan node counts the rows of one segment — `46` for a
      table of 91 rows on two segments, under ORCA and the planner alike, the whole count only
      at the `Gather Motion` above (live). The gate does not scale the count back.
    * A server whose `version()` went unanswered may be either.
    """
    if server is None:
        return (
            "version() went unanswered, so whether this server's plan counts the rows a scan "
            "reads or one segment's share of them is not known, and its estimate is not read"
        )
    if server.fork is not None and server.version_num >= _PG_KERNEL_12:
        return (
            f"{server.fork} plans the rows a scan reads per segment, not per table "
            "(Greengage 7.5.1, live), and the gate does not scale them back, so its estimate "
            "is not read"
        )
    return None


def _plan_nodes(
    node: dict[str, Any], repeated: str | None = None
) -> Iterator[tuple[dict[str, Any], str | None]]:
    """Every node of the plan, with where it runs more than once (`None` where it runs once).

    The inner side of a `Nested Loop` is run again for each outer row, and so is a `SubPlan`;
    the recursive side of a `Recursive Union` is run again for each round of the recursion.
    Greengage 6.32.0 plans a recursive CTE with the planner under ORCA too, the non-recursive
    side its `Outer` child and the recursive side its `Inner` (live). The second child of a
    `Nested Loop` or a `Recursive Union` is its inner side when the plan does not say.
    """
    yield node, repeated
    kind = str(node.get("Node Type") or "")
    for index, child in enumerate(node.get("Plans") or ()):
        if not isinstance(child, dict):
            continue
        relationship = child.get("Parent Relationship")
        inner = relationship == "Inner" or (not relationship and index > 0)
        where = repeated
        if where is None and relationship == "SubPlan":
            where = "in a SubPlan, once for each outer row"
        elif where is None and kind == "Nested Loop" and inner:
            where = "in the inner side of a Nested Loop, once for each outer row"
        elif where is None and kind == "Recursive Union" and inner:
            where = (
                "in the recursive side of a Recursive Union, once for each round of the "
                "recursion"
            )
        yield from _plan_nodes(child, where)


def _pg_fork_plan_shape(plan: dict[str, Any], fork: str) -> str | None:
    """Why the shape of an older fork's plan is not a sum of table reads; `None` where it is.

    The whole tree is walked before any scan is picked out, so a scan the reading would skip
    still refuses it:

    * an `External Scan` or a `Foreign Scan`, named or not: Greengage 6.32.0 plans an external
      table at 1000000 rows whatever it holds (live), a default rather than a statistic;
    * a scan that names no relation, other than those that read none of their own: what it
      reads is not known to the gate;
    * a relation's scan on the inner side of a `Nested Loop` or inside a `SubPlan`: it is run
      once per outer row, so its rows are read many times (600 outer rows over 2 inner ones
      read 1800, while the scans' estimates sum to 602); and one on the recursive side of a
      `Recursive Union`, run once per round of the recursion. A scan that names no relation
      (the `WorkTable Scan` every recursive side holds, a `CTE Scan`) reads no table's rows;
    * a `Bitmap Heap Scan`: its estimate is what survives the recheck.
    """
    nodes = list(_plan_nodes(plan))
    kinds = [(node, str(node.get("Node Type") or ""), where) for node, where in nodes]
    external = [node for node, kind, _ in kinds if kind in _PG_EXTERNAL_SCANS]
    if external:
        named = ", ".join(
            str(node.get("Relation Name") or "a relation it does not name") for node in external
        )
        return (
            f"the plan reads {named} through an external or foreign scan, whose row estimate "
            f"{fork} does not take from statistics of its own, so it is not read"
        )
    unnamed = [
        kind
        for node, kind, _ in kinds
        if kind.endswith("Scan") and not node.get("Relation Name") and kind not in _PG_UNNAMED_SCANS
    ]
    if unnamed:
        return (
            f"the plan has a {', '.join(dict.fromkeys(unnamed))} that names no relation, so what "
            f"it reads is not known to the gate, and {fork}'s estimate is not read"
        )
    repeated = [
        (_pg_scan_label(node, kind), where)
        for node, kind, where in kinds
        if where is not None and kind.endswith("Scan") and node.get("Relation Name")
    ]
    if repeated:
        label, where = repeated[0]
        return (
            f"the plan runs its {label} {where}, so its row estimate is not what the query "
            f"reads, and {fork}'s estimate is not read"
        )
    bitmap = [
        _pg_scan_label(node, kind) for node, kind, _ in kinds if kind in _PG_BITMAP_HEAP_SCANS
    ]
    if bitmap:
        return (
            f"the plan reads through a {bitmap[0]}, whose row estimate counts the rows left "
            f"after its recheck, not the rows it reads, so {fork}'s estimate is not read"
        )
    return None


def _pg_scan_label(node: dict[str, Any], kind: str) -> str:
    """`Index Scan of sales_daily`, or the bare node type of a scan that names no relation."""
    relation = node.get("Relation Name")
    return f"{kind} of {relation}" if relation else kind


def _pg_fork_scans_unanalysed(
    run_query: RunQuery, scans: list[dict[str, Any]], fork: str
) -> str | None:
    """Why an older fork's scan estimates are not a reading; `None` where they are.

    **Greengage 6.32.0** (9.4 kernel): a scan node counts the table (`91`, live), but a table
    never analysed is estimated by default — 1 row under ORCA, 23000 under the planner (live).
    `pg_stat_last_operation` holds an `ANALYZE` row for every relation analysed, the automatic
    statistics `gp_autostats_mode=on_no_stats` gathers included, and the row is readable to a
    select-only role (live). So every scanned relation must have one, and so must every leaf
    below it in `pg_inherits`: ORCA scans a partitioned table as one `Dynamic Seq Scan` that
    names only its root, and a partition added since the root's `ANALYZE` has no statistics
    of its own. `ANALYZE` of the root writes a row for the root and each leaf, an empty one
    included, and none for a middle level of two-level legacy partitions (live), which holds
    no rows of its own; a middle level the plan scans by name is a scanned relation.
    """
    pairs = list(dict.fromkeys((node.get("Schema"), node.get("Relation Name")) for node in scans))
    unnamed = [str(relation) for schema, relation in pairs if not schema or not relation]
    if unnamed:
        return (
            f"the plan did not name the schema of {', '.join(unnamed)}, so whether it was "
            "analysed is not known, and the estimate is not read"
        )
    listed = ", ".join(
        f"({_literal(str(schema))}, {_literal(str(name))})" for schema, name in pairs
    )
    answer = _ask(
        run_query,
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
        "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace ORDER BY n.nspname, c.relname",
    )
    if answer is None:
        return (
            "the engine refused pg_stat_last_operation, so whether the scanned relations were "
            f"analysed is not known, and {fork}'s estimate is not read"
        )
    scanned = {(str(schema), str(name)) for schema, name in pairs}
    analysed: set[tuple[str, str]] = set()
    never: list[str] = []
    for row in answer:
        schema, name = row.get("schema"), row.get("relname")
        key = (str(schema), str(name))
        if _truthy(row.get("analyzed")):
            analysed.add(key)
        elif key not in scanned and not _truthy(row.get("parent")):
            never.append(
                _pg_shown(str(schema), str(name))
                if schema and name
                else "a relation whose name went unreported"
            )
    never = [
        _pg_shown(str(schema), str(name))
        for schema, name in pairs
        if (str(schema), str(name)) not in analysed
    ] + never
    if never:
        return (
            f"pg_stat_last_operation holds no ANALYZE of {_first_few(list(dict.fromkeys(never)))}, "
            f"and {fork} estimates a table it never analysed by default (1 row under ORCA, "
            "live), so its estimate is not read"
        )
    return None


def _plan_tree(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The root plan node out of `EXPLAIN (FORMAT JSON)`'s single-column answer.

    The driver hands the document back already parsed; a driver that returns the raw text
    is read here rather than left to fail on `.get`.
    """
    document = next(iter(rows[0].values()), None) if rows else None
    if isinstance(document, str):
        try:
            document = json.loads(document)
        except ValueError:
            return None
    if isinstance(document, list):
        document = document[0] if document else None
    if not isinstance(document, dict):
        return None
    plan = document.get("Plan")
    return plan if isinstance(plan, dict) else None


def _scan_nodes(node: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Every node in the plan that reads a relation, at any depth."""
    if "Relation Name" in node:
        yield node
    for child in node.get("Plans") or ():
        if isinstance(child, dict):
            yield from _scan_nodes(child)


# --- ClickHouse ---------------------------------------------------------------


def _clickhouse_session(run_query: RunQuery) -> _ChSession:
    """Identity, enabled roles and grants — everything the access questions are answered from."""
    user = _scalar(run_query, "SELECT currentUser() AS value") or "unknown"
    readonly = _scalar(run_query, "SELECT value FROM system.settings WHERE name = 'readonly'")
    answered = _ask(run_query, "SELECT role_name FROM system.enabled_roles")
    roles_known = answered is not None and all(row.get("role_name") for row in answered)
    roles = sorted({str(row.get("role_name")) for row in answered or [] if row.get("role_name")})
    # The roles are named in the grants query rather than sub-selected: a privilege can reach
    # this session through a role as easily as through its user name, and one flat condition
    # is the same question on an engine whose access catalog does not join.
    listed = ", ".join(_ch_literal(role) for role in roles)
    named = f" OR role_name IN ({listed})" if roles else ""
    grants = _ask(
        run_query,
        "SELECT access_type, database, table, column, is_partial_revoke FROM system.grants "
        f"WHERE user_name = currentUser(){named}",
    )
    principals = {user, *roles}
    return _ChSession(
        user=user,
        principals=frozenset(principals),
        roles_known=roles_known,
        enabled_roles=frozenset(roles),
        readonly=readonly,
        grants=grants,
    )


def _clickhouse_role(run_query: RunQuery, session: _ChSession) -> RoleFacts:
    """`readonly` decides first; grants establish read-only only with a complete answer."""
    setting = session.readonly
    if setting in {"1", "2"}:
        return RoleFacts(
            name=session.user,
            read_only=True,
            evidence=f"readonly={setting}, so the session refuses writes whatever it is granted",
        )
    if session.grants is None:
        # `readonly` does not stop this session and the engine will not say what it granted:
        # the safe reading of an unanswered question is not "read-only" (invariant 3).
        return RoleFacts(
            name=session.user,
            read_only=False,
            evidence=(
                f"readonly={setting or 'unset'} and system.grants is out of reach, so nothing "
                "establishes that this session cannot write"
            ),
        )
    granted = {
        str(row.get("access_type", ""))
        for row in session.grants
        if not _truthy(row.get("is_partial_revoke"))
    }
    writable = sorted(access_type for access_type in granted if _ch_write_access(access_type))
    if writable:
        return RoleFacts(
            name=session.user,
            read_only=False,
            evidence=f"readonly={setting or 'unset'}, granted {', '.join(writable)}",
        )
    if not session.roles_known:
        return RoleFacts(
            name=session.user,
            read_only=False,
            evidence=(
                f"readonly={setting or 'unset'} and system.enabled_roles is unreported or "
                "incomplete, so read-only access is not established"
            ),
        )
    if _ch_untyped_own_grants(session.grants):
        return RoleFacts(
            name=session.user,
            read_only=False,
            evidence=(
                f"readonly={setting or 'unset'} and system.grants returned a row with no "
                "access type, so read-only access is not established"
            ),
        )
    # Which roles the session could still enable. `system.enabled_roles` is the session's
    # own choice, so a granted-but-not-enabled role is absent from it while `SET ROLE` to
    # it writes (ClickHouse 24.8.14.39, live); the collector never switches, it only asks.
    gaps: list[str] = []
    pairs: list[tuple[str, str]] = []
    others = _ch_reached_roles(run_query, session, gaps)
    if others:
        _ch_reached_role_grants(run_query, others, gaps, pairs)
    ro = f"readonly={setting or 'unset'}"
    if pairs:
        return RoleFacts(
            name=session.user,
            read_only=False,
            evidence=(
                f"{ro}, SET ROLE reaches "
                + ", ".join(f"{access} granted to {role}" for access, role in sorted(set(pairs)))
            ),
        )
    if gaps:
        return RoleFacts(
            name=session.user,
            read_only=False,
            evidence=(
                f"{ro}, unreported or incomplete: "
                + "; ".join(gaps)
                + ", so read-only access is not established"
            ),
        )
    if others:
        return RoleFacts(
            name=session.user,
            read_only=True,
            evidence=(
                f"{ro}, no write access type granted, also not to the roles SET ROLE "
                f"reaches ({', '.join(others)})"
            ),
        )
    return RoleFacts(
        name=session.user,
        read_only=True,
        evidence=f"{ro}, no write access type granted, and SET ROLE reaches no other role",
    )


def _ch_reached_roles(run_query: RunQuery, session: _ChSession, gaps: list[str]) -> list[str]:
    """The roles `SET ROLE` could still enable, minus the ones already enabled.

    The transitive closure ends on its own: roles granted to each other are read once,
    and a role-to-role row whose holder is not reached adds nothing — the answer also
    carries the rows of roles this session cannot switch to.
    """
    rows = _ask(run_query, _CH_ROLE_GRANTS)
    if rows is None:
        _note_gap(gaps, "system.role_grants")
        return []
    direct: list[str] = []
    to_roles: dict[str, list[str]] = {}
    for row in rows:
        granted = row.get("granted_role_name")
        if granted is None or str(granted) == "":
            _note_gap(gaps, "system.role_grants")
            continue
        user = row.get("user_name")
        holder = row.get("role_name")
        if user is not None and str(user) != "":
            direct.append(str(granted))
        elif holder is not None and str(holder) != "":
            to_roles.setdefault(str(holder), []).append(str(granted))
        else:
            _note_gap(gaps, "system.role_grants")
    reach: set[str] = set()
    pending = list(direct)
    while pending:
        role = pending.pop()
        if role in reach:
            continue
        reach.add(role)
        pending.extend(to_roles.get(role, ()))
    return sorted(reach - session.enabled_roles)


def _ch_reached_role_grants(
    run_query: RunQuery, roles: list[str], gaps: list[str], pairs: list[tuple[str, str]]
) -> None:
    """What the reached roles hold, in one question naming them all.

    A role with no grants has no row, so absence from the answer is an answer; a refused
    question or an unnamed, untyped row is not (invariant 3). A partial revoke is not a
    grant — the same rule the own grants read with — and a row naming a role the probe
    did not ask about says nothing about this session.
    """
    listed = ", ".join(_ch_literal(role) for role in roles)
    rows = _ask(
        run_query,
        "SELECT role_name, access_type, is_partial_revoke FROM system.grants "
        f"WHERE role_name IN ({listed})",
    )
    gap = f"grants of the roles SET ROLE reaches ({', '.join(roles)})"
    if rows is None:
        _note_gap(gaps, gap)
        return
    wanted = set(roles)
    for row in rows:
        role = row.get("role_name")
        access = row.get("access_type")
        if role is None or str(role) == "" or access is None or str(access) == "":
            _note_gap(gaps, gap)
            continue
        name = str(role)
        if name not in wanted or _truthy(row.get("is_partial_revoke")):
            continue
        if _ch_write_access(str(access)):
            pairs.append((str(access), name))


def _ch_write_access(access_type: str) -> bool:
    """The one write-family rule: exact names and canonical `VERB …` leaf access types."""
    return access_type in _CH_WRITE_GRANTS or access_type.startswith(("ALTER ", "CREATE ", "DROP "))


def _note_gap(gaps: list[str], gap: str) -> None:
    """Record an unanswered half once: the evidence names each gap a single time."""
    if gap not in gaps:
        gaps.append(gap)


def _clickhouse_table(
    run_query: RunQuery, question: TableQuestion, session: _ChSession
) -> TableFacts:
    table = question.table
    database, name = _table_parts(table)
    present = _ask(
        run_query,
        "SELECT engine, sorting_key, partition_key FROM system.tables WHERE database = "
        f"{_ch_literal(database)} AND name = {_ch_literal(name)}",
    )
    if not present:
        # A mart this role holds no grant on is hidden from `system.tables` too, so "absent"
        # and "out of reach" are one silence here. Both are block; the grants in the bundle
        # are what tells them apart afterwards.
        return TableFacts(
            table=table, event_time_column=question.event_time_column, exists=False, readable=False
        )
    unfit: Exception | None = None
    try:
        reading = _ask(
            run_query,
            f"SELECT count() AS rows_seen, max({_ident(question.event_time_column)}) AS "
            f"max_event_time FROM {_qualified(database, name)}",
        )
    except Exception as error:  # re-raised below unless the event-time column no longer fits
        if _unfit(error, postgres=False) is None:
            raise
        # The column is gone, or no longer takes `max()`: the rows are still there to count,
        # and nothing dates them. `dwh.physical` is what says what became of the column; a
        # catalog that holds it as declared says the query was ours to get wrong (below).
        unfit = error
        reading = _ask(run_query, f"SELECT count() AS rows_seen FROM {_qualified(database, name)}")
    reads = _ch_column_reads(session, database, name, question.columns)
    policies = _ch_policies(run_query, session, database, name)
    if not reading:  # the table is there but the role cannot read it
        # A `max()` the engine could not run is not weighed here: a role refused even `count()`
        # is `access.table_unreadable`, a block whatever became of the column.
        return TableFacts(
            table=table,
            event_time_column=question.event_time_column,
            exists=True,
            readable=False,
            column_reads=reads,
            row_policies=policies,
        )
    columns = _catalog_columns(
        _ask(
            run_query,
            "SELECT name, type FROM system.columns WHERE database = "
            f"{_ch_literal(database)} AND table = {_ch_literal(name)}",
        )
    )
    layout = LayoutFacts(
        table_engine=str(present[0].get("engine") or ""),
        sorting_key=_key_list(present[0].get("sorting_key")),
        partition_key=str(present[0].get("partition_key") or ""),
        # ClickHouse has no distribution policy to report; None is "not reported", and
        # `check_physical` compares only what an engine answered.
        distribution_key=None,
    )
    facts = _reading(
        table,
        reading[0],
        event_time_column=question.event_time_column,
        # clickhouse-connect hands a `DateTime` read in UTC back naive (`tz_mode="naive_utc"`).
        naive_in_utc=True,
        columns=columns,
        layout=layout,
        column_reads=reads,
        row_policies=policies,
    )
    return _undated(unfit, question, facts, postgres=False)


def _ch_untyped_own_grants(grants: list[dict[str, Any]]) -> bool:
    """An untyped own-grant row means the answer was not delivered whole.

    ClickHouse 24.8.14.39 (live) types access_type as non-nullable Enum16, so the
    engine cannot return one, whatever is_partial_revoke says. Use the same missing,
    NULL or empty rule as the grants of the roles SET ROLE reaches.
    """
    return any(row.get("access_type") is None or str(row["access_type"]) == "" for row in grants)


def _ch_column_reads(
    session: _ChSession, database: str, name: str, columns: dict[str, str]
) -> dict[str, bool] | None:
    """Which of the columns the metrics read this identity holds a `SELECT` on.

    Read from grants rather than from `system.columns`, which shows only what it grants: a
    column withheld and a column absent look the same in the catalog, and they are not the
    same finding. An untyped grant leaves reach unknown even under readonly=1/2:
    it may grant or revoke SELECT, and its answer was not delivered whole.
    """
    if session.grants is None or not session.roles_known or _ch_untyped_own_grants(session.grants):
        return None
    selects = [row for row in session.grants if str(row.get("access_type")) == "SELECT"]
    reads: dict[str, bool] = {}
    for column in columns:
        covering = [row for row in selects if _ch_covers(row, database, name, column)]
        granted = any(not _truthy(row.get("is_partial_revoke")) for row in covering)
        revoked = any(_truthy(row.get("is_partial_revoke")) for row in covering)
        reads[column] = granted and not revoked
    return reads


def _ch_covers(row: dict[str, Any], database: str, name: str, column: str) -> bool:
    """Whether one grant row reaches this column. A NULL is "everything at this level"."""
    for value, wanted in (
        (row.get("database"), database),
        (row.get("table"), name),
        (row.get("column"), column),
    ):
        if value is None:
            return True
        if str(value) != wanted:
            return False
    return True


def _ch_policies(
    run_query: RunQuery, session: _ChSession, database: str, name: str
) -> list[RowPolicyFacts] | None:
    """Row policies on this mart, and which of them name this session."""
    rows = _ask(
        run_query,
        "SELECT short_name, select_filter, is_restrictive, apply_to_all, apply_to_list, "
        f"apply_to_except FROM system.row_policies WHERE database = {_ch_literal(database)} "
        f"AND table = {_ch_literal(name)}",
    )
    if rows is None or (rows and not session.roles_known):
        return None
    policies: list[RowPolicyFacts] = []
    for row in rows:
        listed = session.principals & set(_string_list(row.get("apply_to_list")))
        excepted = session.principals & set(_string_list(row.get("apply_to_except")))
        applies = (
            not excepted if _truthy(row.get("apply_to_all")) else bool(listed) and not excepted
        )
        policies.append(
            RowPolicyFacts(
                name=str(row.get("short_name") or "policy"),
                applies_to_session=applies,
                restrictive=_truthy(row.get("is_restrictive")),
                expression=str(row.get("select_filter") or ""),
            )
        )
    return policies


# --- PostgreSQL family --------------------------------------------------------

_PG_IDENTITY = (
    "SELECT current_user AS name, "
    "(SELECT rolsuper FROM pg_roles WHERE rolname = current_user) AS superuser"
)
_PG_UNDEFINED_BYPASSRLS = re.compile(r'column "?rolbypassrls"? does not exist', re.IGNORECASE)


def _pg_identity(run_query: RunQuery) -> tuple[list[dict[str, Any]] | None, int | None]:
    """The identity answer and, on a kernel that predates row-level security, its version.

    The superuser flag is read from `pg_roles`, which lists every role: a current role
    that cannot log in has no `pg_user` row, so that view answers NULL for it and a
    select-only role would block as unreported (PostgreSQL 16.15, live).

    `rolbypassrls` came with row-level security in PostgreSQL 9.5, so the 9.4 kernel
    answers this question with an undefined column, which `_ask` raises. Only then is the
    version asked. A kernel that reports one below 9.5 is asked its identity without
    `BYPASSRLS`; in every other case the error is raised as it came.
    """
    try:
        return (
            _ask(
                run_query,
                f"{_PG_IDENTITY}, "
                "(SELECT rolbypassrls FROM pg_roles WHERE rolname = current_user) AS bypassrls",
            ),
            None,
        )
    except Exception as error:
        if not _pg_undefined_bypassrls(error):
            raise
        version = _pg_kernel_version(run_query)
        if version is None:
            raise
    return _ask(run_query, _PG_IDENTITY), version


def _pg_undefined_bypassrls(error: Exception) -> bool:
    """An undefined column by its state code, or by its wording from a driver with no code."""
    state = getattr(error, "sqlstate", None) or getattr(error, "pgcode", None)
    if state is not None:
        return str(state) == "42703"
    return bool(_PG_UNDEFINED_BYPASSRLS.search(str(error)))


def _pg_kernel_version(run_query: RunQuery) -> int | None:
    """`server_version_num`, or `None` unless it is that of a kernel before 9.5."""
    rows = _ask(run_query, "SELECT current_setting('server_version_num')::int AS version_num")
    version = rows[0].get("version_num") if rows else None
    if isinstance(version, bool) or not isinstance(version, int):
        return None
    return version if 0 <= version < POSTGRES_ROW_SECURITY_VERSION else None


#: `server_version_num` of PostgreSQL 12, the kernel of Greengage 7.
_PG_KERNEL_12 = 120000

#: `version()` read whole: the kernel's version (a tail such as `beta1` allowed), then the
#: product field — the first parenthesis right after it, if any — then ` on `. Greenplum and
#: Greengage write their name there: `PostgreSQL 9.4.26 (Greengage Database 6.32.0 build
#: commit:544dae00…) on …` and `PostgreSQL 12.22 (Greengage Database 7.5.1 build
#: commit:4c146673…) on …` (live). A vanilla package writes its own (`PostgreSQL 16.4 (Ubuntu
#: 16.4-1.pgdg22.04+1) on …`, `(Homebrew)`), and what follows ` on ` — the platform and the
#: compiler's path — names no product, so a fork is told by the product field alone.
_PG_BANNER = re.compile(
    r"PostgreSQL (?P<version>[0-9]+(?:\.[0-9]+)*)[^\s()]* (?:\((?P<product>[^()]*)\) )?on "
)
#: The second form: vanilla PostgreSQL built for Windows with MSVC (the builds before meson)
#: writes no platform and no product field, the compiler right after the version and its tail —
#: `PostgreSQL 13.2, compiled by Visual C++ build 1914, 64-bit`, `PostgreSQL 15beta1, compiled
#: by …`. The tail is that of the first form less a comma; the build number and the word size
#: are required, and what follows `-bit` is not read. No fork is built that way, so this form
#: reads as vanilla, its major checked against `server_version_num` all the same.
_PG_BANNER_MSVC = re.compile(
    r"PostgreSQL (?P<version>[0-9]+(?:\.[0-9]+)*)[^\s(),]*, "
    r"compiled by Visual C\+\+ build [0-9]+, (?:32|64)-bit"
)
_PG_FORK_PRODUCTS = ("Greenplum Database ", "Greengage Database ")


class _PgServer(NamedTuple):
    """Which server answered: a Greenplum/Greengage fork or a vanilla kernel, and the kernel."""

    #: `Greengage Database 6.32.0` as `version()` names it; `None` on a vanilla kernel.
    fork: str | None
    version_num: int

    @property
    def kernel(self) -> str:
        """`9.4` for 90426, `12` for 120022 — the kernel the way its major is written."""
        first, second = divmod(self.version_num // 100, 100)
        return str(first) if first >= 10 else f"{first}.{second}"


class _PgServerQuestion:
    """`version()` and `server_version_num`, asked at most once per run and only on demand.

    Two rules depend on whether the server is a Greenplum/Greengage fork, and on which kernel:
    the write grants of a materialized view mart, and the scan estimates of a plan. Neither
    holds for every PostgreSQL-family server, and the question is asked only by a rule that
    needs the answer, so a run that meets neither asks exactly what it asked before.
    """

    def __init__(self, run_query: RunQuery) -> None:
        self._run_query = run_query
        self._asked = False
        self._answer: _PgServer | None = None

    def __call__(self) -> _PgServer | None:
        """The server, or `None` when the engine refused or left either half unanswered."""
        if not self._asked:
            self._asked = True
            rows = _ask(self._run_query, _PG_SERVER_QUESTION)
            self._answer = _pg_server(rows[0] if rows else {})
        return self._answer


#: Schema-qualified, as every catalog question E5 added: a `search_path` that puts a schema
#: before `pg_catalog` would otherwise answer with whatever that schema calls `version`.
_PG_SERVER_QUESTION = (
    "SELECT pg_catalog.version() AS version, "
    "pg_catalog.current_setting('server_version_num')::int AS kernel_num"
)


def _pg_server(row: dict[str, Any]) -> _PgServer | None:
    """The server `version()` and `server_version_num` describe; `None` unless both agree.

    A banner that reads neither as `PostgreSQL <version>[tail] [(<product>) ]on …` nor as
    `PostgreSQL <version>[tail], compiled by Visual C++ build <n>, <32|64>-bit…`, and one whose
    major is not that of `server_version_num` (`16` for 160004, `9.4` for 90426), is an answer
    the gate cannot read, and counts as no answer.
    """
    text, number = row.get("version"), row.get("kernel_num")
    if not isinstance(text, str):
        return None
    if isinstance(number, bool) or not isinstance(number, int) or number < 0:
        return None
    banner = _PG_BANNER.match(text) or _PG_BANNER_MSVC.match(text)
    if banner is None:
        return None
    parts = [int(part) for part in banner["version"].split(".")]
    major = (number // 10000,) if number >= 100000 else (number // 10000, number // 100 % 100)
    if tuple(parts[: len(major)]) != major:
        return None
    product = banner.groupdict().get("product") or ""
    if not product.startswith(_PG_FORK_PRODUCTS):
        return _PgServer(fork=None, version_num=number)
    return _PgServer(fork=product.split(" build", 1)[0].strip(), version_num=number)


def _pg_matview_takes_no_writes(server: _PgServer | None) -> str | None:
    """`None` where a materialized view is known to refuse every write; why not otherwise.

    PostgreSQL refuses each `INSERT`, `UPDATE`, `DELETE` and `TRUNCATE` of a materialized view
    (`42809`; 16, 17 and the 9.4.26 kernel, live), and so does Greengage 7.5.1 on its 12 kernel
    (live). Greengage 6.32.0 on the 9.4 kernel does not: a role granted the three wrote the view
    (`INSERT 0 1`, `UPDATE 92`, `DELETE 92`; only `TRUNCATE` was refused, live). So the grants of
    a fork on a kernel before 12 count as a table's, and so do those of a server that did not
    say what it is.
    """
    if server is None:
        return "version() went unanswered, so this server is not known to refuse its writes"
    if server.fork is None or server.version_num >= _PG_KERNEL_12:
        return None
    return (
        f"{server.fork} runs on the PostgreSQL {server.kernel} kernel, where a materialized "
        "view takes INSERT, UPDATE and DELETE (Greengage 6.32.0, live)"
    )


def _pg_matview_writes(server: _PgServer | None) -> tuple[str, ...]:
    """The table-level grants that write a materialized view whose grants count at all.

    Greengage 6.32.0 refused `TRUNCATE` of one (`42809`, live) while it took the other three, so
    on a fork it is not counted; a server that did not say what it is gets every one counted.
    """
    if server is None:
        return _PG_WRITE_PRIVILEGES
    return tuple(privilege for privilege in _PG_WRITE_PRIVILEGES if privilege != "TRUNCATE")


def _postgres_role(
    run_query: RunQuery,
    questions: EnvironmentQuestions,
    rows: list[dict[str, Any]] | None,
    *,
    row_security: bool,
    server: _PgServerQuestion,
) -> RoleFacts:
    """A superuser bypasses privileges, so it is writable however the grants read.

    `rows` is the identity answer. Without `row_security` the kernel has no `BYPASSRLS` to
    report and nothing to bypass: the flag is not among the unreported fields and
    `bypasses_row_security` stays unset for every role.
    """
    if not rows:
        return RoleFacts(
            name="unknown",
            read_only=False,
            evidence=(
                "unreported role identity, superuser status and BYPASSRLS, "
                "so read-only access is not established"
                if row_security
                else "unreported role identity and superuser status, "
                "so read-only access is not established"
            ),
            bypasses_row_security=None,
        )
    first = rows[0]
    name = str(first.get("name") or "unknown")
    superuser_answer = first.get("superuser")
    bypass_answer = first.get("bypassrls")
    superuser = _truthy(superuser_answer)
    # A superuser is not subject to row security either, so the two facts share one answer.
    bypasses: bool | None = None
    if row_security and (superuser or _truthy(bypass_answer)):
        bypasses = True
    elif row_security and superuser_answer is not None and bypass_answer is not None:
        bypasses = False
    if superuser:
        return RoleFacts(
            name=name,
            read_only=False,
            evidence="a superuser, whose writes no privilege check can stop",
            bypasses_row_security=bypasses,
        )

    unreported_identity: list[str] = []
    if not first.get("name"):
        unreported_identity.append("role name")
    if superuser_answer is None:
        unreported_identity.append("superuser status")
    if row_security and bypass_answer is None:
        unreported_identity.append("BYPASSRLS")
    if unreported_identity:
        return RoleFacts(
            name=name,
            read_only=False,
            evidence=(
                f"unreported {', '.join(unreported_identity)} in role identity, "
                "so read-only access is not established"
            ),
            bypasses_row_security=bypasses,
        )

    writable: list[str] = []
    unreported: list[str] = []
    ownership_answers: list[tuple[dict[str, Any], str, str]] = []
    matviews: list[str] = []
    counted: dict[str, str] = {}  # a materialized view whose write grants count -> why
    untruncated: list[str] = []  # a counted one whose TRUNCATE grant is not
    for question in questions.tables:
        privileges = ", ".join(
            f"has_table_privilege({_pg_relation_literal(question.table)}, "
            f"{_literal(privilege)}) AS {privilege.lower()}"
            for privilege in _PG_WRITE_PRIVILEGES
        )
        granted = _ask(
            run_query,
            f"SELECT {privileges}, {_pg_maintain_sql(_pg_relation_literal(question.table))}, "
            f"{_pg_ownership_sql('current_user')}, c.relkind AS relkind "
            f"FROM (SELECT to_regclass({_pg_relation_literal(question.table)}) AS oid) mart "
            "LEFT JOIN pg_class c ON c.oid = mart.oid "
            "LEFT JOIN pg_namespace n ON n.oid = c.relnamespace",
        )
        table_grants = granted[0] if granted else {}
        ownership_answers.append((table_grants, question.table, f"current role {name}"))
        writes: tuple[str, ...] = _PG_WRITE_PRIVILEGES
        if _pg_matview(table_grants):
            # A materialized view takes no INSERT, UPDATE, DELETE or TRUNCATE whatever is
            # granted (`42809`, PostgreSQL 16 and the 9.4.26 kernel, live): REFRESH changes it,
            # which takes its ownership — weighed as for any mart — or, from PostgreSQL 17,
            # `MAINTAIN` (ADR 0012, D2). Not on a fork before the 12 kernel, which writes it.
            _pg_maintain_evidence(table_grants, question.table, None, writable, unreported)
            why = _pg_matview_takes_no_writes(server())
            if why is None:
                matviews.append(question.table)
                continue
            counted.setdefault(question.table, why)
            writes = _pg_matview_writes(server())
            if "TRUNCATE" not in writes:
                untruncated.append(question.table)
        missing_table = [p for p in writes if table_grants.get(p.lower()) is None]
        if missing_table:
            unreported.append(f"table {'/'.join(missing_table)} privileges on {question.table}")
        for privilege in writes:
            if _truthy(table_grants.get(privilege.lower())):
                writable.append(f"{privilege} on {question.table}")
        column_privileges = ", ".join(
            f"has_any_column_privilege({_pg_relation_literal(question.table)}, "
            f"{_literal(privilege)}) AS column_{privilege.lower()}"
            for privilege in _PG_COLUMN_WRITE_PRIVILEGES
        )
        column_granted = _ask(run_query, f"SELECT {column_privileges}")
        column_grants = column_granted[0] if column_granted else {}
        missing_column = [
            p
            for p in _PG_COLUMN_WRITE_PRIVILEGES
            if column_grants.get(f"column_{p.lower()}") is None
        ]
        if missing_column:
            unreported.append(f"column {'/'.join(missing_column)} privileges on {question.table}")
        for privilege in _PG_COLUMN_WRITE_PRIVILEGES:
            if not _truthy(table_grants.get(privilege.lower())) and _truthy(
                column_grants.get(f"column_{privilege.lower()}")
            ):
                writable.append(f"{privilege} on columns of {question.table}")
    # A write to a partition or an inheritance child is a write to the mart: its rows are the
    # mart's rows (Greengage 6.32.0 and 7.5.1, PostgreSQL 16.15, live — `count` of the mart went
    # 91 → 92 after an INSERT into a partition the role held INSERT on and nothing else).
    descendants = {
        mart: _pg_descendant_privileges(
            run_query, mart, f"current role {name}", writable, unreported
        )
        for mart in dict.fromkeys(question.table for question in questions.tables)
    }
    reach_clause = _pg_set_role_write_privileges(
        run_query,
        questions,
        writable,
        unreported,
        ownership_answers,
        server=server,
        counted=counted,
        descendants=descendants,
    )
    for answer, mart, holder in ownership_answers:
        _pg_ownership_evidence(answer, mart, holder, writable, unreported)
    notes = "".join(
        f"; {mart} is a materialized view whose write grants count as a table's: {why}"
        for mart, why in counted.items()
    )
    # One relation can descend from two in-scope marts; it is counted once.
    below = len({oid for found in descendants.values() if found for oid in found})
    return RoleFacts(
        name=name,
        read_only=not writable and not unreported,
        evidence=(
            f"granted {'; '.join(writable)}{notes}"
            if writable
            else (
                f"unreported {'; '.join(unreported)}, so read-only access is not "
                f"established{notes}"
                if unreported
                else _pg_read_only_evidence(
                    reach_clause,
                    list(dict.fromkeys(matviews)),
                    below,
                    untruncated=list(dict.fromkeys(untruncated)),
                )
                + notes
            )
        ),
        bypasses_row_security=bypasses,
    )


#: Every relation below a mart in `pg_inherits`, at any depth: partitions of every level,
#: legacy and declarative, and inheritance children. The recursion sits in a subquery, so the
#: question starts with `SELECT` like every other; it was answered to a select-only role on
#: Greengage 6.32.0 (two levels of legacy subpartitions) and Greengage 7.5.1 (live). `UNION`,
#: not `UNION ALL`: a child of two parents below the mart is one relation, not two. Every
#: catalog name is schema-qualified, so a `search_path` that puts a schema of the role's
#: before `pg_catalog` cannot answer for the catalog with a relation of its own.
_PG_DESCENDANTS = (
    "SELECT c.oid AS oid, n.nspname AS schema, c.relname AS relname, {privileges} "
    "FROM (WITH RECURSIVE tree(oid) AS (SELECT i.inhrelid FROM pg_catalog.pg_inherits i "
    "WHERE i.inhparent = pg_catalog.to_regclass({mart}) UNION SELECT i.inhrelid "
    "FROM pg_catalog.pg_inherits i JOIN tree t ON i.inhparent = t.oid) SELECT oid FROM tree) d "
    "JOIN pg_catalog.pg_class c ON c.oid = d.oid "
    "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace ORDER BY n.nspname, c.relname"
)


def _pg_write_columns(holder: str, relation: str) -> str:
    """The write, column-write and ownership answers of `holder` on `relation` (both SQL)."""
    table = ", ".join(
        f"pg_catalog.has_table_privilege({holder}, {relation}, {_literal(privilege)}) AS "
        f"{privilege.lower()}"
        for privilege in _PG_WRITE_PRIVILEGES
    )
    columns = ", ".join(
        f"pg_catalog.has_any_column_privilege({holder}, {relation}, {_literal(privilege)}) AS "
        f"column_{privilege.lower()}"
        for privilege in _PG_COLUMN_WRITE_PRIVILEGES
    )
    return f"{table}, {columns}, {_pg_ownership_sql(holder)}"


def _pg_descendant_privileges(
    run_query: RunQuery, mart: str, holder: str, writable: list[str], unreported: list[str]
) -> dict[int, str] | None:
    """The current role's write questions, asked of every descendant of `mart` in one question.

    Returns the descendants by oid (`{}` for none), or `None` where the engine refused the
    question, which then goes unreported: an unanswered question about the descendants does
    not establish that the role cannot write the mart through one of them.
    """
    rows = _ask(
        run_query,
        _PG_DESCENDANTS.format(
            mart=_pg_relation_literal(mart),
            privileges=_pg_write_columns("current_user", "c.oid"),
        ),
    )
    if rows is None:
        unreported.append(f"write privileges on the descendants of {mart}")
        return None
    found: dict[int, str] = {}
    answers: list[tuple[str, dict[str, Any]]] = []
    for row in rows:
        named = _pg_descendant_name(row)
        if named is None:
            unreported.append(f"the name of a descendant of {mart}")
            continue
        oid, relation = named
        if oid in found:  # the same relation by a second path, from an answer that repeats it
            continue
        found[oid] = relation
        answers.append((relation, row))
    _pg_descendant_evidence(answers, mart, holder, "", writable, unreported)
    return found


def _pg_descendant_name(row: dict[str, Any]) -> tuple[int, str] | None:
    """The oid and `schema.name` of one descendant row; `None` when either is missing."""
    oid, schema, name = _pg_oid(row.get("oid")), row.get("schema"), row.get("relname")
    if oid is None or not schema or not name:
        return None
    return oid, _pg_shown(str(schema), str(name))


#: The largest value an `oid` holds: it is an unsigned 32-bit integer.
_PG_OID_MAX = 4294967295
_PG_PLAIN_NAME = re.compile(r"[a-z_][a-z0-9_$]*")


def _pg_oid(value: object) -> int | None:
    """An oid as the catalog answered it — an `int` or a string of ASCII digits — in range.

    `"²".isdigit()` is true and `int("²")` raises, so digits are matched as ASCII; a `bool`,
    zero and anything past 2**32 - 1 are not an oid either. Only the significant digits go
    to `int()`, which raises on more than 4300: more than ten of them is past the range, and
    none (a string of zeros, however long) is zero.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        number = value
    elif isinstance(value, str) and value.isascii() and value.isdigit():
        significant = value.lstrip("0")
        if not significant or len(significant) > len(str(_PG_OID_MAX)):
            return None
        number = int(significant)
    else:
        return None
    return number if 1 <= number <= _PG_OID_MAX else None


def _pg_shown(schema: str, name: str) -> str:
    """`schema.name` for evidence, a part that is not a plain lower-case name double-quoted.

    `"a.b".c` and `a."b.c"` are two relations, and unquoted both would read `a.b.c`.
    """
    return ".".join(
        part if _PG_PLAIN_NAME.fullmatch(part) else '"' + part.replace('"', '""') + '"'
        for part in (schema, name)
    )


def _pg_descendant_evidence(
    answers: list[tuple[str, dict[str, Any]]],
    mart: str,
    holder: str,
    through: str,
    writable: list[str],
    unreported: list[str],
) -> None:
    """Weigh the answers for descendants of `mart`, one phrase per privilege for all of them.

    A partitioned mart may have hundreds of partitions, and a grant on the parent may cascade to
    each, so the descendants a phrase concerns are counted and the first few named. `through`
    is empty for the current role and `, through SET ROLE r` for a reached one.
    """
    granted: dict[str, list[str]] = {}
    missing: dict[str, list[str]] = {}
    for relation, row in answers:
        table_granted: set[str] = set()
        for privilege in _PG_WRITE_PRIVILEGES:
            value = row.get(privilege.lower())
            if value is None:
                missing.setdefault(f"table {privilege} privilege", []).append(relation)
            elif _truthy(value):
                table_granted.add(privilege)
                granted.setdefault(privilege, []).append(relation)
        for privilege in _PG_COLUMN_WRITE_PRIVILEGES:
            value = row.get(f"column_{privilege.lower()}")
            if value is None:
                missing.setdefault(f"column {privilege} privilege", []).append(relation)
            elif _truthy(value) and privilege not in table_granted:
                granted.setdefault(f"{privilege} on columns", []).append(relation)
        for flag, owner_key, kind in (
            ("owns_mart", "owner_name", "ownership"),
            ("owns_schema", "schema_owner_name", "schema ownership"),
        ):
            answer, owner = row.get(flag), row.get(owner_key)
            if answer is None or not owner:
                missing.setdefault(kind, []).append(relation)
            if _truthy(answer):
                granted.setdefault(f"{kind} by {owner or 'unknown'}", []).append(relation)
    for what, relations in granted.items():
        named = _pg_descendants_named(relations, mart)
        if what.startswith(("ownership", "schema ownership")):
            kind, _, owner = what.partition(" by ")
            writable.append(f"{kind} of {named}, by {owner}, held through {holder} (USAGE)")
        elif what.endswith(" on columns"):
            writable.append(f"{what.removesuffix(' on columns')} on columns of {named}{through}")
        else:
            writable.append(f"{what} on {named}{through}")
    for what, relations in missing.items():
        unreported.append(f"{what} of {holder} on {_pg_descendants_named(relations, mart)}")


#: How many relations a phrase names before it counts the rest: a partitioned mart may have
#: hundreds of partitions.
_NAMED_RELATIONS = 3


def _first_few(relations: list[str]) -> str:
    """`dm.a, dm.b, dm.c and 4 more`."""
    shown = relations[:_NAMED_RELATIONS]
    rest = len(relations) - len(shown)
    return ", ".join(shown) + (f" and {rest} more" if rest else "")


def _pg_descendants_named(relations: list[str], mart: str) -> str:
    """`dm.m09, a descendant of dm.sales` / `dm.m08, dm.m09 and 4 more, descendants of dm.sales`."""
    if len(relations) == 1:
        return f"{relations[0]}, a descendant of {mart}"
    return f"{_first_few(relations)}, descendants of {mart}"


def _pg_matview(answer: dict[str, Any]) -> bool:
    """Whether the catalog answered that the mart is a materialized view (relkind `m`)."""
    return str(answer.get("relkind") or "") == "m"


def _pg_maintain_sql(mart: str, role: str | None = None) -> str:
    """Whether `role` (the current role if `None`) holds `MAINTAIN` on the quoted `mart`.

    PostgreSQL 17 added the privilege — `GRANT ALL` and membership in `pg_maintain` carry it
    too — and with it `REFRESH MATERIALIZED VIEW` by a role that does not own the view, which
    recomputes or empties the rows the gate reads. An older server refuses the word, so the
    server picks inside the question, as `_PG_REACHABLE_ROLES` does: below 17 no role holds
    it, and the answer is false rather than unanswered.
    """
    holder = f"{role}, " if role else ""
    return (
        "CASE WHEN current_setting('server_version_num')::int >= 170000 "
        f"THEN has_table_privilege({holder}{mart}, 'MAINTAIN') ELSE false END AS maintain"
    )


def _pg_maintain_evidence(
    row: dict[str, Any], mart: str, role: str | None, writable: list[str], unreported: list[str]
) -> None:
    """Weigh `MAINTAIN` on a materialized view: its holder refreshes the view, which writes it.
    On any other relation it changes no row (VACUUM, ANALYZE, CLUSTER, REINDEX, LOCK TABLE)."""
    held = row.get("maintain")
    if held is None:
        unreported.append(f"MAINTAIN privilege{f' of {role}' if role else ''} on {mart}")
    elif _truthy(held):
        writable.append(f"MAINTAIN on {mart}{f' through SET ROLE {role}' if role else ''}")


def _pg_read_only_evidence(
    reach_clause: str,
    matviews: list[str],
    descendants: int = 0,
    *,
    untruncated: list[str] | None = None,
) -> str:
    """The clean evidence; the materialized views, whose write grants were not counted, named.

    `descendants` counts the partitions and inheritance children of the marts, which were asked
    the same questions; a run whose marts have none keeps the evidence it had before.
    `untruncated` are the materialized views of a fork before the 12 kernel, whose other write
    grants were counted and whose `TRUNCATE` was not: the evidence says so rather than deny a
    `TRUNCATE` grant it did not weigh.
    """
    marts = (
        f"any in-scope mart or any of their {descendants} "
        f"{'descendant' if descendants == 1 else 'descendants'}"
        if descendants
        else "any in-scope mart"
    )
    if untruncated:
        named = (
            f"{untruncated[0]} is a materialized view, whose TRUNCATE grant was not counted"
            if len(untruncated) == 1
            else f"{', '.join(untruncated)} are materialized views, whose TRUNCATE grants were "
            "not counted"
        )
        return (
            f"no INSERT, UPDATE, DELETE or TRUNCATE privilege on {marts} but a materialized "
            "view, no INSERT, UPDATE or DELETE privilege on a materialized view and no INSERT or "
            f"UPDATE privilege on any of their columns{reach_clause}; {named}: a kernel before "
            "12 refuses a TRUNCATE of a materialized view (Greengage 6.32.0, `42809`, live)"
        )
    if not matviews:
        return (
            f"no INSERT, UPDATE, DELETE or TRUNCATE privilege on {marts} "
            "and no INSERT or UPDATE privilege on any of their columns" + reach_clause
        )
    named = (
        f"{matviews[0]} is a materialized view, which takes no INSERT, UPDATE, DELETE or "
        "TRUNCATE whatever is granted on it"
        if len(matviews) == 1
        else f"{', '.join(matviews)} are materialized views, which take no INSERT, UPDATE, "
        "DELETE or TRUNCATE whatever is granted on them"
    )
    return (
        f"no INSERT, UPDATE, DELETE or TRUNCATE privilege on {marts} but a materialized "
        "view, no MAINTAIN privilege on a materialized view and no INSERT or UPDATE privilege "
        f"on any of their columns{reach_clause}; {named}"
    )


def _pg_set_role_write_privileges(
    run_query: RunQuery,
    questions: EnvironmentQuestions,
    writable: list[str],
    unreported: list[str],
    ownership_answers: list[tuple[dict[str, Any], str, str]],
    *,
    server: _PgServerQuestion,
    counted: dict[str, str],
    descendants: dict[str, dict[int, str] | None],
) -> str:
    """Ask the roles `SET ROLE` reaches the same write questions, and report them.

    The descendants of each mart the current role's question found are asked about too, in one
    question per mart naming every reached role; a mart whose descendants went unanswered has
    already gone unreported.

    The privilege functions above answer for `current_user` and what it inherits, so a
    role granted to a `NOINHERIT` member — or the session user parked behind a role
    default — holds write privileges none of those questions can see, while the session
    can switch into it and write (PostgreSQL 16.15, live). The collector never switches;
    it only asks. Returns the reachability clause of the read-only evidence.
    """
    reach = _ask(run_query, _PG_REACHABLE_ROLES)
    if reach is None:
        unreported.append("roles reachable through SET ROLE")
        return ""
    if not reach:
        return "; SET ROLE reaches no other role"
    names: list[str] = []
    unnamed = 0
    superuser_reached = False
    for row in reach:
        value = row.get("name")
        # No strip: a quoted role name may carry spaces that are part of it.
        role = None if value is None or str(value) == "" else str(value)
        if role is None:
            unnamed += 1
        elif role not in names:
            names.append(role)
        flag = row.get("superuser")
        if flag is None:
            unreported.append(f"superuser status of {role or 'unknown'}")
        elif _truthy(flag):
            writable.append(f"SET ROLE to superuser {role or 'unknown'}")
            superuser_reached = True
    if unnamed:
        unreported.append(
            "name of a role reachable through SET ROLE"
            if unnamed == 1
            else f"names of {unnamed} roles reachable through SET ROLE"
        )
    if names and not superuser_reached:
        # One question per distinct mart, however many questions read that mart.
        for mart in dict.fromkeys(question.table for question in questions.tables):
            answer = _ask(run_query, _pg_reachable_privilege_sql(mart, names))
            if answer is None:
                unreported.append(f"write privileges of {', '.join(names)} on {mart}")
                ownership_answers.extend(({}, mart, f"SET ROLE {role}") for role in names)
                continue
            rows: dict[str, dict[str, Any]] = {}
            for row in answer:
                value = row.get("name")
                # A missing, NULL or empty name stands for no requested role; indexing
                # it by `str(None)` would let the literal role name "None" take such a
                # row's answers.
                if value is None or str(value) == "":
                    continue
                rows.setdefault(str(value), row)
            for role in names:
                answer_row = rows.get(role)
                ownership_answers.append((answer_row or {}, mart, f"SET ROLE {role}"))
                if answer_row is None:
                    unreported.append(f"write privileges of {role} on {mart}")
                    continue
                writes: tuple[str, ...] = _PG_WRITE_PRIVILEGES
                if _pg_matview(answer_row):
                    # no grant but MAINTAIN writes a materialized view, unless the server is
                    # a fork on a kernel before 12; ownership is asked
                    _pg_maintain_evidence(answer_row, mart, role, writable, unreported)
                    why = _pg_matview_takes_no_writes(server())
                    if why is None:
                        continue
                    counted.setdefault(mart, why)
                    writes = _pg_matview_writes(server())

                missing_table = [
                    privilege for privilege in writes if answer_row.get(privilege.lower()) is None
                ]
                if missing_table:
                    unreported.append(
                        f"table {'/'.join(missing_table)} privileges of {role} on {mart}"
                    )
                granted_table = [
                    privilege for privilege in writes if _truthy(answer_row.get(privilege.lower()))
                ]
                writable.extend(
                    f"{privilege} on {mart} through SET ROLE {role}" for privilege in granted_table
                )
                missing_column = [
                    privilege
                    for privilege in _PG_COLUMN_WRITE_PRIVILEGES
                    if answer_row.get(f"column_{privilege.lower()}") is None
                ]
                if missing_column:
                    unreported.append(
                        f"column {'/'.join(missing_column)} privileges of {role} on {mart}"
                    )
                # A table-level grant already covers the whole mart, so the column
                # question's true answer for it adds nothing — the same deduplication
                # the current role's own answers get.
                writable.extend(
                    f"{privilege} on columns of {mart} through SET ROLE {role}"
                    for privilege in _PG_COLUMN_WRITE_PRIVILEGES
                    if privilege not in granted_table
                    and _truthy(answer_row.get(f"column_{privilege.lower()}"))
                )
        for mart, found in descendants.items():
            if found:
                _pg_reachable_descendant_privileges(
                    run_query, mart, found, names, writable, unreported
                )
    return f", for this role or any role SET ROLE reaches ({', '.join(names)})"


def _pg_reachable_descendant_privileges(
    run_query: RunQuery,
    mart: str,
    found: dict[int, str],
    names: list[str],
    writable: list[str],
    unreported: list[str],
) -> None:
    """The reached roles' write questions about the descendants of `mart`, by oid, at once."""
    listed = ", ".join(_literal(role) for role in names)
    oids = ", ".join(str(oid) for oid in sorted(found))
    answer = _ask(
        run_query,
        f"SELECT r.rolname AS name, c.oid AS oid, {_pg_write_columns('r.oid', 'c.oid')} "
        "FROM pg_catalog.pg_roles r CROSS JOIN pg_catalog.pg_class c "
        "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
        f"WHERE r.rolname IN ({listed}) AND c.oid IN ({oids}) ORDER BY r.rolname, c.oid",
    )
    if answer is None:
        unreported.append(f"write privileges of {', '.join(names)} on the descendants of {mart}")
        return
    by_role: dict[str, dict[int, dict[str, Any]]] = {}
    for row in answer:
        value, oid = row.get("name"), _pg_oid(row.get("oid"))
        if value is None or str(value) == "" or oid is None:
            continue
        by_role.setdefault(str(value), {}).setdefault(oid, row)
    for role in names:
        rows = by_role.get(role, {})
        absent = [relation for oid, relation in found.items() if oid not in rows]
        if absent:
            unreported.append(
                f"write privileges of {role} on {_pg_descendants_named(absent, mart)}"
            )
        _pg_descendant_evidence(
            [(relation, rows[oid]) for oid, relation in found.items() if oid in rows],
            mart,
            f"SET ROLE {role}",
            f", through SET ROLE {role}",
            writable,
            unreported,
        )


def _pg_ownership_sql(role: str) -> str:
    """Ownership by privileges held, including inheritance; catalogs available on 9.4.

    Schema-qualified since verifier 140, because the descendants questions embed it (see
    `_PG_DESCENDANTS`); the mart's own questions embed it too, and are answered alike.
    """
    return (
        "pg_catalog.pg_get_userbyid(c.relowner) AS owner_name, "
        f"pg_catalog.pg_has_role({role}, c.relowner, 'USAGE') AS owns_mart, "
        "pg_catalog.pg_get_userbyid(n.nspowner) AS schema_owner_name, "
        f"pg_catalog.pg_has_role({role}, n.nspowner, 'USAGE') AS owns_schema"
    )


def _pg_ownership_evidence(
    row: dict[str, Any], mart: str, holder: str, writable: list[str], unreported: list[str]
) -> None:
    for flag, owner_key, kind in (
        ("owns_mart", "owner_name", "ownership"),
        ("owns_schema", "schema_owner_name", "schema ownership"),
    ):
        answer = row.get(flag)
        owner = row.get(owner_key)
        if answer is None or not owner:
            unreported.append(f"{kind} of {mart} for {holder}")
        if _truthy(answer):
            writable.append(
                f"{kind} of {mart} by {owner or 'unknown'}, held through {holder} (USAGE)"
            )


def _pg_reachable_privilege_sql(mart: str, roles: list[str]) -> str:
    """The current role's write questions, asked of other roles by oid in one question."""
    privileges = ", ".join(
        f"has_table_privilege(r.oid, {_pg_relation_literal(mart)}, {_literal(privilege)}) AS "
        f"{privilege.lower()}"
        for privilege in _PG_WRITE_PRIVILEGES
    )
    columns = ", ".join(
        f"has_any_column_privilege(r.oid, {_pg_relation_literal(mart)}, {_literal(privilege)}) AS "
        f"column_{privilege.lower()}"
        for privilege in _PG_COLUMN_WRITE_PRIVILEGES
    )
    listed = ", ".join(_literal(role) for role in roles)
    return (
        f"SELECT r.rolname AS name, {privileges}, "
        f"{_pg_maintain_sql(_pg_relation_literal(mart), 'r.oid')}, {columns}, "
        f"{_pg_ownership_sql('r.oid')}, "
        "c.relkind AS relkind FROM pg_roles r LEFT JOIN pg_class c ON c.oid = "
        f"to_regclass({_pg_relation_literal(mart)}) "
        "LEFT JOIN pg_namespace n ON n.oid = c.relnamespace "
        f"WHERE r.rolname IN ({listed}) ORDER BY r.rolname"
    )


def _postgres_table(
    run_query: RunQuery, question: TableQuestion, *, row_security: bool
) -> TableFacts:
    table = question.table
    schema, name = _table_parts(table)
    present = _ask(
        run_query,
        "SELECT tablename FROM pg_tables WHERE schemaname = "
        f"{_literal(schema)} AND tablename = {_literal(name)} "
        "UNION ALL SELECT viewname FROM pg_views WHERE schemaname = "
        f"{_literal(schema)} AND viewname = {_literal(name)} "
        # A materialized view is in neither of the two above (relkind `m`).
        "UNION ALL SELECT matviewname FROM pg_matviews WHERE schemaname = "
        f"{_literal(schema)} AND matviewname = {_literal(name)} "
        # Nor is a foreign table (relkind `f`), which no catalog view but `pg_class` lists
        # (PostgreSQL 16 and the 9.4.26 kernel, live; ADR 0012, D2).
        "UNION ALL SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = "
        f"c.relnamespace WHERE c.relkind = 'f' AND n.nspname = {_literal(schema)} "
        f"AND c.relname = {_literal(name)}",
    )
    if present is None:
        # The catalog views were refused, not empty: read as "no row", the refusal named a mart
        # the role reads `access.table_absent` (ADR 0010, F1). `to_regclass` resolves the name
        # without any of the three views; refused or `NULL`, the mart stays absent, as before.
        present = _ask(
            run_query,
            f"SELECT 1 AS present WHERE to_regclass({_pg_relation_literal(table)}) IS NOT NULL",
        )
    if not present:
        return TableFacts(
            table=table, event_time_column=question.event_time_column, exists=False, readable=False
        )
    reads = _pg_column_reads(run_query, table, question.columns)
    # A kernel that predates row-level security has neither `pg_policy` nor
    # `pg_class.relrowsecurity`: no policy can exist on the mart and there is no switch.
    policies = _pg_policies(run_query, table) if row_security else []
    security, owner_bypass = _pg_row_security(run_query, table) if row_security else (None, None)
    # Column grants alone make `has_table_privilege(…, 'SELECT')` false while the role reads
    # the mart perfectly well; the narrower question would block a release over a mart the
    # gate is about to read. Which columns are out of reach is `check_security`'s finding.
    readable = _ask(
        run_query, f"SELECT has_any_column_privilege({_pg_relation_literal(table)}, 'SELECT') AS ok"
    )
    if not readable or not _truthy(readable[0].get("ok")):
        return TableFacts(
            table=table,
            event_time_column=question.event_time_column,
            exists=True,
            readable=False,
            column_reads=reads,
            row_security_enabled=security,
            owner_bypasses_row_security=owner_bypass,
            row_policies=policies,
        )
    unpopulated = TableFacts(
        table=table,
        event_time_column=question.event_time_column,
        exists=True,
        readable=False,
        populated=False,
        column_reads=reads,
        row_security_enabled=security,
        owner_bypasses_row_security=owner_bypass,
        row_policies=policies,
    )
    unfit: Exception | None = None
    try:
        reading = _ask(
            run_query,
            f"SELECT count(*) AS rows_seen, max({_ident(question.event_time_column)}) AS "
            f"max_event_time FROM {_qualified(schema, name)}",
        )
    except Exception as error:  # re-raised below unless the event-time column no longer fits
        if _pg_unpopulated(run_query, error, schema, name):
            return unpopulated
        if _unfit(error, postgres=True) is None:
            raise
        # As on ClickHouse: the rows are still there to count, and nothing dates them.
        unfit = error
        try:
            reading = _ask(
                run_query, f"SELECT count(*) AS rows_seen FROM {_qualified(schema, name)}"
            )
        except Exception as second:  # re-raised unless the view holds no data
            if not _pg_unpopulated(run_query, second, schema, name):
                raise
            return unpopulated
    if not reading:
        # As on ClickHouse, a `max()` the engine could not run is not weighed here: a role
        # refused even `count(*)` is `access.table_unreadable`, a block whatever became of
        # the column (and `has_any_column_privilege` above makes that refusal unlikely).
        return TableFacts(
            table=table,
            event_time_column=question.event_time_column,
            exists=True,
            readable=False,
            column_reads=reads,
            row_security_enabled=security,
            owner_bypasses_row_security=owner_bypass,
            row_policies=policies,
        )
    columns = _catalog_columns(
        _ask(
            run_query,
            "SELECT a.attname AS name, format_type(a.atttypid, a.atttypmod) AS type "
            "FROM pg_attribute a WHERE a.attrelid = "
            f"to_regclass({_pg_relation_literal(table)}) AND a.attnum > 0 AND NOT a.attisdropped",
        )
    )
    # Layout stays unreported here: the distribution policy and partition levels live in
    # Greenplum-only catalogs that differ by release (`pg_partitions` and `pg_partition_rule`
    # read on Greengage 6.32.0 and absent on 7.5.1, live), and nothing pins a reading of them.
    facts = _reading(
        table,
        reading[0],
        event_time_column=question.event_time_column,
        # psycopg hands a `timestamp`, a clock with no zone, back naive.
        naive_in_utc=False,
        columns=columns,
        layout=None,
        column_reads=reads,
        row_security_enabled=security,
        owner_bypasses_row_security=owner_bypass,
        row_policies=policies,
    )
    return _undated(unfit, question, facts, postgres=True)


def _pg_unpopulated(run_query: RunQuery, error: Exception, schema: str, name: str) -> bool:
    """Whether `error` is the `55000` of a materialized view that holds no data.

    A view created or last refreshed `WITH NO DATA` answers every query with `55000` until it
    is refreshed (PostgreSQL 16 and the 9.4.26 kernel, live); `55000` is not the view's alone,
    so `pg_matviews` is asked whether the mart is one that holds no data (ADR 0012, D2).
    """
    if postgres_sqlstate(error) != "55000":
        return False
    answer = _ask(
        run_query,
        "SELECT ispopulated FROM pg_matviews WHERE schemaname = "
        f"{_literal(schema)} AND matviewname = {_literal(name)}",
    )
    if not answer:  # no such view, or the question refused: the error is what it was
        return False
    return answer[0].get("ispopulated") is False


def _pg_column_reads(
    run_query: RunQuery, table: str, columns: dict[str, str]
) -> dict[str, bool] | None:
    """`has_column_privilege` per column the metrics read, asked by attribute number.

    Only columns the mart actually has come back: asking by name for one it does not have
    raises, and a column that is not there is `check_physical`'s finding, not this one.
    """
    if not columns:
        return {}
    wanted = ", ".join(_literal(column) for column in sorted(columns))
    rows = _ask(
        run_query,
        "SELECT a.attname AS name, has_column_privilege(a.attrelid, a.attnum, 'SELECT') AS ok "
        f"FROM pg_attribute a WHERE a.attrelid = to_regclass({_pg_relation_literal(table)}) "
        f"AND a.attnum > 0 AND NOT a.attisdropped AND a.attname IN ({wanted})",
    )
    if rows is None:
        return None
    return {str(row.get("name")): _truthy(row.get("ok")) for row in rows}


def _pg_policies(run_query: RunQuery, table: str) -> list[RowPolicyFacts] | None:
    """Read-affecting policies on this mart, and whether they name this session.

    `polroles` holds `0` for `PUBLIC`, and membership is a role question rather than a name
    one — `pg_has_role` is what answers it for a policy attached to a group role.
    """
    rows = _ask(
        run_query,
        "SELECT p.polname AS name, p.polpermissive AS permissive, "
        "pg_get_expr(p.polqual, p.polrelid) AS expression, "
        "(0 = ANY(p.polroles) OR EXISTS (SELECT 1 FROM pg_roles r WHERE r.oid = "
        "ANY(p.polroles) AND pg_has_role(current_user, r.oid, 'USAGE'))) AS applies "
        f"FROM pg_policy p WHERE p.polrelid = to_regclass({_pg_relation_literal(table)}) "
        "AND p.polcmd::text IN ('r', '*')",
    )
    if rows is None:
        return None
    return [
        RowPolicyFacts(
            name=str(row.get("name") or "policy"),
            applies_to_session=_truthy(row.get("applies")),
            restrictive=not _truthy(row.get("permissive")),
            expression=str(row.get("expression") or ""),
        )
        for row in rows
    ]


def _pg_row_security(run_query: RunQuery, table: str) -> tuple[bool | None, bool | None]:
    """The mart's switch and current owner's bypass, together with FORCE (9.5+).

    For a view mart the fact concerns only its own policies, which a view does not
    have; the policies of its base tables are not asked about.
    """
    rows = _ask(
        run_query,
        "SELECT c.relrowsecurity AS enabled, "
        "(pg_has_role(current_user, c.relowner, 'USAGE') AND NOT c.relforcerowsecurity) "
        "AS owner_bypasses FROM pg_class c WHERE c.oid = "
        f"to_regclass({_pg_relation_literal(table)})",
    )
    if not rows:
        return None, None
    owner_bypasses = rows[0].get("owner_bypasses")
    return _truthy(rows[0].get("enabled")), (
        None if owner_bypasses is None else _truthy(owner_bypasses)
    )


# --- shared -------------------------------------------------------------------


def _reading(
    table: str,
    row: dict[str, Any],
    *,
    event_time_column: str,
    naive_in_utc: bool,
    columns: dict[str, str] | None = None,
    layout: LayoutFacts | None = None,
    column_reads: dict[str, bool] | None = None,
    row_security_enabled: bool | None = None,
    owner_bypasses_row_security: bool | None = None,
    row_policies: list[RowPolicyFacts] | None = None,
) -> TableFacts:
    rows_seen = int(row.get("rows_seen") or 0)
    newest = row.get("max_event_time")
    return TableFacts(
        table=table,
        event_time_column=event_time_column,
        exists=True,
        readable=True,
        rows_seen=rows_seen,
        # An empty mart has nothing to date; ClickHouse would still hand back the epoch.
        max_event_time=_moment(newest, naive_in_utc=naive_in_utc) if rows_seen else None,
        columns=columns,
        layout=layout,
        column_reads=column_reads,
        row_security_enabled=row_security_enabled,
        owner_bypasses_row_security=owner_bypasses_row_security,
        row_policies=row_policies,
    )


def _catalog_columns(rows: list[dict[str, Any]] | None) -> dict[str, str] | None:
    """Column -> type as the catalog answered it; `None` where the engine refused the question.

    A refused catalog says nothing about the columns. Read as an empty answer it would say
    every declared column is gone: `physical.column_absent` (block) for each, and a drift that
    accounts for any `47`/`42703` the reference query or `max()` gets (ADR 0010, F1). An
    answered catalog with no rows stays `{}`, an answer `column_drift` weighs as any other
    (ClickHouse leaves out what the role may not read; PostgreSQL lists every column).
    """
    if rows is None:
        return None
    return {str(row.get("name")): str(row.get("type")) for row in rows}


def _key_list(value: object) -> list[str]:
    """`date, store_id` as ClickHouse prints a sorting key -> the columns it names."""
    if value is None:
        return []
    return [part.strip() for part in str(value).split(",") if part.strip()]


def _string_list(value: object) -> list[str]:
    """An `Array(String)` column as the client hands it over — or as text, from a raw driver."""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value]
    return [part.strip().strip("'") for part in str(value).strip("[]").split(",") if part.strip()]


def _truthy(value: object) -> bool:
    """Engine booleans arrive as `True`, `1` or `'1'` depending on the driver and the column."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return str(value or "").strip().lower() in {"1", "t", "true"}


def _moment(value: object, *, naive_in_utc: bool) -> str | None:
    """Engine value in a form `dwh.freshness` reads (docs/specs/event-time-readings.md).

    A date stays a day. A datetime that names an instant is spelled once, in UTC with `Z`,
    whatever zone the driver handed it back in: one instant read through two zones would
    otherwise seal two texts, and a second run into the same evidence directory would be
    refused. A naive datetime names an instant only where the driver reads it in UTC; where it
    does not, it is a clock with no zone and keeps none. An instant UTC cannot spell, before
    0001-01-01 or past 9999-12-31, keeps the offset it came with, which the check names as
    unreadable. Text is the engine's own and is only stripped.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.utcoffset() is None:
            if not naive_in_utc:
                return value.isoformat()
            value = value.replace(tzinfo=UTC)
        try:
            return value.astimezone(UTC).replace(tzinfo=None).isoformat() + "Z"
        except OverflowError:
            return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    return text or None


def _scalar(run_query: RunQuery, sql: str) -> str | None:
    rows = _ask(run_query, sql)
    if not rows:
        return None
    value = next(iter(rows[0].values()), None)
    return None if value is None else str(value)


def _ask(run_query: RunQuery, sql: str) -> list[dict[str, Any]] | None:
    """One question, or `None` if the engine refused it.

    A refusal is a fact about the environment — that is the half of step 7 this module
    collects — so it must not end the run. Anything else (a dropped connection, a syntax
    error of ours) is not an access fact and is raised for the caller to fail on.
    """
    try:
        return list(run_query(sql))
    except Exception as error:  # re-raised below unless the engine simply refused
        if _refused(error):
            return None
        raise


def _refused(error: Exception) -> bool:
    """Whether the engine said "not for you" or "no such object" rather than falling over."""
    state = postgres_sqlstate(error)
    if state is not None:
        return state in _PG_REFUSALS
    code = clickhouse_error_code(error)
    if code is not None:
        return code in _CH_REFUSALS
    return bool(_REFUSED_TEXT.search(str(error)))


def _literal(value: str) -> str:
    """A PostgreSQL catalog literal for the gate's checked UTF8, standard-string session.

    Only values containing a backslash need the E form; other SQL bytes stay as before.
    """
    if "\\" in value:
        escaped = value.replace("\\", "\\\\").replace("'", "''")
        return f"E'{escaped}'"
    escaped = value.replace("'", "''")
    return f"'{escaped}'"


def _ch_literal(value: str) -> str:
    """A ClickHouse string literal: every backslash doubled first, then every quote.

    A role name is an arbitrary string, and a backslash left alone escapes the next
    character: `role_name IN ('wri\\ter')` named no role although `wri\\ter` held
    `ALTER UPDATE`, and `'tail\\'` was a syntax error (ClickHouse 24.8.14.39, live).
    """
    escaped = value.replace("\\", "\\\\").replace("'", "''")
    return f"'{escaped}'"


def _table_parts(table: str) -> tuple[str, str]:
    namespace, _, name = table.partition(".")
    return namespace, name


def _pg_relation_literal(table: str) -> str:
    """One exact schema/name pair for PostgreSQL's relation-name input functions.

    Keep this separate from COUNT/MAX validation so absence and unreadability can
    still be reported for names outside that identifier rule. An untyped literal
    also fits to_regclass(cstring) on the 9.4 kernel.
    """
    schema, name = _table_parts(table)
    return _literal(".".join('"' + part.replace('"', '""') + '"' for part in (schema, name)))


def _ident(name: str) -> str:
    if not name.replace("_", "").isalnum():
        raise UnsafeIdentifierError(f"unsafe identifier: {name!r}")
    return f'"{name}"'


def _qualified(schema: str, name: str) -> str:
    return ".".join(_ident(part) for part in (schema, name))


__all__ = ["CLICKHOUSE", "UnsafeIdentifierError", "collect"]
