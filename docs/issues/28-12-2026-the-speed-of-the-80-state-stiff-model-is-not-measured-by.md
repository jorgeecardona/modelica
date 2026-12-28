---
title: The speed of the 80-state stiff model is not measured by a test, and the docs do not name a backend for it
status: done
area: sim
owner: brave-robocop-4a2f6
filed: 2026-12-28
fixed_in: 7742f5e22d4fbf5305c1beb9ac320e28472e9687
needs:
  - MO-2
kind: story
scope: S
verify: test
---

## Measured
2026-12-28, engine built from source, 4 cores: the current 178-state vowel model of GitLab issue 4 takes 37 to 40 s per simulated second at tolerance 1e-6. The 78 to 80 state model of the issue was not re-run.

## Done
A stiff model of about 80 states with state events is in this repo. A measurement shows 1 simulated second in under 60 s on one core and is the proof of MO-2. `docs/engine.md` says which backend to use for it.