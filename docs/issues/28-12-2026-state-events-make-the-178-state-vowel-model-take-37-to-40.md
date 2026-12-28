---
title: State events make the 178-state vowel model take 37 to 40 s per simulated second
status: in-progress
area: sim
owner: brave-robocop-4a2f6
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

`tests/data/VocalTract180.mo` stands in for the model (the original is not copied): 180 states,
20 threshold relations on the flows. A 0.1 s run at tolerance 1e-6 on the engine takes 24 s of CPU
per simulated second, with 17,280 events, 1,698 Jacobians, 24,857 steps and 5,820 rejected steps
per simulated 0.1 s (2026-12-28).

Experiment on the stand-in, not committed: keeping the Jacobian and the step size across events
(`engine/src/radau.rs`, event restart) gives 20.9 s instead of 24.5 s per simulated second,
19 Jacobians instead of 1,698 and 501 rejected steps instead of 5,820. So the Jacobian is not
the main cost. Not measured yet: the split between factorisation, solve and `rhs`.

Accuracy at 1e-6 against a run at 1e-8 today, max difference over the peak of the 1e-8 signal:
5e-4 for `pRad`, 5e-5 for `p[45]` and `u[45]`.

## Done
On `tests/data/VocalTract180.mo`, 1 simulated second at tolerance 1e-6 takes under 15 s on one core.
Against a run at 1e-8, the maximum difference over the peak of the 1e-8 signal is at most 1e-3 for
`pRad` and 1e-4 for `p` and `u`. That measurement is the proof of MO-6.
