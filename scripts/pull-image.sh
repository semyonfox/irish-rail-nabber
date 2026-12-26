#!/usr/bin/env bash
set -euo pipefail

name=$1 repository=$2 containers=$3
shift 3

image="$repository:$(git rev-parse --short=7 HEAD)"
running=
for container in $containers; do
  id=$(docker inspect -f '{{.Image}}' "$container" 2>/dev/null || echo missing)
  if [ -n "$running" ] && [ "$running" != "$id" ]; then
    running=missing
    break
  fi
  running=$id
done

if [ "$running" != missing ]; then
  built=$(docker inspect -f '{{index .Config.Labels "git-commit"}}' "$running")
  if git cat-file -e "$built^{commit}" 2>/dev/null && git diff --quiet "$built" HEAD -- "$@"; then
    echo "[pull] nothing in $name changed since $built, reusing the running image"
    docker tag "$running" "$image"
    docker tag "$running" "$repository:latest"
    exit 0
  fi
fi

published="ghcr.io/semyonfox/$repository:$(git rev-parse HEAD)"
docker pull -q "$published"
docker tag "$published" "$image"
docker tag "$published" "$repository:latest"
docker rmi "$published" >/dev/null
touch ".changed-$name"
