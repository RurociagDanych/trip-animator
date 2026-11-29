# 0003 On-demand Activity Weather behind a provider interface

> Purpose: Record how Activity Weather is retrieved, cached and licensed.
> Audience: contributors, reviewers
> Last reviewed: 2026-11-29

Sections:

- Context
- Decision
- Considered options
- Consequences

## Context

Trip films should show the weather the user actually had (temperature, conditions, wind,
precipitation) in a Statistics Panel. Weather depends on the place and hour of every
stage, so there is no global history to mirror: data is always fetched for a route.
Server renders run in a browser that may only reach map tiles, so weather must be part of
the render input, never fetched during a render. Trip Animator charges for Server Renders,
which makes it commercial use under weather provider terms.

## Decision

- Activity Weather is fetched on demand by a Weather Sync that the user starts for one
  trip. The sync runs as a queued job and reports progress per stage. There is no
  library-wide backfill and no scheduled daily sync.
- The route is sampled at every full hour (marker position at that hour). Values between
  samples are interpolated; the condition icon switches stepwise.
- Results are cached globally, keyed by location cell and UTC hour, with no user data in
  the cache. Any trip or stage that passes the same cell and hour reuses the entry.
- Weather is served through one provider interface. The provider is the Visual Crossing
  Timeline API: commercial use is allowed on all plans, one request returns one hour at an
  exact point for one billed record, and it returns a condition icon directly.
- Attribution ("Weather Data Provided by Visual Crossing", with a link) is shown in the
  editor and on the share page, and a small caption sits next to the weather metrics in the
  film, as the provider's terms require on plans below Corporate.

Revised 2026-11-29: the user no longer starts the Weather Sync with a Fetch weather button.
Selecting a weather metric is the request for weather, so the editor starts the sync
automatically when an enabled Statistics Panel uses a weather metric and a stage has no
weather yet. It does not start again after a failure until the user retries or the stages
change.

## Considered options

- ERA5 point time series from the Copernicus Climate Data Store (CC-BY 4.0, free):
  rejected. The store accepts requests for this dataset only sequentially, each takes about
  30 seconds, and a multi-day ride crosses dozens of 0.25 degree cells, so one Weather Sync
  would take tens of minutes. Data also arrives about 5 days late.
- Free Open-Meteo API: rejected, its terms allow non-commercial use only.
- Open-Meteo paid plan: kept as fallback behind the same provider interface.
- Backfill of the whole Activity Library plus a daily Airflow sync: rejected. Most
  activities never appear in a trip film, so it spends billed records on unused data.
- Meteostat and other station datasets: rejected, non-commercial licences and sparse
  coverage in mountains.

## Consequences

- The render manifest carries the resolved hourly weather samples for its stages.
- Stages without timestamps or GPS show no weather metrics; the editor shows a warning.
- Visual Crossing bills per record above a free daily quota, so production needs a paid
  plan; the shared cache keeps repeated syncs free.
