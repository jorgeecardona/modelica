---
title: State events make the 178-state vowel model take 37 to 40 s per simulated second
status: open
area: sim
owner: null
filed: 2026-12-28
needs:
  - MO-6
kind: story
scope: M
verify: test
---

## Measured
2026-12-28, tolerance 1e-6, a 0.05 s run: 837 events (about 16,700 per simulated second), 20,284 steps, 832 Jacobians. That is about 24 steps per event. The model is `mouth.modelica(u)` in the ml-research-ideas repo, `projects/lingua/experiments/02_mouth_model`.

## Inferred
Each event restarts the stepper with a new Jacobian and a small first step (`engine/src/radau.rs:1457`). No measurement isolates this.

## Done
A copy of the model is in this repo. 1 simulated second takes under 15 s on one core, and the output is within 1e-5 of a run at tolerance 1e-8. That measurement is the proof of MO-6.