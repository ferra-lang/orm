# orm — object-relational mapping for Ferra over `pg`

Version 0.1.0. A small ORM in pure Ferra on top of the
pure-Ferra PostgreSQL client `pg`
(`ferra-lang/packages/pg`, a path dependency in
`ferra.toml`). It provides table mapping, a parameterized
query builder, row-to-struct mapping helpers, and
migrations with a version table.

## Design rules

- **Values are never interpolated into SQL.** Every value
  in a where/set/values/limit clause is bound as a `$n`
  parameter and sent through the extended protocol
  (`pg::query_params`) with an explicit type OID (int8,
  float8, bool, text, or NULL). A value such as
  `x'; drop table users; --` travels as parameter data
  only; this is unit-tested.
- **Identifiers are validated, then quoted.** Table and
  column names cannot be bound parameters in PostgreSQL,
  so they must match `[A-Za-z_][A-Za-z0-9_]*` (max 63
  bytes) and are always emitted double-quoted. Anything
  else is an error before SQL is generated.
- **Operators are whitelisted**: `=`, `<>`, `!=` (emitted
  as `<>`), `<`, `<=`, `>`, `>=`, `like`, `ilike`.
- **No raw-SQL fragment API** in the builder. The escape
  hatch is calling `pg::query_params` directly with your
  own SQL and bound parameters.
- **Full-table update/delete is opt-in**: `update_sql` /
  `delete_sql` refuse to generate a statement with no
  where clause unless `update_allow_all` /
  `delete_allow_all` was called.
- **API shape follows `pg`**: builders are mutated through
  `&mut` free functions (Ferra has no derive macros and
  structs cannot be `Result` payloads), result sets and
  errors travel as out-parameters, and column/migration
  lists are parallel `Vec` columns (`Vec<struct>` is
  unsupported).

## Table mapping

```ferra
let mut users = orm::new_table("users");
orm::table_add_column(&mut users, "id",
    "bigint generated always as identity")?;
orm::table_set_pk(&mut users, "id")?;
orm::table_add_column(&mut users, "name", "text")?;
orm::table_column_not_null(&mut users, "name")?;
orm::table_add_column(&mut users, "age", "bigint")?;
orm::table_add_column(&mut users, "active", "boolean")?;
orm::table_column_not_null(&mut users, "active")?;
orm::table_column_default(&mut users, "active", "true")?;

orm::create_table_sql(&users)?;
// create table if not exists "users" ("id" bigint generated
// always as identity primary key, "name" text not null,
// "age" bigint, "active" boolean not null default true)
```

Column SQL types and defaults are developer-written DDL
fragments restricted to a conservative charset (lowercase
letters, digits, space, parentheses, comma, dot,
underscore) — enough for `varchar(255)`,
`timestamp with time zone`, `now()`, but quotes and
semicolons are rejected so a fragment cannot break out of
the DDL statement. `exec_create_table` / `exec_drop_table`
run the DDL; `check_table_columns` verifies a result set
still contains every mapped column (schema-drift check).

## Query builder

```ferra
let mut query = orm::select_from("users");
orm::select_column(&mut query, "id")?;
orm::select_column(&mut query, "name")?;
orm::select_where_int(&mut query, "age", ">=", 18i64)?;
orm::select_where_eq_text(&mut query, "name", "alice")?;
orm::select_order_by(&mut query, "id", true)?;   // desc
orm::select_limit(&mut query, 10i64)?;
orm::select_offset(&mut query, 20i64)?;
orm::select_sql(&query)?;
// select "id", "name" from "users"
//   where "age" >= $1 and "name" = $2
//   order by "id" desc limit $3 offset $4
```

Also: `select_count_from` (`select count(*)`), where
variants for int/float/bool/text, `where_null` /
`where_not_null`, `where_in_int` / `where_in_text`
(empty list is an error), and the same where family on
update and delete. Placeholders are numbered in the order
clauses are added, so adding a where clause before a set
clause still produces correct SQL. Limit/offset are bound
parameters too.

Insert with a generated key:

```ferra
let mut insert = orm::insert_into("users");
orm::insert_text(&mut insert, "name", "alice")?;
orm::insert_int(&mut insert, "age", 30i64)?;
orm::insert_returning(&mut insert, "id")?;
let id = orm::exec_insert_id(&mut client, &insert, &mut err)?;
```

Executors: `exec_select`, `exec_count`, `exec_insert`,
`exec_insert_id`, `exec_update`, `exec_delete` (the last
three return rows affected from the command tag). On a
server error the returned `Err` string is the formatted
`pg::PgError`, which is also preserved in the `err`
out-parameter. Connecting is the `pg` sequence
(resolve → connect → `pg::startup`); see
`examples/demo/src/main.fer`.

## Row mapping

Cells are read by column name, so column order does not
matter and NULL is never silently read as `""`:

```ferra
fn user_from_row(result: &pg::ResultSet, row: i32,
                 user: &mut User) -> Result<(), String> {
    user.id = orm::row_int(&*result, row, "id")?;
    user.name = orm::row_text(&*result, row, "name")?;
    user.age = orm::row_int_or(&*result, row, "age", 0i64)?;
    user.active = orm::row_bool(&*result, row, "active")?;
    return Ok(());
}
```

`row_int` / `row_float` / `row_bool` / `row_text` error on
NULL or an unknown column; `row_int_or` / `row_text_or`
take a fallback for nullable columns; `row_is_null`
checks explicitly.

## Migrations

```ferra
let mut migrations = orm::new_migrations();
orm::add_migration(&mut migrations, 1i64, "create_users",
    &orm::create_table_sql(&users)?,
    "drop table if exists \"users\"")?;
orm::add_migration(&mut migrations, 2i64, "index_users_name",
    "create index if not exists \"users_name_idx\" on \"users\" (\"name\")",
    "drop index if exists \"users_name_idx\"")?;

let applied = orm::migrate_up(&mut client, &migrations, &mut err)?;
let rolled = orm::migrate_down(&mut client, &migrations, 1i64, &mut err)?;
```

- Versions are positive and must be added in strictly
  ascending order. Applied versions live in
  `ferra_migrations` (`version bigint primary key`,
  `name text not null`,
  `applied_at timestamptz not null default now()`),
  created on first use.
- Each migration runs in its own transaction together with
  its version-table insert/delete: it applies completely
  or not at all, and a failure rolls that migration back
  and stops (earlier migrations stay applied). Up/down
  scripts are developer-written SQL run through the simple
  query protocol, so a script may contain several
  statements; it must not contain its own BEGIN/COMMIT.
- `migrate_down(target)` rolls back applied versions
  greater than `target`, newest first; target `0` rolls
  back everything.
- Planning is pure and separately testable: `plan_up` /
  `plan_down` take the applied-version list and return the
  versions to apply/roll back. An applied version that is
  not in the set, or an unknown target, is an error rather
  than a guess.

## Demo

`examples/demo` is a separate small package depending on
`orm` (and `pg`) by path:

```console
$ ferra build            # in examples/demo
$ ./target/orm-demo      # offline: prints generated SQL
$ ./target/orm-demo 127.0.0.1 5432 alice secret app
                         # live: migrate up, insert, select,
                         # count, update, delete, migrate down
```

## Verification status

There is **no real PostgreSQL server on the development
host** (no `postgres`/`psql`/`docker` on PATH, no
`/usr/lib/postgresql`), and the underlying `pg` package is
itself mock-tested only — so this package has **not** been
verified against a live PostgreSQL. What has been
verified, with Ferra 4.9.0:

- `ferra test` in this package: 22 unit tests. SQL
  generation is asserted with exact expected SQL strings
  (create/drop table, select with where/order/limit/offset,
  count, IN lists, insert … returning, update, delete,
  migration/version-table SQL), bound parameter values and
  type OIDs are checked, an injection-shaped value is
  shown to stay a parameter, identifier/operator/DDL
  validation and the no-where guards are covered, the
  migration planners are tested (up, down, unknown
  applied/target), and row mapping is tested against a
  result set built through the `pg` backend parsers.
- `tests/run_mock_gate.sh`: builds the demo and runs it
  over real TCP against `tests/mock_pg.py`, a mock
  PostgreSQL server fixture (trust auth, simple + extended
  protocol, stateful `ferra_migrations` version list,
  canned user rows). The mock asserts the exact SQL text
  and bound parameters of all 30 statements the demo sends
  (migrate up ×2 including the no-op second run, two
  inserts returning ids, select, count, update, delete,
  migrate down to 1, migrate down to 0, with BEGIN/COMMIT
  around each migration), and the script asserts the
  demo's exact output.

Still unverified until run against a real server:
everything that depends on PostgreSQL itself — identity
column generation, `returning`, limit/offset as bound
parameters, command-tag row counts, transaction behaviour
on a failing migration script, SCRAM/MD5 authentication
through `pg`, and type coercion of bound parameters
(e.g. text parameter against a `bigint` column). The
first live check should be the demo command above against
a local PostgreSQL.

## Not in scope (0.1.0)

Relations/joins, eager loading, identity map / change
tracking, connection pooling, upsert (`on conflict`),
batch insert, schema introspection, generating migrations
from table diffs, and non-PostgreSQL backends. Column
types beyond int/float/bool/text/NULL (uuid, timestamp,
json, bytea) go through `pg` directly for now.
