#!/bin/sh
# Mock gate: run examples/demo against tests/mock_pg.py
# over real TCP and check both the demo output and the
# mock's exact SQL/parameter assertions.
#
#   FERRA=/path/to/ferra tests/run_mock_gate.sh
#
# FERRA defaults to `ferra` on PATH.
set -eu
cd "$(dirname "$0")/.."
FERRA="${FERRA:-ferra}"

"$FERRA" test
(cd examples/demo && "$FERRA" build)

python3 tests/mock_pg.py 0 > /tmp/orm-mock-gate.log 2>&1 &
mock_pid=$!
# Wait for the PORT line.
port=""
i=0
while [ $i -lt 50 ]; do
    if [ -s /tmp/orm-mock-gate.log ]; then
        port=$(sed -n 's/^PORT //p' /tmp/orm-mock-gate.log | head -1)
        [ -n "$port" ] && break
    fi
    i=$((i + 1))
    sleep 0.1
done
if [ -z "$port" ]; then
    echo "mock server did not start" >&2
    cat /tmp/orm-mock-gate.log >&2
    exit 1
fi

set +e
output=$(./examples/demo/target/orm-demo 127.0.0.1 "$port" alice secret app)
demo_status=$?
wait $mock_pid
mock_status=$?
set -e

echo "$output"
cat /tmp/orm-mock-gate.log

expected='connected: server_version=16.0-mock
migrate up: 2 applied
migrate up again: 0 applied
inserted alice id=7
inserted bob id=8
user id=7 name=alice age=30 active=true
user id=8 name=bob age=25 active=true
active users: 2
updated rows: 1
deleted rows: 1
migrate down to 1: 1 rolled back
migrate down to 0: 1 rolled back
done'
if [ "$demo_status" -ne 0 ]; then
    echo "GATE FAIL: demo exited $demo_status" >&2
    exit 1
fi
if [ "$output" != "$expected" ]; then
    echo "GATE FAIL: demo output mismatch" >&2
    exit 1
fi
if [ "$mock_status" -ne 0 ]; then
    echo "GATE FAIL: mock assertions failed" >&2
    exit 1
fi
echo "GATE PASS"
