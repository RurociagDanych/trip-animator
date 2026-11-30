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

Status: Draft. Decisions are recorded in [ADR 0004](../decisions/0004-summit-names-from-osm.md). Delivered so far: extraction and publication in the Marked Trails build (`summit_names.parquet` per build and four `summit_*` fields in `current.json`, see [Marked Trails spec](MARKED_TRAILS_SPEC.md#publication)). The loader, the matching and the API and render changes are not implemented.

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
  takes a pinned build id, downloads the file of that build once into a local cache keyed
  by build id, and keeps at most the current and the previous file. The pointer is
  re-read at most every 10 minutes per process.
- Without a base URL, a published build or a Summit Names file in the build, the loader
  returns no features and the app shows no Summit Names. This is not an error.
- The built-in list of 70 mountain passes and its `mountain_passes.parquet` reference file
  are removed.

### Matching a Climb Summit

- A feature matches a Climb when it is within 300 m (great-circle distance) of the Climb
  Summit and, if the feature has an elevation, it is within 100 m of the summit elevation.
  The nearest match wins. Ties go to a pass, then a saddle, then a peak.
- The Climb keeps its current `name` for the editor: the Summit Name when there is one,
  otherwise the generated "Climb 3 (1234m)". A new nullable field `summit_name` carries
  the Summit Name alone; films and the share page read only this field. The full field
  name is used everywhere because `name` already means the editor label.
- The same rule runs in the Python Climb detection used by the API and the worker, and in
  the dbt Climb model, which reads the file through the same loader before a dbt run.
- The stage geo context `passes` list becomes the Summit Names of the stage's Climbs whose
  kind is pass or saddle, instead of every listed pass in a 2.8 km box around the route.

### Existing projects

- The per-stage events cache records the Summit Names build id it was computed with. A
  cached entry with another build id, or without one while a build exists, is recomputed
  on its next read, so existing projects get Summit Names the first time they are opened
  after a new build. No migration or batch job is needed.
- A Server Render uses the Summit Names of the Marked Trails build pinned in its render
  job, so a render matches the build the editor saw when it was enqueued; without a pin it
  uses the current build.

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
private helpers. The seams below are proposed.

- Climb detection with a fixture Summit Names file: a peak at 250 m matches, one at 350 m
  does not, an elevation 150 m off does not match, the nearest of two wins, a pass wins a
  tie, and no file gives no Summit Name with the generated `name`. Prior art: the climb
  tests in the telemetry package.
- Marked Trails build with the fake tool runner: the second filter runs once per country,
  duplicates across countries collapse, and validation rejects an empty or 20% smaller
  file and leaves `current.json` unchanged. Prior art: the pipeline and regional tests of
  the Marked Trails package.
- API highlights: a cached events entry with an older build id is recomputed, one with the
  current id is reused. Prior art: the project highlight API tests.
- dbt: the Climb model and the Python detection give the same Summit Names for the same
  fixture. Prior art: the DuckDB and dbt tests in the telemetry package.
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
- The 300 m and 100 m thresholds are not measured yet.
