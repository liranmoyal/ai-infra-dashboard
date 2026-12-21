#!/usr/bin/env bash
# Run the offline self-test of every Python script in the add-ons chart (bot, simulators). No network, no cluster.
set -euo pipefail
cd "$(dirname "$0")/.."
n=0
while IFS= read -r f; do
  python3 -I "$f" --self-test >/dev/null || { echo "self-test failed: $f" >&2; exit 1; }
  n=$((n + 1))
done < <(grep -rl --include='*.py' -e '--self-test' charts/ai-platform-addons/files)
echo "example self-tests pass: $n"
