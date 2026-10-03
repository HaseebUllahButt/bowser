#!/usr/bin/env bash
set -euo pipefail

root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
test_dir="$(mktemp -d)"
trap 'rm -rf -- "$test_dir"' EXIT

bash -n "$root/install.sh" "$root/update.sh" "$root/bin/bowser-computer" "$root/bin/bowser"
python3 -m compileall -q "$root/computer"
python3 -m unittest discover -s "$root/tests" -p 'test_*.py'

export PREFIX="$test_dir/prefix" AGENTS_SKILLS_DIR="$test_dir/skills" CLAUDE_SKILLS_DIR="$test_dir/claude-skills"
"$root/install.sh" >/dev/null
[[ $(readlink -- "$test_dir/prefix/bin/bowser-computer") == "$root/bin/bowser-computer" ]]
[[ $(readlink -- "$test_dir/prefix/bin/bowser") == "$root/bin/bowser" ]]
[[ $(readlink -- "$test_dir/skills/bowser-computer-use") == "$root/skills/bowser-computer-use" ]]
[[ $(readlink -- "$test_dir/claude-skills/bowser-computer-use") == "$root/skills/bowser-computer-use" ]]
"$root/install.sh" >/dev/null
"$test_dir/prefix/bin/bowser-computer" doctor | jq -e '.ok' >/dev/null
"$test_dir/prefix/bin/bowser" doctor | jq -e '.ok' >/dev/null

printf 'Bowser Computer tests passed.\n'
