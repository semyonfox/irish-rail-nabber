# ADR-0002. Geometry and vehicle markers

Rail and bus geometry helpers take latitude and longitude in degrees. Route-local
distance calculations use an equirectangular projection. A route line stores
distance along the shape for projecting vehicles onto it.

The bus bunching check discards pairs under 15 m so parked buses at a stand do
not count as a moving bunch. The November 2026 pairs below that threshold were
heading into Sandyford garage, Heuston or Ballinteer.

At a terminus, several buses can report the same position. The mobile map fans
their markers out into a ring sized for 44-point tap targets, using the
shortest supported map size as its lower bound. On Android, a custom marker can
snapshot blank if view tracking starts disabled. Track briefly on mount, then
stop snapshotting on every frame. Content changes remount the marker.
