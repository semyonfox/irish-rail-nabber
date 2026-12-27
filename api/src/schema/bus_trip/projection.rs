use crate::geometry::LatLon;

const MARGIN: f64 = 600.0;
const RADIUS: f64 = 150.0;

pub(super) struct Stop {
    pub point: Option<LatLon>,
    pub arrival: i32,
    pub departure: i32,
}

struct Segment {
    start: LatLon,
    delta: LatLon,
    length: f64,
    along: f64,
}

pub(super) struct Projection {
    pub anchor: usize,
    pub seconds: f64,
    pub furthest: f64,
}

pub(super) struct Line {
    origin: LatLon,
    longitude_scale: f64,
    segments: Vec<Segment>,
    length: f64,
}

impl Line {
    pub fn new(points: &[LatLon]) -> Option<Self> {
        let latitude = points.iter().map(|p| p.0).sum::<f64>() / points.len() as f64;
        let mut line = Self {
            origin: *points.first()?,
            longitude_scale: 111_200.0 * latitude.to_radians().cos(),
            segments: Vec::with_capacity(points.len()),
            length: 0.0,
        };
        for pair in points.windows(2) {
            let start = line.metres(pair[0]);
            let end = line.metres(pair[1]);
            let delta = (end.0 - start.0, end.1 - start.1);
            let length = delta.0.hypot(delta.1);
            if length > 0.01 {
                line.length += length;
                line.segments.push(Segment {
                    start,
                    delta,
                    length,
                    along: line.length - length,
                });
            }
        }
        (line.length >= 2.0 * MARGIN).then_some(line)
    }

    fn metres(&self, point: LatLon) -> LatLon {
        (
            (point.0 - self.origin.0) * 111_200.0,
            (point.1 - self.origin.1) * self.longitude_scale,
        )
    }

    fn choices(&self, point: LatLon) -> (Vec<f64>, f64) {
        let (x, y) = self.metres(point);
        let mut candidates = Vec::new();
        let mut nearest = RADIUS;
        for segment in &self.segments {
            let (dx, dy) = segment.delta;
            let (a, b) = (x - segment.start.0, y - segment.start.1);
            if a.abs() > RADIUS + dx.abs() || b.abs() > RADIUS + dy.abs() {
                continue;
            }
            // match the replay's complex division and magnitude on retraced segments
            let t = if dx.abs() >= dy.abs() {
                let r = dy / dx;
                (a + b * r) / (dx + dy * r)
            } else {
                let r = dx / dy;
                (b + a * r) / (dy + dx * r)
            }
            .clamp(0.0, 1.0);
            let x = (a - t * dx).abs();
            let y = (b - t * dy).abs();
            let m = x.max(y);
            let error = if m == 0.0 {
                0.0
            } else {
                m * (1.0 + (x.min(y) / m).powi(2)).sqrt()
            };
            if error <= RADIUS {
                nearest = nearest.min(error);
                candidates.push((segment.along + segment.length * t, error));
            }
        }
        let mut stretches = Vec::new();
        let mut furthest = 0.0;
        let mut last = f64::NEG_INFINITY;
        let mut best = f64::INFINITY;
        for (along, error) in candidates {
            if error > nearest + 20.0 {
                continue;
            }
            // a retraced road can put the same fix on either side of a stop
            if error <= nearest + 1e-8 {
                furthest = along;
            }
            if along - last > 75.0 {
                stretches.push(along);
                best = error;
            } else if error < best {
                *stretches.last_mut().unwrap() = along;
                best = error;
            }
            last = along;
        }
        (stretches, furthest)
    }

    pub fn locate(&self, stops: &[Stop]) -> Vec<Option<f64>> {
        let mut options = stops
            .iter()
            .map(|s| s.point.map_or_else(Vec::new, |p| self.choices(p).0))
            .collect::<Vec<_>>();
        if options.iter().any(|v| v.len() > 1) {
            let mut floor = 0.0;
            for v in &mut options {
                v.retain(|d| *d >= floor);
                floor = v.first().copied().unwrap_or(0.0);
            }
            let mut ceiling = f64::INFINITY;
            for v in options.iter_mut().rev() {
                v.retain(|d| *d <= ceiling);
                ceiling = v.last().copied().unwrap_or(f64::INFINITY);
            }
        }
        let mut chain = options
            .iter()
            .map(|v| match v.as_slice() {
                [d] => Some(*d),
                _ => None,
            })
            .collect::<Vec<_>>();
        for i in 0..chain.len() {
            if let Some(d) = chain[i] {
                if chain[..i].iter().flatten().any(|&a| a >= d)
                    || chain[i + 1..].iter().flatten().any(|&b| b <= d)
                {
                    chain[i] = None;
                }
            }
        }
        chain
    }

    pub fn interior(&self, distance: f64) -> bool {
        distance >= MARGIN && self.length - distance >= MARGIN
    }

    pub fn delay(
        &self,
        point: LatLon,
        source: i64,
        stops: &[Stop],
        chain: &[Option<f64>],
    ) -> Option<Projection> {
        let (choices, furthest) = self.choices(point);
        let [d] = choices.as_slice() else { return None };
        if !self.interior(*d) {
            return None;
        }
        let right = chain.iter().position(|v| v.is_some_and(|x| x > *d))?;
        let left = right.checked_sub(1)?;
        let a = chain[left]?;
        let b = chain[right]?;
        let from = stops[left].departure;
        let to = stops[right].arrival;
        if to < from {
            return None;
        }
        let seconds = (source - i64::from(from)) as f64 - (d - a) / (b - a) * f64::from(to - from);
        (seconds.abs() <= 3600.0).then_some(Projection {
            anchor: left,
            seconds,
            furthest,
        })
    }
}
