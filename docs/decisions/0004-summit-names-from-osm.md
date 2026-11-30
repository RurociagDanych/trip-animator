# 0004 Summit Names from OpenStreetMap instead of climb categories in films

> Purpose: Record where Summit Names come from and why films show them instead of climb categories.
> Audience: contributors, reviewers
> Last reviewed: 2026-11-30

Sections:

- Context
- Decision
- Considered options
- Consequences

## Context

Trip films label each reached Climb with its climb category (HC, Cat 1 to Cat 4): the map
pin shows only the category, the climb callout and the camera keyframe label put it before
the name, and the share page lists it next to the name. Viewers of a film recognise a
mountain by its name, not by a score computed from distance and gradient.

Climb names come from a built-in list of 70 mountain passes, mostly in France, Switzerland
and Italy, two of them in Poland. Every other Climb gets a generated name such as
"Climb 3 (1234m)", so replacing the category with today's name would show generated names
on most routes.

## Decision

- Films and the share page show the Summit Name instead of the climb category. The
  category stays in the data model, the API and the editor, where it rates and colours
  climbs.
- A Climb without a Summit Name gets no map pin in the film and no climb callout. The
  camera keyframe at the Climb stays, without a label. The share page still lists it, with
  the summit elevation only, because the list is used to seek the film.
- A Summit Name is the name of a mapped peak, mountain pass or saddle at the Climb Summit;
  passes and saddles count because a road climb usually ends on a pass.
- A feature matches when it is within 300 m of the Climb Summit and, if it has an elevation
  tag, its elevation is within 100 m of the summit elevation; the nearest match wins. The
  OSM `name` tag is used as is, in the local language, independent of the interface
  language.
- Summit Names come from OpenStreetMap (`natural=peak`, `natural=saddle`,
  `mountain_pass=yes` with a name), extracted by the same country-by-country Geofabrik
  build that produces the Marked Trail tiles, and published in the same build prefix, so
  one build id covers both. The API, the render worker and the dbt run load the file of a
  build once and cache it locally. Climb Summits are matched while Climbs are computed.
  Renders in the browser never need the network; the render worker loads the pinned file
  before the render starts.
- Coverage is the Europe of that build. The built-in list of 70 passes is removed.
- The pin label shows the Summit Name cut to about 18 characters, hidden while the same
  Climb's callout is visible; when two pin labels overlap, the harder Climb (by category)
  keeps its label. The callout width follows the name, from 136 to 200 px, estimated by one
  function shared by the layout and the export.
- Cached Climbs remember the build they were computed with and are recomputed on their next
  read after a newer build, so existing projects get Summit Names without user action.

**Revised 2026-11-30.** The owner replaced the matching rule above after measuring 75 real
climbs: the true matches were 6 m (pass), 25 m (saddle), 99 m and 142 m (peaks) from the
track, and the false names 217 to 342 m. The 300 m and 100 m text above is kept as the
original decision; the rule in force is:

- Candidates are the features within 500 m of the Climb Summit.
- The stage track must pass within 150 m of the feature (point-to-segment distance over the
  track segments of the Climb, from its start to 1 km after its end), for every kind.
- A peak with an elevation tag also needs `abs(ele - summit elevation) <= 30 m`. Passes and
  saddles have no elevation check, because they lie on the road.
- The feature closest to the track wins; ties go to a pass, then a saddle, then a peak.
- The thresholds are named constants in `trip_telemetry.summit_names`; the dbt project carries
  the same values as vars, and a test keeps both equal.

## Considered options

- Keep the built-in pass list only: no work, but most Climbs would stay unnamed.
- Online lookup (Overpass API or Nominatim) during a sync: no build step, but the public
  instances have usage policies that do not fit a commercial product's traffic, and every
  sync would depend on a third-party service.
- OpenStreetMap extract through the existing Geofabrik build: chosen. It reuses a build
  that already downloads the extracts, and the data is under ODbL, whose attribution the
  product already shows for map data.

## Consequences

- Summit Names are only as complete as OpenStreetMap; unnamed features give no name.
- Climbs outside Europe have no Summit Name, so films there show no climb pins or callouts.
- The reference file must be rebuilt to pick up new names, like the Marked Trail tiles.
