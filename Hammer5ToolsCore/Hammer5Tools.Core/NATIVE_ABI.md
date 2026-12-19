# Hammer5Tools Native ABI

`Hammer5Tools.Core` publishes `Hammer5Tools.Core.dll` as a NativeAOT shared
library. The ABI version is returned by `h5t_core_abi_version`; callers must
reject versions they do not support.

All request buffers are UTF-8 and are borrowed for the duration of a call.
Successful calls return `0`. Failures return a negative status and a UTF-8 JSON
error payload. Every non-null output buffer is owned by the library and must be
released exactly once with `h5t_core_release`.

Assetgroup adds two UTF-8 JSON request / UTF-8 text response functions:
`h5t_assetgroup_normalize_name` accepts `name`, `sourceExtension`, and `algorithm`;
`h5t_assetgroup_render_template` accepts `content`, `name`, `folder`, `slots`
(slot-to-path object), `replacements` (v3 from/to array or legacy replacement
object), `skippedSlots` (array), and `materialSources` (slot-to-reference-path
object). Unassigned material tokens retain their original reference paths.
These are additive exports; existing ABI messages and version remain unchanged.

Evaluation accepts an optional cancellation handle created with
`h5t_core_create_cancellation`. Cancellation is observed before evaluation,
during nested-resource resolution, and before result projection. Release the
handle with `h5t_core_release_cancellation` after the call completes.

The SmartProp evaluation result is JSON containing primitive `models` and
`diagnostics` arrays. Transforms are row-major arrays of sixteen numbers.

Sound event preview is additive. `h5t_sound_session_open(request, length, output,
outputLength)` takes `{gameVpk?, gameRoots?, contentRoot?, gameEventsDir?}` and
returns a session handle (`0` plus a JSON error on failure); release it with
`h5t_sound_session_close(handle)`. `h5t_sound_schedule_json(handle, request, ...)`
takes `{event, events?, seed, from, to, listener?, stopAt?, maxInstances?}` and
returns the deterministic schedule JSON (`nodes`, `instances`, `markers`,
`missing`, `diagnostics`, `infinite`, `computedUntil`). `h5t_sound_decode(handle,
path, ...)` returns `0` with the binary `H5PC` layout (u16 version, u16 channels,
u32 rate, i64 frames, i64 loopStart (-1 none), i64 loopEnd, u32 data offset,
float32 interleaved samples), `1` with an empty buffer when the sound is not
found, or a negative status with a JSON error.
