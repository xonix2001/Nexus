#!/usr/bin/env bash
# Run with Python dependencies installed in the currently active environment.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p build
export PYTHONDONTWRITEBYTECODE=1
(cd relay && go vet ./... && go test -race ./... && go build -trimpath -o ../build/nexus-relay .)
python3 relay/test_multi.py "$PWD/build/nexus-relay"
python3 tools/smoke.py
for test in agent/test_*.py; do python3 "$test"; done
if [[ "${1:-}" == --ui ]]; then
    python3 design/test_desktop.py
    python3 design/test_queue.py
    python3 design/test_workspace.py
fi
