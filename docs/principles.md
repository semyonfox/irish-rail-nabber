# Principles

Travellers come first. Making money is a possible later bonus, so this file wins where `ROADMAP.md` puts revenue first.

Ranked. The higher rank wins on conflict. Semyon confirmed every entry one by one on 2026-12-29. The ranking is proposed.
Evidence is references only, because the decision eval feeds this file to the model and a described outcome would leak answers.

## P1. Never show more certainty than the reports support
Status: confirmed
Rejects: always filling the gap with the best available estimate so the screen looks complete
Because: someone on a platform acts on what Traein says, and a confident wrong answer costs them more than a blank
Applies to: an estimate is fine when the data supports it well and it is labelled as an estimate
Trades away: coverage, because some screens say less than they could
Evidence: #76, #188, #193, #201, #203, #206, #237, docs/my-trip.md, Semyon 2026-12-29
Enforced by: judgement

## P2. When a mistake is unavoidable, make the one that leaves the traveller early
Status: confirmed
Rejects: tuning predictions for the best average accuracy
Because: missing a train costs far more than waiting a few extra minutes
Trades away: how often Traein gives a clear yes
Evidence: #203, #222, docs/trip-alerts.md
Enforced by: judgement

## P3. Never rewrite or delete collected history, and clear only values that cannot be true
Status: confirmed
Rejects: rebuilding old rows when the logic improves, or dropping odd readings so the averages look tidy
Because: the feeds don't offer the past again, and odd readings are sometimes real
Trades away: storage, some noise, and consistency between older and newer figures
Evidence: AGENTS.md, 50b83e1, 4a195f9, #111, #126, #129, #130, #132, #182, #229, #230
Enforced by: `scripts/validate-deploy-contract.sh` for migrations, judgement elsewhere

## P4. Lead with the map and the question "where is mine, and how late"
Status: confirmed
Rejects: a dashboard that gives lists, controls and statistics equal space
Because: people open Traein to check one journey, and every extra panel gets in the way of that
Trades away: room for analysis and for features that need their own layout
Evidence: #68, #73, #235, Semyon 2026-12-29
Enforced by: judgement

## P5. Let the measured update rate of each source set how often we ask it
Status: confirmed
Rejects: one interval for everything, or polling faster than the source changes to be safe
Because: a request that can't bring back anything new is wasted on a free, shared service, and a late one shows travellers old data
Applies to: a feed that changes every few seconds is polled often and a station list rarely. Where a source documents a request limit, as NTA does, going right up to it is fine and going over is not
Trades away: the work of measuring again when a source changes
Evidence: docs/data-sources.md, docs/buses.md, 4a195f9, #145, #186, #230, #236, Semyon 2026-12-29
Enforced by: the shared request budget in the bus collector, judgement for rail

## P6. Do not sell or republish source data without clear permission
Status: confirmed
Rejects: shipping first and sorting out the terms if someone complains
Because: the project depends on the goodwill of the bodies that publish the data
Trades away: revenue and features that people may ask for
Evidence: #19, #112, #113, docs/buses.md
Enforced by: judgement

## P7. Set limits from measurements on production-sized data
Status: confirmed
Rejects: picking round numbers, or trusting a fast result on a small test database
Because: the archive is large and shares one server, so a slow query hurts everyone
Trades away: speed of shipping, since each limit needs a measurement
Evidence: #93, #98, #123, #170, #213
Enforced by: bundle budgets in `dashboard/vite.config.ts`, judgement for queries

## P8. Make the smallest fix on the stack that is already there
Status: confirmed
Rejects: adding a specialised engine or library because it is better at one part of the job
Because: one person runs this, and each extra system needs backups, upgrades and debugging
Trades away: peak performance and some elegance
Evidence: #72, #160, #161
Enforced by: judgement

## P9. Land risky behaviour switched off, in pieces that can be checked
Status: confirmed
Rejects: turning a finished feature on for everyone in the same release that adds it
Because: merging to main deploys to the live site
Trades away: time to launch, and some dormant code on main
Evidence: #67, #91, #195, #197, #217
Enforced by: judgement

## Parked

Bug fixes only until Semyon says otherwise: the rail assistant, paid plans and billing, and the Insights pages. Nothing is being removed.
