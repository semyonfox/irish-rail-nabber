//! ADR-0002

const EARTH_RADIUS_M: f64 = 6_371_008.8;

pub type LatLon = (f64, f64);

const DEG_TO_RAD: f64 = std::f64::consts::PI / 180.0;

#[inline]
fn x_scale_for(origin_lat: f64) -> f64 {
    (origin_lat * DEG_TO_RAD).cos() * (EARTH_RADIUS_M * DEG_TO_RAD)
}

#[inline]
fn to_metres_scaled(origin: LatLon, x_scale: f64, point: LatLon) -> (f64, f64) {
    (
        (point.1 - origin.1) * x_scale,
        (point.0 - origin.0) * (EARTH_RADIUS_M * DEG_TO_RAD),
    )
}

#[inline]
fn segment_distance_sq(point: (f64, f64), start: (f64, f64), end: (f64, f64)) -> (f64, f64) {
    // returns (squared distance to the segment, fraction along it)
    let (dx, dy) = (end.0 - start.0, end.1 - start.1);
    let length_sq = dx * dx + dy * dy;
    let t = if length_sq == 0.0 {
        0.0
    } else {
        (((point.0 - start.0) * dx + (point.1 - start.1) * dy) / length_sq).clamp(0.0, 1.0)
    };
    let rx = point.0 - (start.0 + t * dx);
    let ry = point.1 - (start.1 + t * dy);
    (rx * rx + ry * ry, t)
}

/// Douglas-Peucker with an explicit stack, so long shapes can't overflow it
pub fn simplify(points: &[LatLon], tolerance_m: f64) -> Vec<LatLon> {
    if points.len() < 3 {
        return points.to_vec();
    }
    let origin = points[0];
    let x_scale = x_scale_for(origin.0);
    let projected: Vec<(f64, f64)> = points
        .iter()
        .map(|&p| to_metres_scaled(origin, x_scale, p))
        .collect();
    let tolerance_sq = tolerance_m * tolerance_m;
    let mut keep = vec![false; points.len()];
    keep[0] = true;
    keep[points.len() - 1] = true;
    let mut stack = Vec::with_capacity(64);
    stack.push((0, points.len() - 1));
    while let Some((first, last)) = stack.pop() {
        let mut furthest = (0.0, first);
        let start = projected[first];
        let end = projected[last];
        for (index, &pt) in projected.iter().enumerate().take(last).skip(first + 1) {
            let (dist_sq, _) = segment_distance_sq(pt, start, end);
            if dist_sq > furthest.0 {
                furthest = (dist_sq, index);
            }
        }
        if furthest.0 > tolerance_sq {
            keep[furthest.1] = true;
            stack.push((first, furthest.1));
            stack.push((furthest.1, last));
        }
    }
    points
        .iter()
        .zip(keep)
        .filter_map(|(&point, kept)| kept.then_some(point))
        .collect()
}

/// Google's encoded polyline format at five decimal places, about a metre
pub fn encode_polyline(points: &[LatLon]) -> String {
    encode_polyline_iter(points.iter().copied())
}

pub fn encode_polyline_iter<I>(points: I) -> String
where
    I: IntoIterator<Item = LatLon>,
    I::IntoIter: ExactSizeIterator,
{
    #[inline]
    fn push_value(output: &mut Vec<u8>, value: i64) {
        let mut value = if value < 0 { !(value << 1) } else { value << 1 };
        while value >= 0x20 {
            output.push((((value & 0x1f) | 0x20) + 63) as u8);
            value >>= 5;
        }
        output.push((value + 63) as u8);
    }

    let iter = points.into_iter();
    let mut output = Vec::with_capacity(iter.len() * 6);
    let mut previous = (0_i64, 0_i64);
    for (latitude, longitude) in iter {
        let current = (
            (latitude * 1e5).round() as i64,
            (longitude * 1e5).round() as i64,
        );
        push_value(&mut output, current.0 - previous.0);
        push_value(&mut output, current.1 - previous.1);
        previous = current;
    }
    String::from_utf8(output).expect("polyline bytes are ascii")
}

struct RouteSegmentData {
    start_x: f64,
    start_y: f64,
    dx: f64,
    dy: f64,
    inv_length_sq: f64,
    cumulative_start: f64,
    length: f64,
}

pub struct RouteLine {
    origin: LatLon,
    x_scale: f64,
    segments: Vec<RouteSegmentData>,
    total_length: f64,
}

pub struct Projection {
    pub along_m: f64,
    pub offset_m: f64,
}

impl RouteLine {
    pub fn new(points: &[LatLon]) -> Option<Self> {
        if points.len() < 2 {
            return None;
        }
        let origin = points[0];
        let x_scale = x_scale_for(origin.0);
        let mut segments = Vec::with_capacity(points.len() - 1);
        let mut prev = to_metres_scaled(origin, x_scale, points[0]);
        let mut total = 0.0;
        for &pt in &points[1..] {
            let next = to_metres_scaled(origin, x_scale, pt);
            let dx = next.0 - prev.0;
            let dy = next.1 - prev.1;
            let length_sq = dx * dx + dy * dy;
            let length = length_sq.sqrt();
            segments.push(RouteSegmentData {
                start_x: prev.0,
                start_y: prev.1,
                dx,
                dy,
                inv_length_sq: if length_sq == 0.0 { 0.0 } else { 1.0 / length_sq },
                cumulative_start: total,
                length,
            });
            total += length;
            prev = next;
        }
        Some(Self {
            origin,
            x_scale,
            segments,
            total_length: total,
        })
    }

    pub fn length_m(&self) -> f64 {
        self.total_length
    }

    /// nearest point on the line. a route that doubles back can match the
    /// wrong leg, so callers should only compare vehicles near each other
    pub fn project(&self, point: LatLon) -> Projection {
        let (px, py) = to_metres_scaled(self.origin, self.x_scale, point);
        let mut best_dist_sq = f64::INFINITY;
        let mut best_along = 0.0;
        for seg in &self.segments {
            let t = if seg.inv_length_sq == 0.0 {
                0.0
            } else {
                (((px - seg.start_x) * seg.dx + (py - seg.start_y) * seg.dy) * seg.inv_length_sq)
                    .clamp(0.0, 1.0)
            };
            let rx = px - (seg.start_x + t * seg.dx);
            let ry = py - (seg.start_y + t * seg.dy);
            let dist_sq = rx * rx + ry * ry;
            if dist_sq < best_dist_sq {
                best_dist_sq = dist_sq;
                best_along = seg.cumulative_start + t * seg.length;
            }
        }
        Projection {
            along_m: best_along,
            offset_m: best_dist_sq.sqrt(),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn encodes_the_reference_polyline() {
        // the worked example from Google's polyline algorithm docs
        let points = [(38.5, -120.2), (40.7, -120.95), (43.252, -126.453)];
        assert_eq!(encode_polyline(&points), "_p~iF~ps|U_ulLnnqC_mqNvxq`@");
    }

    #[test]
    fn simplify_drops_points_on_a_straight_road_and_keeps_corners() {
        let straight: Vec<LatLon> = (0..50)
            .map(|i| (53.0 + f64::from(i) * 1e-4, -9.0))
            .collect();
        assert_eq!(simplify(&straight, 5.0), vec![straight[0], straight[49]]);

        let corner = [
            (53.0, -9.0),
            (53.001, -9.0),
            (53.002, -9.0),
            (53.002, -8.998),
        ];
        assert_eq!(
            simplify(&corner, 5.0),
            vec![corner[0], corner[2], corner[3]]
        );
    }

    #[test]
    fn projects_a_point_beside_the_line_to_its_distance_along() {
        // about 111 m per 0.001 degrees of latitude
        let line = RouteLine::new(&[(53.0, -9.0), (53.002, -9.0)]).unwrap();
        let projection = line.project((53.001, -8.9995));
        assert!((projection.along_m - 111.2).abs() < 0.5);
        assert!((projection.offset_m - 33.5).abs() < 0.5);
        assert!((line.length_m() - 222.4).abs() < 0.5);
    }
}
