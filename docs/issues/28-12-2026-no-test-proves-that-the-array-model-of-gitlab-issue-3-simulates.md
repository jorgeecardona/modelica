---
title: No test proves that the array model of GitLab issue 3 simulates
status: done
area: sim
owner: brave-robocop-4a2f6
filed: 2026-12-28
fixed_in: 0d76e8d3c72e2833ff57fa94076d5066a015b7d6
needs:
  - MO-1
kind: story
scope: S
verify: test
---

## Measured
The `Tube` model in GitLab issue 3 (array variables, `for` equations, array bindings) simulates with N=5 and N=40 (2026-12-28). `tests/test_array_equation.py`, `tests/test_array_binding_expr.py` and `tests/test_flatten_arrays.py` cover parts. MO-1 has no proof, so the board shows HOLE.

## Done
A test simulates the `Tube` model, compares it with a scalar model written by hand, and is listed as the proof of MO-1.