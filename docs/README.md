# Docs

Single source of truth for irish-rail-nabber. Each doc owns one concern; cross-references link the rest.

## Read order for a new contributor

1. [architecture.md](architecture.md). Services, data model, compression and retention, and where to add a feature.
2. [scraper.md](scraper.md) — the Python daemon that collects data
3. [buses.md](buses.md) — the NTA GTFS and realtime bus collector
4. [api.md](api.md) — the Rust GraphQL + REST API, with My trip in [my-trip.md](my-trip.md)
5. [dashboard.md](dashboard.md) — the React UI
6. [chatbot.md](chatbot.md) — the AI assistant with database tools
7. [auth-billing.md](auth-billing.md) — accounts, Polar.sh, paid tiers
8. [data-sources.md](data-sources.md) — the upstream Irish Rail API
9. [context-data.md](context-data.md) — Met Éireann weather and TII road traffic
10. [deployment.md](deployment.md) — Docker, cloud, backups, recovery
11. [network-graph.md](network-graph.md) — rail topology and visualizations
12. [testing.md](testing.md) — verification checklists

## Design rules

[principles.md](principles.md) holds the ranked rules that settle product, data and interface decisions, and what is parked. [goals.md](goals.md) says what to improve and how it is measured.

## Analysis

Conclusions drawn from the collected data live separately:

- [analysis/overview.md](analysis/overview.md) — main summary
- [analysis/bottleneck.md](analysis/bottleneck.md) — Galway–Athenry single-track corridor
- [analysis/operations.md](analysis/operations.md) — alerting and follow-up plan

## Internal specs and plans

The original rail network design spec lives under [superpowers/](superpowers/). It is a point-in-time artifact, and if it disagrees with the current code, the code wins.

## Top-level pointers

- [../README.md](../README.md). Project pitch and links into this folder. There is no quick-start section.
- [../ROADMAP.md](../ROADMAP.md). What each phase has finished and what is left. [goals.md](goals.md) decides what comes next.
