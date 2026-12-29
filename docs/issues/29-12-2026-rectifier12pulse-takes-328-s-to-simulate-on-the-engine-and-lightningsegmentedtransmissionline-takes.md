---
title: Rectifier12pulse takes 328 s to simulate on the engine, and LightningSegmentedTransmissionLine takes 86 s to causalize
status: open
area: sim
owner: null
filed: 2026-12-29
kind: story
scope: "?"
verify: probe
---

## Measured
2026-12-29, engine, one process, on a machine that was slowed down for heat (2.6 to 3.6 of
4.9 GHz).

- `Modelica.Electrical.Machines.Examples.Transformers.Rectifier12pulse`: load 0.3 s, flatten
  0.1 s, causalize 7.4 s, simulate 328.5 s. 7 states, 751 variables. It finishes with no error.
  `scripts/reach.py` stops the simulate stage at 120 s.
- `Modelica.Electrical.Analog.Examples.Lines.LightningSegmentedTransmissionLine`: load 0.3 s,
  flatten 0.6 s, causalize 86.2 s. 401 states, 5096 variables. `scripts/reach.py` stops the
  causalize stage at 60 s. The start then stops like `DemonstrateLightning` (own issue).

Where the 328.5 s and the 86.2 s go is not measured: no profile was taken.

## Done
A profile of each says which function takes the time. `scripts/reach.py --electrical --backend
engine` lists neither example under "reach a time limit of the measurement".