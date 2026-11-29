#!/bin/sh
# Install the multi-review skill for Claude Code without the plugin system: link this checkout's skill folder into
# ~/.claude/skills (or $CLAUDE_CONFIG_DIR/skills). Run it again after moving the checkout. To uninstall, remove the link.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
dest="${CLAUDE_CONFIG_DIR:-$HOME/.claude}/skills/multi-review"
if [ -e "$dest" ] && [ ! -L "$dest" ]; then
  echo "install.sh: $dest already exists and isn't a link; move it aside first" >&2
  exit 1
fi
mkdir -p "$(dirname "$dest")"
ln -sfn "$here/skills/multi-review" "$dest"
echo "linked $dest -> $here/skills/multi-review"
