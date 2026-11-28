# 0003 On-demand Activity Weather behind a provider interface

> Purpose: Record how Activity Weather is retrieved, cached and licensed, and how the provider is chosen.
> Audience: contributors, reviewers
> Last reviewed: 2026-11-28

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
- Weather is served through one provider interface. The provider is chosen by a spike
  that runs both candidates on the same set of real activities:
  - ERA5 point time series from the Copernicus Climate Data Store (CC-BY 4.0, free,
    asynchronous request queue, about 5 days latency, 0.25 degree grid).
  - Visual Crossing Timeline API (commercial use allowed on all plans, synchronous,
    point-based, metered above the free daily quota).
  Selection criteria: p95 sync time per trip (ERA5 is dropped above about 3 minutes),
  agreement with temperatures recorded by Strava where available, and the amount of
  provider-specific logic needed.
- Attribution is shown on the credits and share pages and as a small caption next to the
  weather metrics in the film, which satisfies both candidates' terms.

## Considered options

- Free Open-Meteo API: rejected, its terms allow non-commercial use only.
- Open-Meteo paid plan: kept as fallback if both spike candidates fail.
- Backfill of the whole Activity Library plus a daily Airflow sync: rejected. Most
  activities never appear in a trip film, so it spends quota on unused data, and recent
  activities would need re-fetching once reanalysis data is final.
- Meteostat and other station datasets: rejected, non-commercial licences and sparse
  coverage in mountains.

## Consequences

- The render manifest carries the resolved hourly weather samples for its stages.
- Stages without timestamps or GPS show no weather metrics; the editor shows a warning.
- With ERA5, the condition icon is derived from cloud cover, precipitation and
  temperature, temperature is corrected from grid elevation to track elevation, and
  activities younger than about 6 days cannot be synced yet.
