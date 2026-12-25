#!/usr/bin/env bash
# succeeds only when all four containers are healthy and run the images made for this commit
set -euo pipefail

commit=$(git rev-parse --short=7 HEAD)
for service in \
  irish_rail_daemon:irish-rail-nabber-daemon \
  irish_bus_daemon:irish-rail-nabber-daemon \
  irish_rail_api:irish-rail-nabber-api \
  irish_rail_dashboard:irish-rail-nabber-dashboard; do
  image=$(docker image inspect -f '{{.Id}}' "${service#*:}:$commit" 2>/dev/null) || exit 1
  running=$(docker inspect -f '{{.Image}} {{.State.Health.Status}}' "${service%:*}" 2>/dev/null) || exit 1
  [ "$running" = "$image healthy" ] || exit 1
done
