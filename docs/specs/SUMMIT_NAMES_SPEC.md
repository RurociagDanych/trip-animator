# Summit Names

> Purpose: Specify Summit Names: the OpenStreetMap reference file, how Climbs get a Summit Name, and how films and the share page show it instead of the climb category.
> Audience: contributors, reviewers.
> Last reviewed: 2026-11-30.

- Problem Statement
- Solution
- User Stories
- Implementation Decisions
- Testing Decisions
- Out of Scope
- Further Notes

Status: Draft. Decisions are recorded in [ADR 0004](../decisions/0004-summit-names-from-osm.md), whose
matching rule was revised on 2026-11-30. Delivered so far: extraction and publication in the Marked Trails build (`summit_names.parquet` per build and four `summit_*` fields in `current.json`, see [Marked Trails spec](MARKED_TRAILS_SPEC.md#publication)), reading Summit Names, matching a Climb Summit, existing projects, render pinning, the API and manifest field and the dbt models. The films and the share page (PR #87) are not merged yet.

## Problem Statement

A trip film marks every reached Climb with its climb category. The map pin shows only
"Cat 3" or "HC", the climb callout and the camera label put the category before the name,
and the share page lists it next to the name. Viewers recognise a mountain by its name, not
by a score computed from distance and gradient. The names that exist today come from a
built-in list of 70 mountain passes, two of them in Poland, so most Climbs carry a generated
name such as "Climb 3 (1234m)" that says nothing to a viewer.

## Solution

Films and the share page show the Summit Name of a Climb, the name of the mapped peak,
mountain pass or saddle at its highest point, and no longer show the category. Names come
from OpenStreetMap through the existing Marked Trails build, so they cover Europe and use
the local name, as on a signpost. A Climb without a Summit Name stays out of the film: no
pin, no callout and no camera label. The share page still lists it with its summit
elevation, because the list is used to seek the film. The editor keeps showing categories.

## User Stories

1. As a viewer of a trip film, I want each climb pin to show the name of the peak or pass, so that I know which mountain the rider reached.
2. As a viewer, I want the climb callout to show the peak or pass name and its elevation, so that I can follow the story of the climb.
3. As a viewer, I want no "Cat 3" or "HC" labels in the film, so that the film does not show jargon.
4. As a viewer, I want unnamed climbs to stay out of the film, so that the map is not cluttered with generic labels.
5. As a trip author, I want road climbs that end on a pass to show the pass name, so that cycling films name the col, not a nearby summit.
6. As a trip author, I want hiking climbs that end on a summit to show the peak name, so that hiking films name the mountain.
7. As a trip author, I want a nearby peak that my route did not reach to be ignored, so that the film never names the wrong mountain.
8. As a trip author, I want names in the local language, so that they match the signposts and maps of the area.
9. As a trip author, I want my existing projects to get Summit Names without any action, so that I do not have to re-import trips.
10. As a trip author, I want the editor to keep showing climb categories, so that I can still judge how hard each climb was.
11. As a trip author, I want long names cut cleanly with an ellipsis, so that labels never overflow or overlap other overlays.
12. As a trip author, I want pin labels that do not overlap each other, with the harder climb winning, so that dense mountain routes stay readable.
13. As a trip author, I want a pin label hidden while the callout of the same climb is shown, so that the name does not appear twice.
14. As a trip author, I want the same names in the editor preview, Local Export, Server Render and shared playback, so that every output tells the same story.
15. As a share page viewer, I want to see every climb in the list, named when a name exists and with its summit elevation otherwise, so that I can jump to any climb.
16. As a trip author outside Europe, I want films to keep working without climb pins, so that missing name coverage never breaks a render.
17. As an operator, I want Summit Names built and published together with the Marked Trail tiles, so that there is one build to run and one data date.
18. As an operator, I want a build with a broken or much smaller Summit Names file to be rejected, so that films never lose names because of a bad build.
19. As an operator, I want the app to keep working without any published Summit Names, so that development and fresh installs need no build.
20. As a contributor, I want one shared width estimate for climb labels in the layout and the export, so that exported films never clip a name.

## Implementation Decisions

### Summit Name data

- Source: OpenStreetMap nodes tagged `natural=peak`, `natural=saddle` or
  `mountain_pass=yes` that have a `name`. Ways and areas are ignored; over 99% of these
  features are nodes (taginfo, 2026-11-30).
- Each feature keeps its OSM node id, `name` as is, a kind (`peak`, `saddle` or `pass`;
  `mountain_pass=yes` makes it a pass even when it is also a saddle), latitude, longitude
  and elevation in metres from `ele` when it parses as a number, otherwise empty.
- The file is one Parquet file, `summit_names.parquet`, deduplicated by node id because
  border features appear in two country extracts.

### Build and publication

- The Marked Trails build runs a second osmium `tags-filter` on every country extract
  while the extract is on disk, keeps the nodes above, converts them to rows and deletes
  the filtered file. No extract is downloaded twice, so the peak disk estimate of the
  build does not change.
- The Summit Names file is written into the same immutable build prefix as the PMTiles
  file, so one build id covers both. `current.json` gains `summit_name_count` and the
  checksum and size of the file; readers ignore unknown keys, so older readers keep working.
- Validation before the pointer switch adds: the file has at least one row and its row
  count is within 20% of the current build's `summit_name_count`. The first build that
  has Summit Names is checked only for being non-empty. A failure leaves `current.json`
  unchanged and fails the DAG run, as for the tiles.

### Reading Summit Names

- One loader in the shared telemetry package returns the Summit Names of a build: it reads
  `current.json` from the Marked Trails base URL (the setting the API already has), or
  takes a pinned build (id, size and SHA-256), downloads the file of that build once into a
  local cache keyed by build id, and keeps at most 3 files, evicting the least recently used
  one and never one in use (peak footprint: 3 files plus one temporary download). The
  pointer is re-read at most every 10 minutes per process.
- The loader never holds a lock over network I/O and a request thread never waits for a
  download: the pointer and new files are read by one background refresh, single-flight per
  build id, with total deadlines. Callers get the newest verified build in memory; before the
  first one is verified they get no names and must not store what they compute. Size and
  SHA-256 from the pointer or the pin are checked on download and on every cached file, a
  failed download of the current build backs off from 60 s to 10 min (a pinned load makes 3 attempts with 1 s and 2 s pauses instead), and a pointer with another `schema_version`
  gives no features. A 404 pointer keeps the last good build and logs a warning. A build
  folder records the verified size and SHA-256 next to the file; at start and whenever the
  pointer cannot be read, the newest build whose file still matches that record is adopted
  from disk without any download, so a store that is down does not remove names the service
  already has. The record, not the pointer, vouches for an adopted build; that relies on
  build ids never being reused. A pointer whose build id
  is not valid for a render pin is rejected with the same check. A pinned load that fails for
  any reason other than a missing file (404 or 403) raises a retryable error with a clear
  message instead of returning no names.
- The local cache is a per-user directory, or a volume in compose, never a shared `/tmp`.
- Without a base URL, a published build or a Summit Names file in the build, the loader
  returns no features and the app shows no Summit Names. This is not an error.
- The built-in list of 70 mountain passes and its `mountain_passes.parquet` reference file
  are removed.

### Matching a Climb Summit

- Candidates are the features within 500 m (great-circle distance) of the Climb Summit. The stage
  track must pass within 150 m of the feature, measured from the feature to the nearest point of
  the track segments of the Climb, from its start to 1 km after its end, for every kind. A peak
  that has an elevation also needs `abs(ele_m - summit elevation) <= 30 m`; passes and saddles
  have no elevation check because they lie on the road. The feature closest to the track wins.
  Ties go to a pass, then a saddle, then a peak. The owner measured these thresholds on 75 real
  climbs (see the ADR); they are named constants in one module of the telemetry package.
- The Climb keeps its current `name` for the editor: the Summit Name when there is one,
  otherwise the generated "Climb 3 (1234m)". A new nullable field `summit_name` carries
  the Summit Name alone; films and the share page read only this field. The full field
  name is used everywhere because `name` already means the editor label.
- The same rule runs in the Python Climb detection used by the API and the worker, and in
  the dbt Climb model, which reads the file through the same loader before a dbt run. The
  segment that crosses the 1 km tail is cut at exactly 1 km on both sides, and track points
  without a finite coordinate are skipped (staging in dbt), so their neighbours join into one
  segment on both sides.
- `fct_climbs` stores the build id of each row. An incremental run also renames the stages
  whose stored id differs from the current one, so unchanged stages get a new build too.
- The stage geo context `passes` list becomes the Summit Names of the stage's Climbs whose
  kind is pass or saddle, instead of every listed pass in a 2.8 km box around the route.

### Existing projects

- The per-stage events cache records the Summit Names build id it was computed with. A
  cached entry older than the build the process serves (build ids sort by date, then by the
  same-day number), or without one while a build exists, is recomputed on its next read,
  so existing projects get Summit Names the first time they are opened after a new build.
  A newer entry is kept and never overwritten, so two processes on different builds do not
  undo each other. A stage split while no build is known drops the events entry of the first
  part, so it is recomputed on read. No migration or batch job is needed. Because a process
  reads the pointer at most every 10 minutes, the editor can show a newer build than a render
  pinned up to 10 minutes earlier in another process (or longer while a download backs off);
  the film then names climbs from the older build.
- Every Server Render with climb callouts pins the build the editor is served (id, size and
  SHA-256) when it is quoted or enqueued, whether or not trail types are selected. The pin
  is part of the render content hash, so a new build never reuses an older film. The worker
  uses the pinned file and falls back to the current build, with a log line, only when the
  file is gone from the store (404 or 403), and fails the attempt when the current build is
  still pending; any other failure to load it fails the attempt after 3 in-loader attempts,
  so the job is retried by the queue; a job enqueued before any build existed has no pin and gets no names.

### API and manifest

- The Climb highlight in the API, the render manifest and the web types gain
  `summit_name: string | null`. `category` and `name` stay unchanged.

### Films and share page

- Map pin: drawn only for Climbs with a Summit Name. Its label is the Summit Name cut to
  18 characters with an ellipsis, and it is hidden while the callout of the same Climb is
  visible. When two pin labels overlap, the label of the harder Climb by category stays
  (HC, then Cat 1 to Cat 4; ties go to the earlier Climb) and the other pin shows only its
  dot.
- Climb callout: shown only for Climbs with a Summit Name, with the mountain icon, the
  Summit Name and the summit elevation; the category is removed. Its width follows the
  name, from 136 to 200 px, and a longer name ends with an ellipsis. One width estimate is
  shared by the layout solver and the export.
- Camera keyframes: Climbs keep their camera moves. The labels become the Summit Name, and
  a Climb without one gets no label.
- Share page: the climb list shows the Summit Name and summit elevation, or only the summit
  elevation for an unnamed Climb; the category is removed.
- The editor (chart bands, playback dock, inspector) keeps categories and `name`.
- Attribution: Summit Names are OpenStreetMap data, already credited by the
  "(c) OpenStreetMap contributors" map attribution in the editor, shared playback and films.

## Testing Decisions

Good tests here check behaviour through public entry points with small fixture files, not
private helpers. The seams below have tests.

- Climb detection with a fixture Summit Names file: a feature 140 m from the track matches and
  one 160 m away does not, a feature more than 500 m from the Climb Summit is ignored, a peak
  40 m higher than the summit does not match, a pass or saddle with a large elevation
  difference still matches, the feature nearest to the track wins, ties go to pass, then
  saddle, then peak, a track that returns past the feature after the 1 km tail is ignored, and
  no file gives no Summit Name with the generated `name`. Prior art: the climb tests in the
  telemetry package.
- Marked Trails build with the fake tool runner: the second filter runs once per country,
  duplicates across countries collapse, and validation rejects an empty or 20% smaller
  file and leaves `current.json` unchanged. Prior art: the pipeline and regional tests of
  the Marked Trails package.
- API highlights: a cached events entry with an older build id, or none while a build exists,
  is recomputed, one with the current id is reused, and one is kept when no build is known.
  Prior art: the project highlight API tests.
- Server Render: the pin is taken at quote and enqueue time before any row lock and changes
  the content hash, the manifest uses the Summit Names of the pinned build (verified by its
  checksum) and falls back to the current build when that file is gone. Prior art: the worker manifest tests.
- dbt: the Climb model and the Python detection give the same Summit Names, and the same
  stage geo context `passes`, for the same fixture (including a NaN track point), and the dbt
  vars equal the Python thresholds. An Airflow run that can load no build keeps the stored
  names and renames nothing. Prior art: the DuckDB and dbt tests in the telemetry package.
- Web layout: a property test over every export resolution (landscape, square and
  portrait) with all overlay kinds present and long Summit Names, plus an old-vs-new
  comparison for Climbs with short names. Canvas and director tests for unnamed Climbs (no
  pin, no callout, no label) and for the pin label overlap rule. Prior art: the layout,
  canvas and director tests of the web app.

## Out of Scope

- Summit Names outside the Europe coverage of the Marked Trails build.
- Translated names (`name:pl`, `name:en`) and interface-language dependent names.
- Editing or overriding a Summit Name by hand.
- Peaks mapped as ways or areas.
- Changes to the editor's climb display.

## Further Notes

- OpenStreetMap holds about 1.12 million `natural=peak`, 81 thousand `natural=saddle` and
  40 thousand `mountain_pass=yes` features worldwide, named or not (taginfo, 2026-11-30).
  The size of the Europe file is not measured yet.
- The 500 m, 150 m and 30 m thresholds come from the owner's measurement on 75 real climbs; the
  original 300 m and 100 m thresholds are kept in the ADR as the first decision.
