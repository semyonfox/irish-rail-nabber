#!/usr/bin/env bash
# builds one production image, or reuses the running one when none of its inputs changed.
# compares with the commit the running image was built from, so a failed deploy never hides a change
# usage: build-image.sh <cache name> <repository> <context> "<running containers>" <pathspec>...
set -euo pipefail

name=$1 repository=$2 context=$3 containers=$4
shift 4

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
    echo "[build] nothing in $name changed since $built, reusing the running image"
    docker tag "$running" "$image"
    docker tag "$running" "$repository:latest"
    exit 0
  fi
fi

cache="$CACHE_ROOT/irish-rail-prod-$name"
rm -rf "$cache-new"
mkdir -p "$cache"
docker buildx build --builder jenkins-cache --load \
  --cache-from "type=local,src=$cache" \
  --cache-to "type=local,dest=$cache-new,mode=max" \
  --label "app=$repository" \
  --label environment=prod \
  --label "git-commit=$(git rev-parse HEAD)" \
  --label "jenkins-build=$BUILD_TAG" \
  -t "$image" "$context"
rm -rf "$cache"
mv "$cache-new" "$cache"
docker tag "$image" "$repository:latest"
touch ".changed-$name"
