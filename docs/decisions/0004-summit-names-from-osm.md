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
- A Climb without a Summit Name gets no map pin in the film.
- A Summit Name is the name of a mapped peak, mountain pass or saddle at the Climb Summit;
  passes and saddles count because a road climb usually ends on a pass.
- Summit Names come from OpenStreetMap (`natural=peak`, `natural=saddle`,
  `mountain_pass=yes` with a name), extracted by the same country-by-country Geofabrik
  build that produces the Marked Trail tiles, into a reference file that the Climb model
  reads. The lookup is part of the data pipeline, so renders never need the network.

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
- The reference file must be rebuilt to pick up new names, like the Marked Trail tiles.
