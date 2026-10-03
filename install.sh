#!/usr/bin/env bash
set -euo pipefail

project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
install_bin="${PREFIX:-${HOME}/.local}/bin"
skill_dir="${AGENTS_SKILLS_DIR:-${HOME}/.agents/skills}"
claude_dir="${CLAUDE_CONFIG_DIR:-${HOME}/.claude}"
claude_skill_dir="${CLAUDE_SKILLS_DIR:-${claude_dir}/skills}"

missing=()
for program in python3 sway grim wtype wayvnc vncviewer setpriv; do
  command -v "$program" >/dev/null 2>&1 || missing+=("$program")
done

if ((${#missing[@]})); then
  if command -v pacman >/dev/null 2>&1 && [[ -t 0 && -t 1 ]]; then
    printf 'Installing desktop dependencies (missing: %s)\n' "${missing[*]}"
    sudo pacman -S --needed python sway grim wtype wayvnc tigervnc util-linux
  else
    printf 'Missing programs: %s\n' "${missing[*]}" >&2
    printf 'Install Sway, grim, wtype, WayVNC, TigerVNC, util-linux (setpriv), and Python 3, then rerun ./install.sh.\n' >&2
    exit 1
  fi
fi

check_target() {
  local target=$1 source=$2
  if [[ -e $target || -L $target ]]; then
    if [[ ! -L $target || $(readlink -- "$target") != "$source" ]]; then
      printf 'Refusing to replace existing path: %s\n' "$target" >&2
      exit 1
    fi
  fi
}

cli_source="$project_dir/bin/bowser-computer"
skill_source="$project_dir/skills/bowser-computer-use"
cli_target="$install_bin/bowser-computer"
short_source="$project_dir/bin/bowser"
short_target="$install_bin/bowser"
skill_target="$skill_dir/bowser-computer-use"
targets=("$skill_target")
# Claude Code reads skills from its own config directory; link there when it is installed.
if [[ -n ${CLAUDE_SKILLS_DIR:-} || -d $claude_dir ]]; then
  targets+=("$claude_skill_dir/bowser-computer-use")
fi
check_target "$cli_target" "$cli_source"
check_target "$short_target" "$short_source"
for target in "${targets[@]}"; do
  check_target "$target" "$skill_source"
done

mkdir -p -- "$install_bin"
if [[ ! -L $cli_target ]]; then
  ln -s -- "$cli_source" "$cli_target"
fi
if [[ ! -L $short_target ]]; then
  ln -s -- "$short_source" "$short_target"
fi
for target in "${targets[@]}"; do
  mkdir -p -- "$(dirname -- "$target")"
  if [[ ! -L $target ]]; then
    ln -s -- "$skill_source" "$target"
  fi
done

printf 'Installed %s, %s, and the skill in %s\n' "$short_target" "$cli_target" "${targets[*]}"
for program in npx; do
  command -v "$program" >/dev/null 2>&1 || printf 'Optional: install %s for bowser-computer playwright-mcp.\n' "$program"
done
case ":${PATH}:" in
  *":${install_bin}:"*) ;;
  *) printf 'Add %s to PATH to run bowser-computer globally.\n' "$install_bin" ;;
esac
