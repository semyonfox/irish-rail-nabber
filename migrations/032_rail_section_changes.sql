CREATE TABLE IF NOT EXISTS rail_section_changes (
    service_date DATE NOT NULL,
    from_code TEXT NOT NULL,
    to_code TEXT NOT NULL,
    changes_s INT[] NOT NULL,
    PRIMARY KEY (service_date, from_code, to_code)
);
