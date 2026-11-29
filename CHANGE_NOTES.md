# Planar reflection pass fixes

## Implementation

- `mirror_camera` reflects the camera position and both the forward and up
  vectors across the current plane, reports the signed distance, and sets
  `winding = -1`.
- The projection basis preserves the reflected right axis for that reversed
  handedness, so the image is not mirrored left-to-right. The oblique
  projection is rebuilt on every call from the current mirrored camera.
- The near clip plane is the reflection plane shifted by `epsilon` along the
  normal and is applied with Lengyel's oblique projection transform. It is
  never a fixed near value.
- `should_render` requires the camera to be above the plane and its forward
  vector to face the plane. `objects_above` filters by signed plane distance
  with the same epsilon margin, not by world Y.
- Reflection targets use 1.0 / 0.75 / 0.5 quality scales and are clamped before
  allocation by `max_width` and `max_height`.
- Roughness maps to 0..`blur_levels` passes; zero stays zero and values outside
  [0, 1] are rejected.
- Plane normals are validated and normalized. Invalid arguments, cameras,
  quality names and snapshots raise the required `PlanarReflectionError` codes.
- One `RLock` guards all mutable state. Plane point/normal, quality, target
  size, mask and stats are updated atomically. `build_oblique_projection`
  keeps its mirror camera and clip-plane derivation in one locked transaction.
- `snapshot` / `restore` include plane, quality, native and capped target size,
  epsilon, blur levels, mask id and stats. Invalid snapshots are fully validated
  before any state is committed.

## Verification

```text
$ PYTHONPATH=/home/cat/.local/lib/python3.14/site-packages python3 -m pytest -q tests
...............                                                          [100%]
15 passed in 0.01s
```

```text
$ python3 artifacts/verify_planar_reflection.py
concurrency: {'frames': 24000, 'rendered': 24000, 'skipped': 0} size (960, 540)
restart: ReflectionPlane(point=(0.0, 1.5, -0.25), normal=(0.19518001458970663,
0.9759000729485331, 0.09759000729485331)) (1200, 675) 23
{'frames': 2, 'rendered': 1, 'skipped': 1}
```

An additional numerical projection check sampled three points on the shifted
reflection plane; all produced clip-space `z + w == 0`, confirming that the
oblique near plane coincides with the plane plus epsilon. The returned clip
plane normal had unit length.
