# ADR-0003. Bound query windows and exclude old chunks

Apply public input bounds in the GraphQL resolvers so direct requests receive
the same limits as chat tool calls.

Use an absolute cutoff for rail and bus history. Rail hypertables store
fetched_at as a UTC timestamp without time zone. The bus archive keeps one
chunk per hour. Relative expressions such as NOW() minus an interval kept
TimescaleDB from excluding chunks at plan time. Bus archive planning alone
took seconds. Use non-persistent SQLx statements or force custom plans so a
pool connection cannot switch to a generic plan that ignores the cutoff.

Materialise a station's recent events before getting the latest calls. This
keeps the query on the station_code and fetched_at index. The unmaterialised
query could choose a SkipScan across each train's index entries.
