#!/bin/bash
# Opens a visible Terminal window with an interactive Claude Code session that runs the analyst prompt (the default `analyst_command`; replace it if the user prefers another app).
set -euo pipefail

if [ $# -lt 2 ]; then
  echo "usage: open-analyst.sh <workdir> <prompt_file> [claude_binary]" >&2
  exit 2
fi
workdir="$1"
prompt_file="$2"
claude_bin="${3:-claude}"
[ -d "$workdir" ] || { echo "workdir not found: $workdir" >&2; exit 1; }
[ -f "$prompt_file" ] || { echo "prompt file not found: $prompt_file" >&2; exit 1; }

launcher="$(dirname "$prompt_file")/analyst.command"
{
  echo '#!/bin/bash'
  printf 'cd %q\n' "$workdir"
  printf 'exec %q "$(cat %q)"\n' "$claude_bin" "$prompt_file"
} > "$launcher"
chmod +x "$launcher"
open -g -a Terminal "$launcher"
echo "opened $launcher"
