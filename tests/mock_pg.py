#!/usr/bin/env python3
"""Mock PostgreSQL server fixture for the orm package.

Speaks just enough of the frontend/backend protocol (3.0)
to run examples/demo end to end over real TCP: startup with
trust auth, the simple query protocol, and the extended
protocol (Parse/Bind/Describe/Execute/Sync) with text
parameters. It keeps the ferra_migrations version list as
state (so migrate up/down planning is exercised for real)
and returns canned user rows; it does not implement SQL.

Every statement the client sends is checked against the
exact expected SQL text and bound parameter values below.
The process exits 0 only if the whole expected sequence
arrived, in order, with no extras.

Usage: mock_pg.py [port]   (default 0 = ephemeral; the
chosen port is printed as "PORT <n>" on stdout)
"""

import socket
import struct
import sys

CREATE_USERS = (
    'create table if not exists "users" ("id" bigint generated always '
    'as identity primary key, "name" text not null, "age" bigint, '
    '"active" boolean not null default true)'
)
ENSURE_VERSION_TABLE = (
    'create table if not exists "ferra_migrations" ("version" bigint '
    'primary key, "name" text not null, "applied_at" timestamptz not '
    'null default now())'
)
APPLIED_VERSIONS = (
    'select "version" from "ferra_migrations" order by "version" asc'
)
RECORD_MIGRATION = (
    'insert into "ferra_migrations" ("version", "name") values ($1, $2)'
)
DELETE_MIGRATION = 'delete from "ferra_migrations" where "version" = $1'
CREATE_INDEX = (
    'create index if not exists "users_name_idx" on "users" ("name")'
)
DROP_INDEX = 'drop index if exists "users_name_idx"'
DROP_USERS = 'drop table if exists "users"'
INSERT_USER = (
    'insert into "users" ("name", "age", "active") '
    'values ($1, $2, $3) returning "id"'
)
SELECT_USERS = (
    'select "id", "name", "age", "active" from "users" '
    'where "age" >= $1 order by "id" asc'
)
COUNT_USERS = 'select count(*) from "users" where "active" = $1'
UPDATE_USER = 'update "users" set "name" = $1 where "id" = $2'
DELETE_USER = 'delete from "users" where "id" = $1'

# (kind, sql, params) in the exact order the demo must send
# them. kind is "simple" or "extended"; params is a tuple of
# text values (None for NULL) for extended statements.
EXPECTED = [
    # migrate up: ensure + read (none applied), then each
    # migration in its own transaction.
    ("simple", ENSURE_VERSION_TABLE, ()),
    ("simple", APPLIED_VERSIONS, ()),
    ("simple", "begin", ()),
    ("simple", CREATE_USERS, ()),
    ("extended", RECORD_MIGRATION, ("1", "create_users")),
    ("simple", "commit", ()),
    ("simple", "begin", ()),
    ("simple", CREATE_INDEX, ()),
    ("extended", RECORD_MIGRATION, ("2", "index_users_name")),
    ("simple", "commit", ()),
    # migrate up again: already up to date.
    ("simple", ENSURE_VERSION_TABLE, ()),
    ("simple", APPLIED_VERSIONS, ()),
    # inserts with returning id.
    ("extended", INSERT_USER, ("alice", "30", "true")),
    ("extended", INSERT_USER, ("bob", "25", "true")),
    # select / count / update / delete.
    ("extended", SELECT_USERS, ("18",)),
    ("extended", COUNT_USERS, ("true",)),
    ("extended", UPDATE_USER, ("alice2", "7")),
    ("extended", DELETE_USER, ("8",)),
    # migrate down to 1, then to 0.
    ("simple", ENSURE_VERSION_TABLE, ()),
    ("simple", APPLIED_VERSIONS, ()),
    ("simple", "begin", ()),
    ("simple", DROP_INDEX, ()),
    ("extended", DELETE_MIGRATION, ("2",)),
    ("simple", "commit", ()),
    ("simple", ENSURE_VERSION_TABLE, ()),
    ("simple", APPLIED_VERSIONS, ()),
    ("simple", "begin", ()),
    ("simple", DROP_USERS, ()),
    ("extended", DELETE_MIGRATION, ("1",)),
    ("simple", "commit", ()),
]

USER_ROWS = [("7", "alice", "30", "t"), ("8", "bob", "25", "t")]
USER_COLS = [("id", 20), ("name", 25), ("age", 20), ("active", 16)]


def msg(kind, body):
    return kind + struct.pack("!I", len(body) + 4) + body


def cstr(text):
    return text.encode() + b"\x00"


def row_description(cols):
    body = struct.pack("!H", len(cols))
    for name, oid in cols:
        body += cstr(name)
        body += struct.pack("!IhIhih", 16384, 1, oid, -1, -1, 0)
    return msg(b"T", body)


def data_row(values):
    body = struct.pack("!H", len(values))
    for value in values:
        if value is None:
            body += struct.pack("!i", -1)
        else:
            raw = value.encode()
            body += struct.pack("!I", len(raw)) + raw
    return msg(b"D", body)


def command_complete(tag):
    return msg(b"C", cstr(tag))


def ready(status=b"I"):
    return msg(b"Z", status)


class Mock:
    def __init__(self, conn):
        self.conn = conn
        self.buf = b""
        self.applied = []
        self.next_id = 7
        self.seen = []
        self.failures = []

    def read_exact(self, count):
        while len(self.buf) < count:
            chunk = self.conn.recv(65536)
            if not chunk:
                raise EOFError("client closed connection")
            self.buf += chunk
        out, self.buf = self.buf[:count], self.buf[count:]
        return out

    def read_startup(self):
        header = self.read_exact(8)
        length, code = struct.unpack("!II", header)
        body = self.read_exact(length - 8)
        assert code == 196608, f"bad protocol code {code}"
        assert b"user\x00" in body, "startup has no user"
        out = msg(b"R", struct.pack("!I", 0))  # AuthenticationOk
        out += msg(b"S", cstr("server_version") + cstr("16.0-mock"))
        out += msg(b"S", cstr("client_encoding") + cstr("UTF8"))
        out += msg(b"K", struct.pack("!II", 4242, 12345))
        out += ready()
        self.conn.sendall(out)

    def check(self, kind, sql, params):
        self.seen.append((kind, sql, params))

    def simple_query(self, sql):
        self.check("simple", sql, ())
        if sql == ENSURE_VERSION_TABLE:
            out = command_complete("CREATE TABLE") + ready()
        elif sql == APPLIED_VERSIONS:
            out = row_description([("version", 20)])
            for version in sorted(self.applied):
                out += data_row([str(version)])
            out += command_complete(f"SELECT {len(self.applied)}") + ready()
        elif sql == "begin":
            out = command_complete("BEGIN") + ready(b"T")
        elif sql == "commit":
            out = command_complete("COMMIT") + ready()
        elif sql == "rollback":
            out = command_complete("ROLLBACK") + ready()
        elif sql == CREATE_USERS:
            out = command_complete("CREATE TABLE") + ready(b"T")
        elif sql == CREATE_INDEX:
            out = command_complete("CREATE INDEX") + ready(b"T")
        elif sql == DROP_INDEX:
            out = command_complete("DROP INDEX") + ready(b"T")
        elif sql == DROP_USERS:
            out = command_complete("DROP TABLE") + ready(b"T")
        else:
            self.failures.append(f"unexpected simple query: {sql!r}")
            out = command_complete("OK") + ready()
        self.conn.sendall(out)

    def extended(self, sql, param_oids, params):
        self.check("extended", sql, tuple(params))
        out = msg(b"1", b"") + msg(b"2", b"")  # Parse/BindComplete
        if sql == RECORD_MIGRATION:
            self.applied.append(int(params[0]))
            out += msg(b"n", b"") + command_complete("INSERT 0 1")
        elif sql == DELETE_MIGRATION:
            self.applied.remove(int(params[0]))
            out += msg(b"n", b"") + command_complete("DELETE 1")
        elif sql == INSERT_USER:
            if param_oids != [25, 20, 16]:
                self.failures.append(
                    f"insert param oids {param_oids}, want [25, 20, 16]"
                )
            out += row_description([("id", 20)])
            out += data_row([str(self.next_id)])
            self.next_id += 1
            out += command_complete("INSERT 0 1")
        elif sql == SELECT_USERS:
            out += row_description(USER_COLS)
            for row in USER_ROWS:
                out += data_row(list(row))
            out += command_complete("SELECT 2")
        elif sql == COUNT_USERS:
            out += row_description([("count", 20)])
            out += data_row(["2"])
            out += command_complete("SELECT 1")
        elif sql == UPDATE_USER:
            out += msg(b"n", b"") + command_complete("UPDATE 1")
        elif sql == DELETE_USER:
            out += msg(b"n", b"") + command_complete("DELETE 1")
        else:
            self.failures.append(f"unexpected extended query: {sql!r}")
            out += msg(b"n", b"") + command_complete("OK")
        out += ready()
        self.conn.sendall(out)

    def run(self):
        self.read_startup()
        pending_sql = None
        pending_oids = []
        pending_params = []
        while True:
            kind = self.read_exact(1)
            length = struct.unpack("!I", self.read_exact(4))[0]
            body = self.read_exact(length - 4)
            if kind == b"X":  # Terminate
                return
            if kind == b"Q":
                self.simple_query(body.rstrip(b"\x00").decode())
            elif kind == b"P":  # Parse
                parts = body.split(b"\x00")
                pending_sql = parts[1].decode()
                rest = body[len(parts[0]) + len(parts[1]) + 2:]
                count = struct.unpack("!H", rest[:2])[0]
                pending_oids = list(
                    struct.unpack("!" + "I" * count, rest[2:2 + 4 * count])
                )
            elif kind == b"B":  # Bind
                pos = 0
                for _ in range(2):  # portal, statement names
                    pos = body.index(b"\x00", pos) + 1
                nformats = struct.unpack("!H", body[pos:pos + 2])[0]
                pos += 2 + 2 * nformats
                nparams = struct.unpack("!H", body[pos:pos + 2])[0]
                pos += 2
                pending_params = []
                for _ in range(nparams):
                    plen = struct.unpack("!i", body[pos:pos + 4])[0]
                    pos += 4
                    if plen < 0:
                        pending_params.append(None)
                    else:
                        pending_params.append(
                            body[pos:pos + plen].decode()
                        )
                        pos += plen
            elif kind == b"D":  # Describe: answered at Execute
                pass
            elif kind == b"E":  # Execute
                self.extended(pending_sql, pending_oids, pending_params)
            elif kind == b"S":  # Sync: ReadyForQuery already sent
                pass
            else:
                self.failures.append(f"unexpected message type {kind!r}")
                return


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 0
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", port))
    server.listen(1)
    print(f"PORT {server.getsockname()[1]}", flush=True)
    conn, _ = server.accept()
    mock = Mock(conn)
    try:
        mock.run()
    except (EOFError, ConnectionResetError) as exc:
        mock.failures.append(str(exc))
    conn.close()
    server.close()

    failures = list(mock.failures)
    if mock.seen != EXPECTED:
        failures.append(
            f"statement sequence mismatch: got {len(mock.seen)} "
            f"statements, want {len(EXPECTED)}"
        )
        for i, (got, want) in enumerate(zip(mock.seen, EXPECTED)):
            if got != want:
                failures.append(f"  [{i}] got  {got}")
                failures.append(f"  [{i}] want {want}")
                break
        if len(mock.seen) > len(EXPECTED):
            failures.append(f"  extra: {mock.seen[len(EXPECTED):]}")
    if mock.applied != []:
        failures.append(f"applied versions left over: {mock.applied}")
    if failures:
        for failure in failures:
            print(f"MOCK FAIL: {failure}")
        return 1
    print(
        f"MOCK PASS: {len(EXPECTED)} statements matched exact SQL "
        "and parameters"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
