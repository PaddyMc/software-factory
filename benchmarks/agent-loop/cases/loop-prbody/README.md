# loop-prbody

Historical task `pr-descriptions-t01` maps to native contract `loop-prbody-t01`.
The base is `15df83c` and the reference is `33e7a89` (base is its first parent).
Only the manifest extraction rules are copied; session logs are excluded.

The wrong overlay performs a plain hard cut, which can drop the recovery pointer and leave a fence open.

All selected checks use the Python standard library and local files only; no dependency cache or model is required.
