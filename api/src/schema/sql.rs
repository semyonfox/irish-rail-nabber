macro_rules! latest_rows {
    ($keys:literal, $fetched_at:literal, $query:expr) => {
        concat!(
            "SELECT DISTINCT ON (",
            $keys,
            ") ",
            $query,
            "\nORDER BY ",
            $keys,
            ", ",
            $fetched_at,
            " DESC"
        )
    };
}

macro_rules! irish_coordinates {
    ($latitude:literal, $longitude:literal) => {
        concat!(
            $latitude,
            " BETWEEN 51 AND 56 AND ",
            $longitude,
            " BETWEEN -11 AND -5"
        )
    };
}

macro_rules! zero_coordinates {
    () => {
        "latitude = 0 AND longitude = 0"
    };
}

macro_rules! null_if_midnight {
    ($column:literal) => {
        concat!("NULLIF(", $column, ", TIME '00:00')")
    };
}

macro_rules! trim_to_null {
    ($column:literal) => {
        concat!("NULLIF(BTRIM(", $column, "), '')")
    };
}

macro_rules! delay_exceeds_twelve_hours {
    ($delay:literal) => {
        concat!("ABS(", $delay, ") > 720")
    };
}

macro_rules! early_delay_threshold {
    () => {
        "-60"
    };
}

macro_rules! scheduled_time {
    () => {
        concat!(
            "COALESCE(",
            $crate::schema::sql::null_if_midnight!("scheduled_arrival"),
            ", ",
            $crate::schema::sql::null_if_midnight!("scheduled_departure"),
            ", ",
            "scheduled_arrival, scheduled_departure)"
        )
    };
}

macro_rules! timetable_early_outlier {
    () => {
        concat!(
            "late_minutes < ",
            $crate::schema::sql::early_delay_threshold!(),
            "
            AND COALESCE(expected_arrival, expected_departure) IS NOT NULL
            AND ",
            $crate::schema::sql::scheduled_time!(),
            " IS NOT NULL
            AND COALESCE(expected_arrival, expected_departure) < ",
            $crate::schema::sql::scheduled_time!()
        )
    };
}

macro_rules! timetable_delay_outlier {
    () => {
        concat!(
            $crate::schema::sql::delay_exceeds_twelve_hours!("late_minutes"),
            " OR (",
            $crate::schema::sql::timetable_early_outlier!(),
            ")"
        )
    };
}

macro_rules! country_board_delay_outlier {
    () => {
        concat!(
            $crate::schema::sql::delay_exceeds_twelve_hours!("se.late_minutes"),
            " OR se.late_minutes < ",
            $crate::schema::sql::early_delay_threshold!()
        )
    };
}

pub(super) use {
    country_board_delay_outlier, delay_exceeds_twelve_hours, early_delay_threshold,
    irish_coordinates, latest_rows, null_if_midnight, scheduled_time, timetable_delay_outlier,
    timetable_early_outlier, trim_to_null, zero_coordinates,
};
