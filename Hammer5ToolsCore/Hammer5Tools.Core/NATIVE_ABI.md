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
found, or a negative status with a JSON error. `h5t_soundevents_text_to_json(text,
length, ...)` parses `.vsndevts` KV3 text (header and outer braces optional) to JSON;
integers stay integers and floating-point values keep a decimal point.

The map viewer adds additive UTF-8 JSON request / JSON response exports
(`ViewerApi.cs`); the ABI version is unchanged. `h5t_viewer_prepare_json`
(`path`) reads and flattens a source VMAP without OpenGL, so it may run on a
worker thread, and returns a `scene` handle, the `outline` node tree (`id`,
`class`, `label`, optional `entityClass`, `targetName`, `hidden`, `origin`,
`properties`, `children`), framing `bounds`, item counts, Hammer's auto
`visibilityGroups` and the map's `selectionSets` (each `name`, `count`, `ids`
with everything inside the objects, `children`), the `hidden` ids the map was
saved with, and `diagnostics`.
`h5t_viewer_release_scene_json` frees a scene that will not be shown. The other
exports need the caller's OpenGL 4.6 core context current on the calling
thread: `h5t_viewer_create_json` (`gameDirectory`, optional `addon`) returns a
`viewer` handle; `h5t_viewer_show_json` (`viewer`, `scene`) hands the scene to
the viewer; `h5t_viewer_render_json` (`viewer`, `framebuffer`, `width`,
`height`, `eye`, `target`, optional `shading` lit/unlit/wireframe, `grid`,
`gridStep`, `budgetMs`, `pick` `[x, y]`, `completeTextures`, `tools`) uploads
part of the scene, draws a frame into the framebuffer and returns `loaded`,
`total`, `picks` (outline ids, `null` for empty space; a pick resolves a frame
or more after its request) and renderer `messages`; `h5t_viewer_select_json`
(`viewer`, `ids`) outlines what those nodes draw; `h5t_viewer_hide_json`
(`viewer`, `ids`) hides what they draw, replacing the previous hidden set;
`h5t_viewer_destroy_json`
releases the viewer.
