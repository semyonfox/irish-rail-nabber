#!/bin/sh
# installs stubs that run the versioned hooks in .githooks from whichever worktree
# is committing. stubs instead of core.hooksPath so local hooks like pre-push keep running
set -e

hooks_dir="$(git rev-parse --path-format=absolute --git-common-dir)/hooks"
root="$(git rev-parse --show-toplevel)"
marker="# installed by scripts/install-hooks.sh"

mkdir -p "$hooks_dir"
for hook in "$root"/.githooks/*; do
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
