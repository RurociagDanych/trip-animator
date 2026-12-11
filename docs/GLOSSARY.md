# Glossary

> Purpose: Define the domain language of Trip Animator: activity library, playback, render execution, credits and map terms.
> Audience: contributors, reviewers
> Last reviewed: 2026-12-08

Context: Activity Library

Sections:

- Language
- Trip Playback
- Render Execution
- Rendering & Credits
- Map

The personal activity-history area of Trip Animator. The English product name is provisional.

## Language

**Activity Library**:
A user's private collection of sporting activities, explored through search, a map, and statistics.
_Avoid_: Atlas, import screen

**Historical Import**:
The initial collection of a user's available activity history from a connected provider.
_Avoid_: Import all (when only a bounded batch is imported)

**Library Activity**:
A single sporting session in a user's activity history, whether or not it has a geographic track or is used in a trip. Using it in several projects does not create additional library activities.
_Avoid_: Trip, stage

**Atlas**:
The view of curated trips and journeys prepared in the portal, rather than the user's entire sporting history.
_Avoid_: Activity Library, training history

**Project-local Split**:
A division of an activity's material into segments for one trip or animation project. It does not divide the library activity or change its use in other projects.
_Avoid_: Splitting the library activity

**Daily Sync**:
The automatic background Strava synchronization that refreshes a user's Activity Library once per rolling 24-hour interval after the last completed sync.
_Avoid_: 30-minute poll, hourly sync, scheduled backfill

**Login Sync**:
An automatic Strava synchronization started when a user signs in (incremental, or a Historical Import for users without history), bounded by a short cooldown after a completion or failure and independent of the Manual Sync Budget.
_Avoid_: Session sync, page-load sync

**Manual Sync Budget**:
The per-user rolling hourly allowance limiting how many times a user may manually start a Strava Activity Library synchronization.
_Avoid_: Strava rate limit (the upstream provider quota), API throttle

**Gold Input Fingerprint**:
A digest of the stage Silver references a user's Gold build reads (project id, stage id and Silver object key of every stage with Silver) plus the Gold schema version. A user's Gold is rebuilt when it differs from the value stored with the last build.
_Avoid_: fingerprint (alone: Weather Sync and Library reuse verification use other fingerprints)

## Trip Playback

**Cinematic Photo Stop**:
A moment in a trip film when the route marker stops, the map zooms in and gives way to one or more full-frame photos, and the journey resumes after the return to the map.
_Avoid_: Cinematic Ken Burns (a photo card style)

**Photo Group**:
A sequence of route photos shown in a single Cinematic Photo Stop because each consecutive pair is within the chosen marker travel-time threshold.

**Statistics Panel**:
One configurable on-screen readout of live trip metrics during playback; a trip film shows at most two, one at the top and one at the bottom.
_Avoid_: HUD (a HUD slot is a screen position, not a panel), stats overlay

**Elevation Chart**:
A small elevation profile of the whole trip shown inside one Statistics Panel, marking the current position, elevation and grade during playback.
_Avoid_: Elevation curtain (the 3D wall under the route), mini-chart

**Stage Chapter Card**:
A short title card shown when a stage begins, naming the day and the stage's distance and elevation gain.
_Avoid_: Chapter, stage title, finale poster (shown once at the end of the trip)

**Activity Weather**:
The hourly weather conditions along a route at the times and places the user actually passed, as reconstructed from historical weather data.
_Avoid_: Forecast, weather history (implies a location's archive, not the route's)

**Weather Sync**:
A retrieval of Activity Weather for the stages of one trip, started automatically when a weather metric is selected in a Statistics Panel, with visible progress.
_Avoid_: Weather backfill, weather import

**Climb**:
A continuous uphill section of a stage, detected from its elevation profile and rated with a climb category (HC, Cat 1 to Cat 4).
_Avoid_: Ascent, segment

**Climb Summit**:
The highest point of a Climb, a position on the route with no name of its own.
_Avoid_: Peak (a named mountain, not a route point), top

**Summit Name**:
The name of the mapped peak, mountain pass or saddle that a Climb Summit reaches; a Climb without one has no Summit Name.
_Avoid_: Climb name (the generated "Climb 3 (1234m)" fallback), peak name

## Render Execution

**Render Backend**:
A pluggable execution target responsible for turning a queued render job into an output video and thumbnail.
_Avoid_: Worker mode, cloud flag, render driver

**Render Bundle**:
An immutable, self-contained package of a serialized render manifest and its required photo assets staged for a remote render backend.
_Avoid_: Job payload, render zip, manifest dump

**Remote Execution**:
A single backend-managed render run tracked against a render job via an opaque backend reference.
_Avoid_: Lambda job, cloud task, pipeline run

## Rendering & Credits

**Local Export**:
An MP4 trip film rendered directly in the user's browser without server compute or credit consumption.
_Avoid_: Client render, browser render

**Server Render**:
An asynchronous MP4 trip film generated by backend rendering infrastructure and billed in Render Credits.
_Avoid_: Cloud export, backend render

**Render Credit**:
A prepaid usage unit spent to run a Server Render, proportional to the render's output parameters.
_Avoid_: Token, coin, render point

**Credit Voucher**:
A redeemable code that grants a fixed amount of Render Credits to a user's balance.
_Avoid_: Invite code, promo token, coupon

**Credit Ledger**:
An append-only record of all Render Credit grants, debits, refunds, and manual adjustments from which a user's balance is derived.
_Avoid_: Credit counter, wallet table, balance log

## Map

**Marked Trail**:
A hiking, cycling or MTB trail that is signposted in the terrain and recorded in OpenStreetMap as a named or numbered route, shown on the map as context for a trip.
_Avoid_: Outdoor Trail, route (reserved for the user's own track), path

**Contour Lines**:
Elevation isolines with metric height labels drawn over a map style from digital elevation data to show terrain steepness and altitude.
_Avoid_: Terrain overlay, elevation lines, isolines

**Hillshade**:
A shaded-relief raster layer simulating light and shadow across terrain slopes over a map style.
_Avoid_: 3D terrain, topo relief (the map style preset), relief overlay

**3D Terrain**:
Three-dimensional mesh displacement of the map surface driven by digital elevation data, independent of Hillshade and Contour Lines.
_Avoid_: Hillshade, terrain overlay
