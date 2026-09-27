#!/usr/bin/env bash
set -euo pipefail

project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
install_bin="${PREFIX:-${HOME}/.local}/bin"
skill_dir="${AGENTS_SKILLS_DIR:-${HOME}/.agents/skills}"

missing=()
for program in python3 sway swaymsg grim wtype wayvnc vncviewer; do
  command -v "$program" >/dev/null 2>&1 || missing+=("$program")
done

if ((${#missing[@]})); then
  if command -v pacman >/dev/null 2>&1 && [[ -t 0 && -t 1 ]]; then
    printf 'Installing desktop dependencies (missing: %s)\n' "${missing[*]}"
    sudo pacman -S --needed python sway grim wtype wayvnc tigervnc
  else
    printf 'Missing programs: %s\n' "${missing[*]}" >&2
    printf 'Install Sway, grim, wtype, WayVNC, TigerVNC, and Python 3, then rerun ./install.sh.\n' >&2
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
skill_target="$skill_dir/bowser-computer-use"
check_target "$cli_target" "$cli_source"
check_target "$skill_target" "$skill_source"

mkdir -p -- "$install_bin" "$skill_dir"
if [[ ! -L $cli_target ]]; then
  ln -s -- "$cli_source" "$cli_target"
fi
if [[ ! -L $skill_target ]]; then
  ln -s -- "$skill_source" "$skill_target"
fi

printf 'Installed %s and %s\n' "$cli_target" "$skill_target"
case ":${PATH}:" in
  *":${install_bin}:"*) ;;
  *) printf 'Add %s to PATH to run bowser-computer globally.\n' "$install_bin" ;;
esac
