# Activity Weather

> Purpose: Specify Activity Weather in trip films: two Statistics Panels, Weather Sync, the weather cache and weather in rendered films.
> Audience: contributors, reviewers.
> Last reviewed: 2026-11-29.

- Problem Statement
- Solution
- User Stories
- Implementation Decisions
- Testing Decisions
- Out of Scope
- Further Notes

Status: Implemented. Decisions are recorded in [ADR 0003](../decisions/0003-on-demand-activity-weather.md). All of the spec is in place: two Statistics Panels, the Weather Sync and Activity Weather API, the weather metrics, Weather Sync status line and caption in the editor preview and Local Export, weather pinned to Server Renders (render job, manifest, Render Bundle, content hash) and shared playback weather with its credit.

## Problem Statement

A trip film shows where and how fast the user moved, but not what the weather was. Heat
on a long climb, rain on a pass or a strong headwind are part of the story of a trip, and
today the user can only add them as captions by hand. The film also has a single
Statistics Panel, so adding more readouts crowds the one panel.

## Solution

The trip author can show two Statistics Panels in a film, one at the top and one at the
bottom, each with its own metrics and style. Four weather metrics (temperature,
conditions, wind and precipitation) can be added to either panel. When the author ticks one,
the trip editor starts a Weather Sync for the trip by itself and shows a status line above
the metric checkboxes: progress per stage, then the result or an error. The metrics change
during playback with the hour and place the marker reaches, in the editor preview, in
shared playback and in Server Renders and Local Exports. Weather data
comes from Visual Crossing and is credited next to the weather metrics.

## User Stories

1. As a trip author, I want a second Statistics Panel, so that I can split metrics between the top and the bottom of the film.
2. As a trip author, I want each Statistics Panel to have its own metrics, position, size and colours, so that the two panels can look different.
3. As a trip author, I want my existing projects to keep their single Statistics Panel unchanged, so that old films do not change.
4. As a trip author, I want to switch the second Statistics Panel off, so that simple films stay uncluttered.
5. As a trip author, I want the two panels never to overlap each other, the elevation overlay or photo cards, so that the film stays readable.
6. As a trip author, I want weather to be fetched automatically when I select a weather metric, so that I do not need a separate button.
7. As a trip author, I want to see Weather Sync progress per stage in a status line above the metric checkboxes, so that I know it is working and when it is done.
8. As a trip author, I want a Weather Sync to finish in seconds for a typical multi-day trip, so that I do not wait for it.
9. As a trip author, I want stages I add or trim to get weather automatically while a weather metric is selected, so that new stages get weather without fetching the old ones again.
10. As a trip author, I want a clear message and a Retry link when weather cannot be fetched now (daily quota used up, provider error), so that I know to try later and the editor does not keep retrying by itself.
11. As a trip author, I want to be told which stages cannot have weather (no timestamps or no GPS), so that I understand gaps.
12. As a trip author, I want to add temperature to a Statistics Panel, so that the film shows how hot or cold it was.
13. As a trip author, I want to add a weather conditions icon and label, so that the film shows sun, clouds, rain or snow.
14. As a trip author, I want to add wind speed with a direction arrow, so that the film shows headwinds and tailwinds.
15. As a trip author, I want to add precipitation, so that the film shows how much it rained.
16. As a trip author, I want weather values to follow the marker's time and place, so that a long day shows the weather changing along the route.
17. As a trip author, I want weather values to change smoothly between hours, so that the panel does not jump.
18. As a trip author, I want weather metrics in my chosen units (metric or imperial), so that they match the other metrics.
19. As a trip author, I want weather metrics to show a dash when there is no weather data for the current moment, so that the film never shows wrong data.
20. As a trip author, I want the weather metric options visible before any weather is fetched, so that I can discover the feature; ticking one fetches the weather.
21. As a trip author, I want my Server Render to show the same weather as my preview, so that the film matches what I approved.
22. As a trip author, I want my Local Export to show the same weather as my preview, so that both export paths match.
23. As a viewer of shared playback, I want to see the weather metrics the author chose, so that the shared trip tells the same story.
24. As a trip author, I want a Weather Sync started for one trip to reuse weather fetched for another trip on the same route and hour, so that it is fast and costs nothing extra.
25. As an operator, I want weather fetched only for trips whose author asked for it, so that the provider quota is spent on films.
26. As an operator, I want the weather provider key kept on the server, so that it never reaches a browser.
27. As an operator, I want no user data in the weather cache, so that the cache can be shared safely between users.
28. As an operator, I want the provider behind one interface, so that it can be replaced without touching the editor or the renderer.
29. As an operator, I want the provider credit shown wherever weather is shown, so that the provider's terms are met.
30. As an operator, I want a failed Weather Sync to leave existing cached weather intact, so that a retry only fetches what is missing.

## Implementation Decisions

### Statistics Panels

- The render spec replaces the single `statistics_panel` with `statistics_panels`: a list of
  at most two panel configs with distinct positions. Each config keeps today's fields.
- The render spec stays at version 2. The shared spec model and the web normalizer both
  upgrade a stored spec that has `statistics_panel` and no `statistics_panels` into a
  one-element list, so no database migration is needed. A new project starts with one
  panel at the top.
- The content hash of a render includes the spec dump, so stored specs hash differently
  after the upgrade and cached renders from before it are not reused once. This is
  accepted.
- The layout solver places the panels one after the other; the second panel avoids the
  first, the elevation overlay and photo cards with today's collision rules.
- The inspector shows one section per panel with an add and a remove control, limited to
  two panels.

### Weather metrics

- Four metrics join the Statistics Panel metric list: `weather-temperature`,
  `weather-conditions`, `weather-wind` and `weather-precipitation`. The `weather-` prefix
  keeps them apart from telemetry metrics.
- The timeline evaluator gains the weather state at the current moment, computed from the
  hourly samples of the active stage: temperature, wind speed and precipitation are
  linearly interpolated between the surrounding hours, wind direction is interpolated on
  the circle, and the condition switches at the hour boundary. After the last sample the
  values of that sample hold for up to one hour, so the end of a stage that does not fall
  on a full hour still shows weather.
- Formatting follows `units`: degrees Celsius, km/h and mm in metric; degrees Fahrenheit,
  mph and inches in imperial.
- Without a sample for the current moment the metric shows `--` with its unit, the same
  way missing heart rate does today. Hours without a cache row, including hours the
  provider did not return, are left out of the served weather and show `--`.
- Conditions come from the provider's icon field and map to a fixed icon set: clear,
  partly cloudy, cloudy, rain, snow, fog, wind, with day and night variants where the
  provider sends them. Unknown values show the cloudy icon. The visible label is the fixed
  name of that icon (Clear, Partly cloudy, Cloudy, Rain, Snow, Fog, Windy), never the
  provider's free text, so panel widths stay bounded and the layout estimator can size them.
- Wind shows the speed, the eight-point compass name of the direction it comes from (for
  example SW) and an arrow that points where the wind blows. The arrow is rotated against
  the map bearing, so it matches the map on screen when the camera rotates.
- Weather is shown only while the active stage has recorded timestamps. While the timeline
  data is loading or failed, the stage falls back to estimated clock times and the metrics
  show `--`.

### Weather Sync

- The editor page starts a Weather Sync by itself when all of these hold: an enabled
  Statistics Panel uses a weather metric, the server reports weather as available, no sync
  is queued or running, and at least one stage has no ready weather (never synced or
  `needs_sync`, for example after adding a stage or changing trims, or when a planned
  hour that has ended has no cache row). Stages that are skipped
  do not count. This covers ticking the checkbox and later stage changes while a weather
  metric stays selected.
- The editor starts at most one sync per change of the stages within one visit to the
  editor; the guard is not kept across visits, so opening the editor again can start one
  more sync. A failed sync (`quota_exhausted` or `provider_error`), a rejected start
  request (including a rate limit) and a sync that ended with stages still lacking weather
  are not started again until the user clicks Retry in the status line or the stages
  change. A failed sync loaded when the editor opens counts as the attempt for the stages
  as loaded. When a sync finishes, whether the editor saw it running or loaded it already
  finished, no start is considered until the weather reload that follows has completed, so
  the finished sync is judged on fresh weather; if it left stages without weather, this
  visit can start one more. The start logic and the polling live in an
  editor page hook that takes no playback state, so they stay off the 60 Hz path.
- A Weather Sync is a durable job for one project, stored in its own table with status
  (queued, running, succeeded, failed), per-stage progress (stages done and total), a
  short error code and timestamps. Only one active sync per project exists; starting a
  sync while one is active returns the active one.
- The existing ingest worker loop picks up queued syncs with `FOR UPDATE SKIP LOCKED` on
  each poll, so a sync starts within one poll interval.
- For each stage with timestamps and GPS, the sync derives sample hours from the stage's
  Silver telemetry, honouring trims: every full UTC hour from the hour at or before the
  first point to the hour at or after the last point. The sample position is the point
  closest in time to that hour, clamped to the first or last point at the ends. The
  final hour is dropped when it is the only sample of its UTC day, so one interpolation
  endpoint never bills a whole extra cell-day.
- Each sample maps to a cache key: latitude and longitude rounded to 0.25 degrees (about
  28 km north-south, less east-west) and the UTC hour. Longitude 180 and -180 share one
  key. Only rows written under the current method tag count as cached.
- The sync calls the provider once per missing cell and UTC day, with the cell coordinates,
  and stores the hours of that day that the cache lacks and that have ended as soon as
  the answer arrives, so a failed or interrupted sync keeps its progress. An hour the
  provider left out gets an empty row once it ended at least 6 hours before the fetch, so
  the day is complete and is not billed again; a younger missing hour and hours that have
  not ended are not stored. A day is queued only when it lacks a planned hour that has
  ended, and a sync never fetches a cell-day twice: a day with a current-tag row fetched
  at or after the creation of the sync is skipped by the later slices of that sync.
  Rows are inserted with a conflict-ignoring insert, so two workers fetching one day do
  not fail each other. A second stage in the same cell and day, in this or
  another sync, needs no new call. One day fetch is the unit of work for the time budget.
- The cell size is part of the stage plan fingerprint, so a change of the cell size marks
  every stored plan as `needs_sync`. A stage is also `needs_sync` while a planned hour that
  has ended has no cache row of the current tag (an empty row counts as present), and its
  cached rows are still served; hours that have not ended do not count. Cache rows carry a method tag in the provider
  column; rows with another tag are ignored and replaced when their day is fetched.
- A provider quota or rate-limit error ends the sync as failed with the code
  `quota_exhausted`; other provider errors end it with `provider_error`. Cached results
  stay.
- Stages without timestamps or without GPS are counted as skipped and listed in the sync
  result, and the editor shows a warning naming them.

### Weather cache

- One table holds the cache: latitude and longitude of the 0.25 degree cell and UTC hour
  as the key,
  then temperature in degrees Celsius, wind speed in km/h, wind direction in degrees,
  precipitation in mm, the provider condition and icon, the method tag (in the provider
  column) and the fetch time. An empty row (all values null) marks an ended hour that the
  provider did not return; it is never served to clients. The table has no user or project columns.
- Values are stored in metric units; conversion happens only for display.

### Weather provider

- A provider interface takes a point and a UTC day and returns the hourly weather records
  of that day, keyed by UTC hour, or raises a quota error or a provider error.
- The Visual Crossing adapter calls the Timeline API for that date with `include=hours`,
  `timezone=Z` and `unitGroup=metric`, and reads the hours of the first day, using
  `datetimeEpoch` as the UTC hour. A request bills 24 records, one per hour of the day,
  even when the trip needs only some of them.
- The key is read from `VISUAL_CROSSING_API_KEY` on the server and added to
  `.env.example` with an empty value. Without a key the weather metric checkboxes are
  disabled with an explanation.
- The free plan allows one request at a time, so the adapter sends requests one by one.

### API

- Start a Weather Sync for a project: returns the sync with its status and progress. It
  needs the project owner's session and the CSRF token, like other project writes, and is
  rate limited per user.
- Read the latest Weather Sync of a project: status, progress, error code and skipped
  stages. The editor page polls it every two seconds while the sync is active, whichever
  inspector tab is open, and reloads the Activity Weather when a sync has finished. A failed
  status request is retried with backoff; polling stops after repeated failures and the
  status line offers a retry.
- Read the Activity Weather of a project: hourly samples per stage, each with the UTC
  hour and the cached values. The editor and shared playback use it; the shared playback
  variant is served through the existing share access checks. It answers 404, with the
  same body as an unknown slug, when no enabled Statistics Panel of the shared project
  uses a weather metric.

### Rendered films

- When a render job is enqueued, the API resolves the project's Activity Weather for the
  stages in the film and stores it with the job, so later syncs do not change a queued
  film. Only an enabled Statistics Panel counts as using a weather metric: a disabled
  panel pins no weather and does not change the content hash. The resolved weather is part
  of the content hash only when a panel uses a weather metric, so other renders keep their
  hash. The hash covers the pinned samples of each stage and not its sync state, which
  changes with the clock.
- Enqueueing a Server Render whose spec uses weather is rejected with 409 while the
  project's Weather Sync is queued or running, because the film would freeze the hours
  delivered so far. The quote stays allowed. The export panel shows the message.
- The pinned weather is capped at 5000 hourly samples in total (about 1.2 MB of JSON). An
  enqueue above the cap is rejected with 422 and a message.
- The render manifest carries the resolved weather, the Render Bundle includes it for the
  remote Render Backend, and the render page feeds it to the timeline in the same shape the
  editor uses. The render page makes no weather request.
- Local Export uses the weather already loaded in the editor.

### Attribution

- Whenever a Statistics Panel shows a weather metric, a small caption "Weather data: Visual
  Crossing" is drawn directly below that panel in the stage, so it appears in the editor,
  shared playback and every exported film. It stays at least 10 px tall on screen when the
  panel is scaled down.
- The editor's status line and the share page show "Weather Data Provided by Visual
  Crossing" with a link to the provider.

### Status line

- The HUD tab shows one status line, above the metric checkboxes of the first enabled
  Statistics Panel that has a weather metric selected. Other panels show nothing about
  weather. With no weather metric selected the editor shows nothing about weather. There is
  no Fetch weather button.
- The line shows one state: "Fetching weather... N of M stages" with a progress bar while a
  sync is queued or running; "Weather fetched" after a successful sync or when weather is
  loaded and no stage needs weather; "N stages still need weather" with a Retry link after
  a succeeded sync that left stages needing weather; "Weather limit reached, try again
  later" with a Retry link after a quota error; "Weather could not be fetched" with a Retry
  link after a provider error or a rejected start request. When the start request is
  rejected as rate limited (429), the line shows the server's message, or "Weather requests
  are limited, try again later", with a Retry link. A start failure message disappears once
  a later sync succeeds.
- Below the state it lists the skipped stages by name with the reason (no timestamps or
  GPS, longer than 14 days, track could not be read), without Retry, and shows the credit
  "Weather Data Provided by Visual Crossing" with a link. A failed status request shows
  "The weather status could not be loaded." with its own Retry link.
- When the server reports weather as unavailable, the weather metric checkboxes that are
  not ticked are disabled in every panel and the status line, shown once in the first panel
  that has a weather metric or else the first panel, explains that weather is not
  configured on this server. Ticked weather metrics stay enabled so that they can be removed.

## Testing Decisions

- Tests check behaviour through public interfaces, not internals: HTTP responses, rows a
  user can observe through the API, rendered panel output and evaluated timeline state.
- Proposed seams:
  - API HTTP endpoints for Weather Sync and Activity Weather, with a fake provider injected
    through the provider interface and a real PostgreSQL database. Prior art: the API tests
    for ingest jobs and library enrichment.
  - The shared render spec model for the panel list upgrade. Prior art: the telemetry
    package schema tests.
  - Render job creation for weather pinning and the content hash. Prior art: the Marked
    Trails render pinning tests.
  - The web timeline evaluator for weather interpolation, and the Statistics Panel and
    layout solver for two panels. Prior art: the existing timeline and layout tests.
  - The Visual Crossing adapter against a recorded response, with no network call.
  - The HUD tab with the editor page's weather hook and a mocked API client: automatic
    start rules, no restart after a failure, status line texts and placement, and disabled
    checkboxes when weather is unavailable.

## Out of Scope

- Backfill of weather for the whole Activity Library and any scheduled weather sync.
- Weather forecasts and weather for planned routes.
- Temperature correction for altitude and any other change to provider values.
- More weather metrics (humidity, cloud cover in percent, feels-like temperature, gusts).
- Weather-based map effects (rain or snow particles, sky colour).
- A paid Visual Crossing plan; the free plan is used until an operator changes the key.

## Further Notes

- Visual Crossing terms require the credit next to weather data on plans below Corporate.
- One cell and UTC day costs 24 records. A three-day hiking trip crosses about 5 to 6 cell
  and day pairs, so a first sync costs 120 to 144 records. The free plan's daily
  record limit covers only a few such first syncs per day, so a paid Metered plan is
  advised for production. The shared cache makes repeated syncs and trips over the same
  cells and days free.
