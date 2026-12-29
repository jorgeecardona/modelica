---
title: The benchmark does not run the engine, so the error against tolerance is measured for HIRES only
status: done
area: verify
owner: null
filed: 2026-12-28
fixed_in: "1415443"
needs:
  - MO-7
kind: story
scope: S
verify: test
---

## Measured
`scripts/bench.py` sweeps SciPy methods only (`SCIPY = ("Radau", "BDF", "LSODA")`). Run by hand on 2026-12-28, the engine's HIRES error is 4 to 12 times `tolerance` from 1e-4 to 1e-10. E5, Robertson and VanDerPol are not checked.

## Done
`moon run :bench` includes the engine. HIRES, E5, Robertson and VanDerPol have an error of at most 20 times `tolerance` from 1e-4 to 1e-8, and the docs show the table.