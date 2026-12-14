//! ADR-0002

const EARTH_RADIUS_M: f64 = 6_371_008.8;

pub type LatLon = (f64, f64);

#[inline]
fn to_metres_scaled(origin: LatLon, cos_origin_lat: f64, point: LatLon) -> (f64, f64) {
    let x = (point.1 - origin.1).to_radians() * cos_origin_lat * EARTH_RADIUS_M;
    let y = (point.0 - origin.0).to_radians() * EARTH_RADIUS_M;
    (x, y)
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
    let ex = point.0 - (start.0 + t * dx);
    let ey = point.1 - (start.1 + t * dy);
    (ex * ex + ey * ey, t)
}

/// Douglas-Peucker with an explicit stack, so long shapes can't overflow it
pub fn simplify(points: &[LatLon], tolerance_m: f64) -> Vec<LatLon> {
    if points.len() < 3 {
        return points.to_vec();
    }
    let origin = points[0];
    let cos_origin_lat = origin.0.to_radians().cos();
    let tolerance_sq = tolerance_m * tolerance_m;
    let projected: Vec<(f64, f64)> = points
        .iter()
        .map(|&p| to_metres_scaled(origin, cos_origin_lat, p))
        .collect();
    let mut keep = vec![false; points.len()];
    keep[0] = true;
    keep[points.len() - 1] = true;
    let mut stack = vec![(0, points.len() - 1)];
    while let Some((first, last)) = stack.pop() {
        let mut furthest = (0.0, first);
        let start = projected[first];
        let end = projected[last];
        for index in first + 1..last {
            let (dist_sq, _) = segment_distance_sq(projected[index], start, end);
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
    fn push_value(output: &mut String, value: i64) {
        let mut value = if value < 0 { !(value << 1) } else { value << 1 };
        while value >= 0x20 {
            output.push(char::from((((value & 0x1f) | 0x20) + 63) as u8));
            value >>= 5;
        }
        output.push(char::from((value + 63) as u8));
    }

    let mut output = String::with_capacity(points.len() * 6);
    let mut previous = (0_i64, 0_i64);
    for &(latitude, longitude) in points {
        let current = (
            (latitude * 1e5).round() as i64,
            (longitude * 1e5).round() as i64,
        );
        push_value(&mut output, current.0 - previous.0);
        push_value(&mut output, current.1 - previous.1);
        previous = current;
    }
    output
}

struct ProjectedSegment {
    sx: f64,
    sy: f64,
    dx: f64,
    dy: f64,
    inv_len_sq: f64,
}

pub struct RouteLine {
    origin: LatLon,
    cos_origin_lat: f64,
    segments: Vec<ProjectedSegment>,
    cumulative: Vec<f64>,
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
        let cos_origin_lat = origin.0.to_radians().cos();
        let projected: Vec<(f64, f64)> = points
            .iter()
            .map(|&p| to_metres_scaled(origin, cos_origin_lat, p))
            .collect();
        let mut segments = Vec::with_capacity(projected.len() - 1);
        let mut cumulative = Vec::with_capacity(projected.len());
        let mut total = 0.0;
        cumulative.push(0.0);
        for pair in projected.windows(2) {
            let dx = pair[1].0 - pair[0].0;
            let dy = pair[1].1 - pair[0].1;
            let len_sq = dx * dx + dy * dy;
            total += len_sq.sqrt();
            cumulative.push(total);
            segments.push(ProjectedSegment {
                sx: pair[0].0,
                sy: pair[0].1,
                dx,
                dy,
                inv_len_sq: if len_sq == 0.0 { 0.0 } else { 1.0 / len_sq },
            });
        }
        Some(Self {
            origin,
            cos_origin_lat,
            segments,
            cumulative,
        })
    }

    pub fn length_m(&self) -> f64 {
        *self.cumulative.last().unwrap_or(&0.0)
    }

    /// nearest point on the line. a route that doubles back can match the
    /// wrong leg, so callers should only compare vehicles near each other
    pub fn project(&self, point: LatLon) -> Projection {
        let (px, py) = to_metres_scaled(self.origin, self.cos_origin_lat, point);
        let mut best_dist_sq = f64::INFINITY;
        let mut best_index = 0usize;
        let mut best_t = 0.0f64;
        for (index, seg) in self.segments.iter().enumerate() {
            let rx = px - seg.sx;
            let ry = py - seg.sy;
            let t = ((rx * seg.dx + ry * seg.dy) * seg.inv_len_sq).clamp(0.0, 1.0);
            let ex = rx - t * seg.dx;
            let ey = ry - t * seg.dy;
            let dist_sq = ex * ex + ey * ey;
            if dist_sq < best_dist_sq {
                best_dist_sq = dist_sq;
                best_index = index;
                best_t = t;
            }
        }
        let segment = self.cumulative[best_index + 1] - self.cumulative[best_index];
        Projection {
            along_m: self.cumulative[best_index] + best_t * segment,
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
