#!/bin/sh
# installs stubs that run the versioned hooks in .githooks from whichever worktree
# is committing. stubs instead of core.hooksPath so local hooks like pre-push keep running
set -e

cd "$(dirname "$0")/.."
[ -e .git ] || exit 0
hooks_dir="$(git --git-dir=.git rev-parse --path-format=absolute --git-common-dir)/hooks"
marker="# installed by scripts/install-hooks.sh"

mkdir -p "$hooks_dir"
for hook in .githooks/*; do
  [ -f "$hook" ] || continue
  name="$(basename "$hook")"
  target="$hooks_dir/$name"
  if [ -e "$target" ] && ! grep -qF "$marker" "$target"; then
    echo "install-hooks: $target already exists, leaving it alone. Call .githooks/$name from it." >&2
    continue
  fi
  cat > "$target" <<STUB
#!/bin/sh
$marker
hook="\$(git rev-parse --show-toplevel)/.githooks/$name"
[ -x "\$hook" ] || exit 0
exec "\$hook" "\$@"
STUB
  chmod +x "$target"
done
