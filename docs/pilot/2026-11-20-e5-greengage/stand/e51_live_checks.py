# A probe script kept as it ran on the stands.
# ruff: noqa: E501, SIM115
"""E5-1 live checks on a GG stand (or PG16). Usage: E5_ENV=<envfile> python -I e51_live_checks.py

Builds database e51_checks and role e51_gate, then asks, as the gate role:
WITH RECURSIVE over pg_inherits for a two-level legacy partitioning, has_table_privilege(oid, oid,
text), EXPLAIN (VERBOSE, FORMAT JSON) scan-node keys under ORCA and the planner, and which
relations pg_stat_last_operation holds an ANALYZE row for after ANALYZE of the root. Prints no
secret.

Refuses to start when either name already exists on the server, and at the end drops only what this
run created (E5 review r1: it used to drop both names first, whoever's they were).
"""

import json
import os
import secrets

import psycopg

env = dict(
    line.strip().split("=", 1)
    for line in open(os.environ["E5_ENV"], encoding="utf-8")
    if "=" in line
)
args = dict(host=env["GG_HOST"], port=int(env["GG_PORT"]), user=env["GG_USER"])
DB, GATE = "e51_checks", "e51_gate"
gate_pw = secrets.token_hex(12)

root = psycopg.connect(password=env["GG_PASSWORD"], dbname="postgres", autocommit=True, **args)
print("version:", root.execute("SELECT version()").fetchone()[0][:120])
num = int(root.execute("SHOW server_version_num").fetchone()[0])
fork = "Greengage" in root.execute("SELECT version()").fetchone()[0]
taken = [
    label
    for label, sql, name in (
        ("database", "SELECT 1 FROM pg_database WHERE datname = %s", DB),
        ("role", "SELECT 1 FROM pg_roles WHERE rolname = %s", GATE),
    )
    if root.execute(sql, (name,)).fetchone()
]
if taken:
    root.close()
    raise SystemExit(f"refused: {' and '.join(taken)} of that name already exist(s); not touched")
made: list[str] = []
admin = gate = None  # closed before the DROPs, which a session still open in DB would block


def show(label, fn):
    try:
        print(f"--- {label}\n{fn()}")
    except Exception as error:
        print(f"--- {label}\nERROR {getattr(error, 'sqlstate', None)} {str(error).strip()[:300]}")


try:
    root.execute(
        psycopg.sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
            psycopg.sql.Identifier(GATE), psycopg.sql.Literal(gate_pw)
        )
    )
    made.append("role")
    root.execute(f"CREATE DATABASE {DB}")
    made.append("database")
    admin = psycopg.connect(password=env["GG_PASSWORD"], dbname=DB, autocommit=True, **args)
    dist = " DISTRIBUTED BY (store_id)" if fork else ""
    stmts = [
        "CREATE SCHEMA dm",
        # two levels: month ranges, then a list subpartition per store; one future month empty
        "CREATE TABLE dm.multi (date date, store_id int, revenue numeric(18,2))"
        + dist
        + (
            " PARTITION BY RANGE (date) SUBPARTITION BY LIST (store_id) "
            "SUBPARTITION TEMPLATE (SUBPARTITION s1 VALUES (1), DEFAULT SUBPARTITION other) "
            "(START (date '2026-08-01') END (date '2026-11-01') EVERY (interval '1 month'))"
            if fork
            else " PARTITION BY RANGE (date)"
        ),
        "CREATE TABLE dm.heap (date date, store_id int, revenue numeric(18,2))" + dist,
        "INSERT INTO dm.heap SELECT date '2026-09-12' - g, 1, 100 FROM generate_series(0, 90) g",
        "CREATE TABLE dm.never (date date, store_id int, revenue numeric(18,2))" + dist,
        "INSERT INTO dm.never SELECT date '2026-09-12' - g, 1, 100 FROM generate_series(0, 90) g",
        f"GRANT USAGE ON SCHEMA dm TO {GATE}",
    ]
    if not fork:
        stmts[1:2] = [
            stmts[1],
            "CREATE TABLE dm.multi_08 PARTITION OF dm.multi FOR VALUES FROM ('2026-08-01') "
            "TO ('2026-09-01') PARTITION BY LIST (store_id)",
            "CREATE TABLE dm.multi_08_s1 PARTITION OF dm.multi_08 FOR VALUES IN (1)",
            "CREATE TABLE dm.multi_08_other PARTITION OF dm.multi_08 DEFAULT",
            "CREATE TABLE dm.multi_09 PARTITION OF dm.multi FOR VALUES FROM ('2026-09-01') "
            "TO ('2026-10-01')",
            "CREATE TABLE dm.multi_10 PARTITION OF dm.multi FOR VALUES FROM ('2026-10-01') "
            "TO ('2026-11-01')",
        ]
    for s in stmts:
        admin.execute(s)
    admin.execute(
        "INSERT INTO dm.multi SELECT date '2026-09-12' - g, 1 + g % 2, 100 FROM generate_series(0, 40) g"
    )
    admin.execute("ANALYZE dm.multi")
    admin.execute("ANALYZE dm.heap")
    admin.execute(f"GRANT SELECT ON ALL TABLES IN SCHEMA dm TO {GATE}")
    if fork:
        # a leaf of the second level gets INSERT
        leaf = admin.execute(
            "SELECT c.oid::regclass::text FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
            "WHERE n.nspname='dm' AND c.relname LIKE 'multi_1_prt_2_2_prt_s1'"
        ).fetchone()
        print("leaf:", leaf)
        if leaf:
            admin.execute(f"GRANT INSERT ON {leaf[0]} TO {GATE}")
    else:
        admin.execute(f"GRANT INSERT ON dm.multi_08_s1 TO {GATE}")
    admin.execute(
        "CREATE EXTERNAL WEB TABLE dm.ext (date date, store_id int, revenue numeric(18,2)) "
        "EXECUTE 'cat /dev/null' ON MASTER FORMAT 'csv'"
        if fork and num < 120000
        else "SELECT 1"
    )
    if fork and num >= 120000:
        admin.execute(
            "CREATE EXTERNAL WEB TABLE dm.ext (date date, store_id int, revenue numeric(18,2)) "
            "EXECUTE 'cat /dev/null' ON COORDINATOR FORMAT 'csv'"
        )
    if fork:
        admin.execute(f"GRANT SELECT ON dm.ext TO {GATE}")

    gate = psycopg.connect(
        password=gate_pw,
        dbname=DB,
        user=GATE,
        autocommit=True,
        host=args["host"],
        port=args["port"],
    )
    q = gate.execute

    tree_sql = (
        "WITH RECURSIVE tree(oid, parent, depth) AS ("
        "SELECT i.inhrelid, i.inhparent, 1 FROM pg_inherits i WHERE i.inhparent = to_regclass('dm.multi') "
        "UNION ALL SELECT i.inhrelid, i.inhparent, t.depth + 1 FROM pg_inherits i JOIN tree t ON i.inhparent = t.oid) "
        "SELECT n.nspname AS schema, c.relname AS name, t.depth, c.relkind, "
        "has_table_privilege(c.oid, 'INSERT') AS insert, has_table_privilege(c.oid, 'DELETE') AS delete, "
        "has_any_column_privilege(c.oid, 'UPDATE') AS column_update, "
        "pg_has_role(current_user, c.relowner, 'USAGE') AS owns "
        "FROM tree t JOIN pg_class c ON c.oid = t.oid JOIN pg_namespace n ON n.oid = c.relnamespace "
        "ORDER BY t.depth, c.relname"
    )
    show("WITH RECURSIVE descendants as gate", lambda: "\n".join(map(str, q(tree_sql).fetchall())))
    sub_sql = (
        "SELECT c.oid AS oid, n.nspname AS schema, c.relname AS relname, "
        "has_table_privilege(current_user, c.oid, 'INSERT') AS insert, "
        "has_any_column_privilege(current_user, c.oid, 'UPDATE') AS column_update "
        "FROM (WITH RECURSIVE tree(oid) AS (SELECT i.inhrelid FROM pg_inherits i WHERE i.inhparent = "
        'to_regclass(\'"dm"."multi"\') UNION ALL SELECT i.inhrelid FROM pg_inherits i '
        "JOIN tree t ON i.inhparent = t.oid) SELECT oid FROM tree) d "
        "JOIN pg_class c ON c.oid = d.oid JOIN pg_namespace n ON n.oid = c.relnamespace "
        "ORDER BY n.nspname, c.relname"
    )
    show(
        "SELECT FROM (WITH RECURSIVE) descendants as gate",
        lambda: "\n".join(map(str, q(sub_sql).fetchall())),
    )
    show(
        "has_table_privilege(role oid, rel oid, text) as gate",
        lambda: q(
            "SELECT r.rolname, has_table_privilege(r.oid, to_regclass('dm.heap'), 'INSERT'), "
            "has_any_column_privilege(r.oid, to_regclass('dm.heap'), 'INSERT') "
            f"FROM pg_roles r WHERE r.rolname = '{GATE}'"
        ).fetchall(),
    )
    for opt in ("on", "off") if fork else ("-",):
        if fork:
            q(f"SET optimizer = {opt}")
        for rel in ("heap", "never", "multi", "ext") if fork else ("heap", "never", "multi"):

            def plan(rel=rel):
                doc = q(
                    f"EXPLAIN (VERBOSE, FORMAT JSON) SELECT date, sum(revenue) FROM dm.{rel} GROUP BY 1"
                ).fetchone()[0]
                out = []

                def walk(node, depth=0):
                    keys = {
                        k: node[k]
                        for k in (
                            "Node Type",
                            "Relation Name",
                            "Schema",
                            "Alias",
                            "Plan Rows",
                            "Senders",
                            "Receivers",
                        )
                        if k in node
                    }
                    out.append("  " * depth + json.dumps(keys))
                    for child in node.get("Plans") or ():
                        walk(child, depth + 1)

                walk(doc[0]["Plan"])
                return "\n".join(out)

            show(f"VERBOSE plan optimizer={opt} dm.{rel}", plan)
    last_op = (
        "SELECT o.objid::regclass::text AS rel, o.staactionname, o.stasubtype "
        "FROM pg_stat_last_operation o JOIN pg_class c ON c.oid = o.objid JOIN pg_namespace n "
        "ON n.oid = c.relnamespace WHERE o.classid = 'pg_class'::regclass AND n.nspname = 'dm' "
        "AND o.staactionname = 'ANALYZE' ORDER BY 1"
    )
    if fork:
        show(
            "pg_stat_last_operation ANALYZE rows as gate (after ANALYZE dm.multi, dm.heap)",
            lambda: "\n".join(map(str, q(last_op).fetchall())),
        )
        show(
            "all relations of dm",
            lambda: "\n".join(
                map(
                    str,
                    admin.execute(
                        "SELECT c.relname, c.relkind, c.reltuples FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                        "WHERE n.nspname='dm' AND c.relkind IN ('r','p','f') ORDER BY 1"
                    ).fetchall(),
                )
            ),
        )
        show(
            "row of pg_stat_last_operation by pair query as gate",
            lambda: q(
                "SELECT n.nspname, c.relname, EXISTS (SELECT 1 FROM pg_stat_last_operation o WHERE "
                "o.classid = 'pg_class'::regclass AND o.objid = c.oid AND o.staactionname = 'ANALYZE') AS analyzed "
                "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE (n.nspname, c.relname) IN (('dm', 'heap'), ('dm', 'never'), ('dm', 'multi'))"
            ).fetchall(),
        )
finally:
    for session in (gate, admin):
        if session is not None:
            session.close()
    # the database first: the role owns nothing outside it, and its grants go with it
    if "database" in made:
        root.execute(f"DROP DATABASE {DB}")
    if "role" in made:
        root.execute(f"DROP ROLE {GATE}")
    root.close()
