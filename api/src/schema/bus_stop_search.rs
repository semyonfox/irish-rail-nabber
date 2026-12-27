use sqlx::PgPool;
use std::sync::Arc;

use super::types::BusStop;
use crate::models::BusStopRow;
use crate::state::QueryCache;

pub struct SearchableStop {
    stop: BusStop,
    name: String,
    code: String,
    id: String,
}

impl From<BusStopRow> for SearchableStop {
    fn from(row: BusStopRow) -> Self {
        Self {
            name: plain(row.stop_name.as_deref().unwrap_or_default()),
            code: plain(row.stop_code.as_deref().unwrap_or_default()),
            id: plain(&row.stop_id),
            stop: row.into(),
        }
    }
}

pub(super) async fn active_stops(
    pool: &PgPool,
    cache: &QueryCache,
) -> Result<Arc<Vec<SearchableStop>>, Arc<sqlx::Error>> {
    cache
        .bus_stops
        .try_get_with((), async {
            let rows = sqlx::query_as::<_, BusStopRow>(
                "SELECT stop.stop_id,
                        NULLIF(BTRIM(stop.stop_code), '') AS stop_code,
                        NULLIF(BTRIM(stop.stop_name), '') AS stop_name,
                        stop.stop_lat AS latitude, stop.stop_lon AS longitude
                 FROM bus_stops stop
                 JOIN transit_feed_versions feed ON feed.id = stop.feed_version_id
                 WHERE feed.is_active
                 ORDER BY stop.stop_name NULLS LAST, stop.stop_code NULLS LAST, stop.stop_id",
            )
            .fetch_all(pool)
            .await?;
            Ok(Arc::new(
                rows.into_iter().map(SearchableStop::from).collect(),
            ))
        })
        .await
}

/// Follows the website's station search: exact matches first, and typos only when there are none.
pub(super) fn search_stops(stops: &[SearchableStop], search: &str, limit: usize) -> Vec<BusStop> {
    let query = plain(search);
    if query.is_empty() {
        return stops.iter().take(limit).map(|s| s.stop.clone()).collect();
    }
    let words: Vec<&str> = query.split(' ').collect();
    let mut found = ranked(stops, |stop| exact_rank(stop, &query, &words));
    if found.is_empty() {
        let typed: Vec<Vec<char>> = words.iter().map(|word| word.chars().collect()).collect();
        found = ranked(stops, |stop| typo_rank(stop, &words, &typed));
    }
    found
        .into_iter()
        .take(limit)
        .map(|(_, stop)| stop.stop.clone())
        .collect()
}

fn ranked(
    stops: &[SearchableStop],
    rank: impl Fn(&SearchableStop) -> Option<usize>,
) -> Vec<(usize, &SearchableStop)> {
    let mut found: Vec<_> = stops
        .iter()
        .filter_map(|stop| rank(stop).map(|score| (score, stop)))
        .collect();
    found.sort_by_key(|(score, _)| *score);
    found
}

fn plain(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut gap = false;
    for letter in text.chars().flat_map(char::to_lowercase) {
        let letter = match letter {
            'á' => 'a',
            'é' => 'e',
            'í' => 'i',
            'ó' => 'o',
            'ú' => 'u',
            '\'' | '’' | '\u{300}'..='\u{36f}' => continue,
            other => other,
        };
        if letter.is_alphanumeric() {
            if gap && !out.is_empty() {
                out.push(' ');
            }
            out.push(letter);
            gap = false;
        } else {
            gap = true;
        }
    }
    out
}

fn starts_a_word(text: &str, typed: &str) -> bool {
    text.split(' ').any(|word| word.starts_with(typed))
}

fn exact_rank(stop: &SearchableStop, query: &str, words: &[&str]) -> Option<usize> {
    if stop.code == query || stop.id == query {
        Some(0)
    } else if stop.name.starts_with(query) {
        Some(1)
    } else if words
        .iter()
        .all(|word| starts_a_word(&stop.name, word) || starts_a_word(&stop.code, word))
    {
        Some(2)
    } else if stop.name.contains(query) || stop.code.contains(query) {
        Some(3)
    } else {
        None
    }
}

fn typo_rank(stop: &SearchableStop, words: &[&str], typed: &[Vec<char>]) -> Option<usize> {
    let mut total = 0;
    for (word, letters) in words.iter().zip(typed) {
        if starts_a_word(&stop.name, word) || starts_a_word(&stop.code, word) {
            continue;
        }
        let allowed = allowed_typos(letters);
        if allowed == 0 {
            return None;
        }
        let distance = stop
            .name
            .split(' ')
            .map(|name| prefix_distance(letters, name))
            .min()?;
        if distance > allowed {
            return None;
        }
        total += distance;
    }
    Some(total)
}

fn allowed_typos(typed: &[char]) -> usize {
    if typed.iter().any(|letter| letter.is_numeric()) {
        return 0;
    }
    match typed.len() {
        0..=3 => 0,
        4..=7 => 1,
        _ => 2,
    }
}

/// Edits between what was typed and the closest start of a word, counting swapped letters once.
fn prefix_distance(typed: &[char], word: &str) -> usize {
    let word: Vec<char> = word.chars().take(typed.len() + 2).collect();
    let mut before_last: Vec<usize> = Vec::new();
    let mut last: Vec<usize> = (0..=word.len()).collect();
    for row in 1..=typed.len() {
        let mut current = vec![row];
        for column in 1..=word.len() {
            let changed = usize::from(typed[row - 1] != word[column - 1]);
            let mut cost = (last[column] + 1)
                .min(current[column - 1] + 1)
                .min(last[column - 1] + changed);
            if row > 1
                && column > 1
                && typed[row - 1] == word[column - 2]
                && typed[row - 2] == word[column - 1]
            {
                cost = cost.min(before_last[column - 2] + 1);
            }
            current.push(cost);
        }
        before_last = std::mem::replace(&mut last, current);
    }
    last.into_iter().min().unwrap_or(typed.len())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn found(search: &str) -> Vec<String> {
        let stops: Vec<SearchableStop> = [
            ("Eyre Square", "524351"),
            ("Square West", "2437"),
            ("Dún Laoghaire", "2039"),
            ("O'Connell Street", "271"),
            ("Upper Eyre Square Road", "524352"),
        ]
        .into_iter()
        .map(|(name, code)| {
            SearchableStop::from(BusStopRow {
                stop_id: format!("id{code}"),
                stop_code: Some(code.into()),
                stop_name: Some(name.into()),
                latitude: None,
                longitude: None,
            })
        })
        .collect();
        search_stops(&stops, search, 10)
            .into_iter()
            .filter_map(|stop| stop.stop_code)
            .collect()
    }

    #[test]
    fn stop_search_ranks_names_and_forgives_typos_but_not_in_numbers() {
        for (search, codes) in [
            ("eyre sq", vec!["524351", "524352"]),
            ("square eyre", vec!["524351", "524352"]),
            ("eyre sqaure", vec!["524351", "524352"]),
            ("dun laoghaire", vec!["2039"]),
            ("dún laoighaire", vec!["2039"]),
            ("oconnell", vec!["271"]),
            ("271", vec!["271"]),
            ("524353", vec![]),
            ("eyer 524351", vec!["524351"]),
            ("cork", vec![]),
        ] {
            assert_eq!(found(search), codes, "{search}");
        }
    }
}
