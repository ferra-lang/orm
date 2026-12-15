# Ferra ORM

A small, explicit object-relational mapping library for [Ferra](https://github.com/ferra-lang/ferra), built on the Ferra [`pg`](https://github.com/ferra-lang/pg) PostgreSQL client.

Ferra ORM focuses on safe SQL construction, predictable data mapping, and versioned migrations without hiding the underlying database model.

## Features

- Table definitions and PostgreSQL DDL generation.
- Parameterized select, insert, update, and delete builders.
- Typed row mapping helpers.
- Ordered, transactional migrations.
- Identifier and operator validation.
- Protection against accidental full-table updates and deletes.

## Safety model

Values are sent as PostgreSQL parameters rather than interpolated into SQL. Identifiers are validated and quoted, operators are selected from a fixed allowlist, and update/delete builders require explicit opt-in when no `where` clause is present.

For application-specific SQL outside the builder's scope, use `pg::query_params` with bound parameters.

## Example

```ferra
let mut query = orm::select_from("users");
orm::select_column(&mut query, "id")?;
orm::select_column(&mut query, "name")?;
orm::select_where_int(&mut query, "age", ">=", 18i64)?;
orm::select_order_by(&mut query, "id", true)?;
orm::select_limit(&mut query, 10i64)?;

let sql = orm::select_sql(&query)?;
```

Generated values are represented by `$n` placeholders and executed through PostgreSQL's extended query protocol.

## Migrations

```ferra
let mut migrations = orm::new_migrations();
orm::add_migration(
    &mut migrations,
    1i64,
    "create_users",
    "create table users (id bigint primary key)",
    "drop table users",
)?;

let applied = orm::migrate_up(&mut client, &migrations, &mut err)?;
```

Each migration runs in its own transaction and is recorded in `ferra_migrations`.

## Build and test

```sh
ferra build
ferra test
```

The repository also includes a protocol-level PostgreSQL mock gate:

```sh
sh tests/run_mock_gate.sh
```

The mock gate validates generated SQL, bound values, migration ordering, and transaction flow. Live PostgreSQL integration remains a separate environment-level verification step.

## Scope

Version 0.1 focuses on PostgreSQL and explicit query construction. Relations, eager loading, change tracking, connection pooling, schema-diff generation, and non-PostgreSQL backends are outside the current scope.

## License

See [LICENSE](LICENSE).
