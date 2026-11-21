# A probe script kept as it ran on the stands.
"""E5-1c live probe: the plan of a recursive CTE over a table. Usage:
E5_ENV=<envfile> python -I e51c_recursive_plan.py

Builds database e51c_probe (refused when it exists; dropped at the end only if this run made it),
a table of 600 edges, analysed, and prints the tree of `EXPLAIN (VERBOSE, FORMAT JSON)` of a
recursive walk over it — node type, relation, `Parent Relationship`, `Plan Rows` — under ORCA and
under the planner on a fork, under the planner on vanilla. Prints no secret.
"""

import json
import os

import psycopg

with open(os.environ["E5_ENV"], encoding="utf-8") as lines:
    env = dict(line.strip().split("=", 1) for line in lines if "=" in line)
args = dict(host=env["GG_HOST"], port=int(env["GG_PORT"]), user=env["GG_USER"])
DB = "e51c_probe"

root = psycopg.connect(password=env["GG_PASSWORD"], dbname="postgres", autocommit=True, **args)
banner = root.execute("SELECT version()").fetchone()[0]
print("version:", banner[:120])
fork = "Greengage" in banner or "Greenplum" in banner
if root.execute("SELECT 1 FROM pg_database WHERE datname = %s", (DB,)).fetchone():
    root.close()
    raise SystemExit(f"refused: database {DB} exists; not touched")
made = False
admin = None
try:
    root.execute(f"CREATE DATABASE {DB}")
    made = True
    admin = psycopg.connect(password=env["GG_PASSWORD"], dbname=DB, autocommit=True, **args)
    dist = " DISTRIBUTED BY (src)" if fork else ""
    admin.execute("CREATE SCHEMA dm")
    admin.execute("CREATE TABLE dm.edges (src int, dst int)" + dist)
    admin.execute(
        "INSERT INTO dm.edges SELECT g, CASE WHEN g < 2 THEN g + 1 ELSE 1000 + g END "
        "FROM generate_series(0, 599) g"
    )
    admin.execute("ANALYZE dm.edges")
    query = (
        "WITH RECURSIVE walk(node) AS (SELECT dst FROM dm.edges WHERE src = 0 "
        "UNION ALL SELECT e.dst FROM dm.edges e JOIN walk w ON e.src = w.node) "
        "SELECT count(*) FROM walk"
    )
    print("rows walked:", admin.execute(query).fetchone()[0])

    def walk(node, out, depth=0):
        keys = {
            k: node[k]
            for k in (
                "Node Type",
                "Parent Relationship",
                "Relation Name",
                "Schema",
                "Plan Rows",
                "Subplan Name",
                "CTE Name",
            )
            if k in node
        }
        out.append("  " * depth + json.dumps(keys))
        for child in node.get("Plans") or ():
            walk(child, out, depth + 1)

    for optimizer in ("on", "off") if fork else ("-",):
        if fork:
            admin.execute(f"SET optimizer = {optimizer}")
            if optimizer == "on":
                admin.execute("SET optimizer_trace_fallback = on")
        out = []
        doc = admin.execute(f"EXPLAIN (VERBOSE, FORMAT JSON) {query}").fetchone()[0]
        walk(doc[0]["Plan"], out)
        settings = doc[0].get("Settings") or {}
        print(f"--- optimizer={optimizer} settings={json.dumps(settings)}")
        print("\n".join(out))
finally:
    if admin is not None:
        admin.close()
    if made:
        root.execute(f"DROP DATABASE {DB}")
    root.close()
