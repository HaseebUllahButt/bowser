#!/usr/bin/env bash
set -euo pipefail

# Parse the whole function before pulling: Git may replace this script on disk.
main() {
  local project_dir local_only=false upstream
  project_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
  case "${1:-}" in
    --local) local_only=true; shift ;;
    -h|--help) printf 'Usage: bowser update [--local]\nPull a fast-forward update and rerun setup. --local installs the current checkout without pulling.\n'; return ;;
    '') ;;
    *) printf 'Unknown update option: %s\n' "$1" >&2; return 2 ;;
  esac
  if (($#)); then
    printf 'Usage: bowser update [--local]\n' >&2
    return 2
  fi
  if [[ $local_only == false ]]; then
    if ! command -v git >/dev/null 2>&1; then
      printf 'Install Git to pull updates, or use bowser update --local.\n' >&2
      return 1
    fi
    if [[ -n $(git -C "$project_dir" status --porcelain) ]]; then
      printf 'Your Bowser checkout has local changes. Commit or stash them before updating, or use bowser update --local to install them as-is.\n' >&2
      return 1
    fi
    if ! upstream=$(git -C "$project_dir" rev-parse --abbrev-ref --symbolic-full-name '@{upstream}' 2>/dev/null); then
      printf 'This checkout has no upstream branch. Set its Git upstream, or pull manually and run bowser update --local.\n' >&2
      return 1
    fi
    printf 'Updating Bowser from %s...\n' "$upstream"
    git -C "$project_dir" -c rebase.autoStash=false -c merge.autoStash=false pull --ff-only --no-rebase
  fi
  "$project_dir/install.sh"
  "$project_dir/bin/bowser-computer" doctor | python3 -c 'import json,sys; result=json.load(sys.stdin); print(json.dumps(result)); sys.exit(not result.get("ok", False))'
  printf 'Bowser updated. Configuration, API keys, profiles, and open apps are preserved.\n'
  if "$project_dir/bin/bowser-computer" status 2>/dev/null | python3 -c 'import json,sys; sys.exit(not json.load(sys.stdin).get("running", False))'; then
    printf 'A desktop session is still running with its loaded code. When finished, run bowser stop; the next start or web call will use the update.\n'
  fi
}

main "$@"
