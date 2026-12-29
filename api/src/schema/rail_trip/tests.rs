use super::*;

fn at(minutes: i64) -> DateTime<Utc> {
    "2026-12-24T08:00:00Z".parse::<DateTime<Utc>>().unwrap() + Duration::minutes(minutes)
}

fn schedule() -> Timetable {
    Timetable {
        trip_id: "trip".into(),
        train_code: "A203".into(),
        service_date: at(0).date_naive(),
        departure: at(0),
        arrival: at(29),
        origin: Some("Cork".into()),
        destination: Some("Dublin Heuston".into()),
        cancelled: None,
    }
}

fn report(departing: bool, fetched: i64, expected: Option<i64>) -> Report {
    Report {
        train_code: "A203".into(),
        service_date: at(0).date_naive(),
        departing,
        stop_order: None,
        scheduled: Some(at(if departing { 2 } else { 29 })),
        expected: expected.map(at),
        actual: None,
        origin: None,
        destination: None,
        last_location: None,
        fetched_at: at(fetched).naive_utc(),
    }
}

#[test]
fn every_code_of_a_split_station_finds_all_its_trains() {
    for (main, fast, unused) in [
        ("ADMTN", "ADAMF", "ADAMS"),
        ("CLDKN", "CLONF", "CLONS"),
        ("HZLCH", "HAZEF", "HAZES"),
        ("KISHO", "KISHF", "KISHS"),
        ("CHORC", "PWESF", "PWESS"),
    ] {
        for code in [main, fast, unused] {
            assert_eq!(station_codes(code), [main, fast], "{code}");
        }
    }
    assert_eq!(station_codes("GALWY"), ["GALWY"]);
}

#[test]
fn newest_estimate_wins_but_cannot_replace_an_actual_or_the_public_schedule() {
    let mut actual = report(true, 5, None);
    actual.actual = Some(at(4));
    let runs = merge_trains(
        vec![schedule()],
        vec![
            report(false, 7, Some(39)),
            actual,
            report(false, 4, Some(33)),
            report(true, 6, Some(8)),
        ],
        at(-10),
        6,
    );
    let train = &runs[0].train;
    assert_eq!(train.state, TripTrainState::Departed);
    assert_eq!(train.scheduled_departure, instant(at(0)));
    assert!(train.tracked);
    assert_eq!(train.departure_delay_minutes, Some(2));
    assert_eq!(train.arrival_delay_minutes, Some(10));
    assert_eq!(train.last_seen_at, Some(instant(at(7))));
}

#[test]
fn delay_uses_the_working_time_at_each_stop_when_available() {
    let from = report(true, 0, Some(2));
    let mut to = report(false, 0, Some(32));
    to.scheduled = Some(at(31));
    let runs = merge_trains(vec![schedule()], vec![from, to], at(-5), 6);
    let train = &runs[0].train;
    assert!(!train.tracked);
    assert_eq!(train.scheduled_departure, instant(at(0)));
    assert_eq!(train.scheduled_arrival, instant(at(29)));
    assert_eq!(train.departure_delay_minutes, Some(0));
    assert_eq!(train.arrival_delay_minutes, Some(1));

    let mut from = report(true, 0, Some(2));
    from.scheduled = None;
    let runs = merge_trains(vec![schedule()], vec![from], at(-5), 6);
    assert_eq!(runs[0].train.departure_delay_minutes, Some(2));
}

#[test]
fn a_late_train_stays_visible_and_missing_estimates_stay_null() {
    let mut tomorrow = schedule();
    tomorrow.service_date += Duration::days(1);
    tomorrow.departure += Duration::days(1);
    tomorrow.arrival += Duration::days(1);
    let runs = merge_trains(
        vec![tomorrow, schedule()],
        vec![report(true, 12, Some(20))],
        at(10),
        6,
    );
    assert_eq!(runs.len(), 2);
    assert_eq!(runs[0].train.state, TripTrainState::Live);
    assert_eq!(runs[0].train.expected_arrival, None);
    assert_eq!(runs[1].train.state, TripTrainState::Scheduled);
    assert_eq!(runs[1].train.expected_departure, None);
    assert_eq!(runs[1].train.departure_delay_minutes, None);
}

#[test]
fn live_only_needs_both_stations_in_order_and_cancellation_overrides_live() {
    let mut from = report(true, 3, None);
    from.stop_order = Some(2);
    let mut to = report(false, 35, None);
    to.stop_order = Some(1);
    to.actual = Some(at(34));
    assert!(merge_trains(vec![], vec![from, to], at(-5), 6).is_empty());
    assert!(merge_trains(vec![], vec![report(true, 3, None)], at(-5), 6).is_empty());
    let reports = || vec![report(true, 3, None), report(false, 3, Some(37))];
    let live = merge_trains(vec![], reports(), at(-5), 6);
    assert_eq!(live[0].train.scheduled_departure, instant(at(2)));
    let mut cancelled = schedule();
    cancelled.cancelled = Some(at(-10));
    let runs = merge_trains(vec![cancelled], reports(), at(-5), 6);
    assert_eq!(runs[0].train.state, TripTrainState::Cancelled);
}

#[tokio::test]
#[ignore = "requires disposable PostgreSQL via TEST_DATABASE_URL"]
async fn live_reports_take_dates_and_locations_from_this_run() {
    let pool = sqlx::postgres::PgPoolOptions::new()
        .max_connections(1)
        .connect(&std::env::var("TEST_DATABASE_URL").unwrap())
        .await
        .unwrap();
    sqlx::raw_sql(include_str!("live_test.sql"))
        .execute(&pool)
        .await
        .unwrap();
    let mut rows = sqlx::query_as::<_, Report>(include_str!("live.sql"))
        .bind(["FROM", "TO"])
        .bind(["FROM"])
        .bind("2026-12-26T19:00:00".parse::<NaiveDateTime>().unwrap())
        .bind("2026-12-28T01:00:00".parse::<NaiveDateTime>().unwrap())
        .bind("2026-12-27".parse::<NaiveDate>().unwrap())
        .persistent(false)
        .fetch_all(&pool)
        .await
        .unwrap();
    rows.sort_by_key(|r| (r.train_code.clone(), !r.departing));
    let got: Vec<_> = rows
        .into_iter()
        .map(|r| {
            (
                r.train_code,
                r.scheduled.map(instant).unwrap(),
                r.expected.map(instant).unwrap(),
                r.actual.map(instant),
                r.last_location,
            )
        })
        .collect();
    let row = |code: &str, scheduled: &str, expected: &str, actual: Option<&str>| {
        let on = |at: &str| format!("2026-12-{at}:00Z");
        (
            code.to_string(),
            on(scheduled),
            on(expected),
            actual.map(on),
            (code == "MOVED").then(|| "Departed Start".to_string()),
        )
    };
    assert_eq!(
        got,
        [
            row("AFTER", "27T00:35", "27T00:36", Some("27T00:36")),
            row("BOARD", "28T00:02", "28T00:05", None),
            row("CROSS", "27T23:58", "28T00:03", Some("28T00:03")),
            row("CROSS", "28T00:14", "28T00:19", None),
            row("EARLY", "27T17:25", "27T17:25", None),
            row("MOVED", "27T18:02", "27T18:05", None),
        ]
    );
}
