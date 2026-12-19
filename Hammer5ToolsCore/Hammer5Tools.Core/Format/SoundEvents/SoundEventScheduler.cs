using System.Buffers;
using System.Text.Json;

namespace Hammer5Tools.Core.Format.SoundEvents;

/// <summary>Length and loop region of a decoded sound file, in seconds of source audio (before pitch).</summary>
public sealed record SoundFileInfo(double Seconds, double? LoopStart, double? LoopEnd);

/// <summary>What to schedule: an event, a seed, a time window and a listener position.</summary>
public sealed record SoundScheduleRequest(string Event, ulong Seed, double From, double To, Vector3 Listener, double? StopAt = null, int MaxInstances = 5000);

/// <summary>One scheduled playback of a sound file.</summary>
public sealed record SoundInstance(
    int Node, int Index, double Start, double? End, string File, double FileOffset, double Pitch, double Volume,
    Vector3? Position, double Distance, double DistanceGain, int Track, IReadOnlyList<double> VolumeDraw, IReadOnlyList<double> PitchDraw);

/// <summary>An event occurrence in the played tree (the root, its children, their children...).</summary>
public sealed record SoundNode(int Id, int Parent, string Event, string? Type, bool Approximate, bool Missing, Dictionary<string, object?> Resolved);

/// <summary>A point or span on the timeline: delay, loop, child start, end.</summary>
public sealed record SoundMarker(int Node, string Kind, double Time, double? Time2);

/// <summary>The deterministic result of scheduling a sound event.</summary>
public sealed record SoundSchedule(
    bool Infinite, double ComputedUntil, IReadOnlyList<SoundNode> Nodes, IReadOnlyList<SoundInstance> Instances,
    IReadOnlyList<SoundMarker> Markers, IReadOnlyList<string> Missing, IReadOnlyList<string> Diagnostics);

/// <summary>
/// Simulates a sound event without playing it: which files start when, at what volume, pitch and position.
/// The same seed always gives the same schedule; every instance draws from its own seed (event path, instance index),
/// so a later window repeats the earlier instances exactly.
/// </summary>
/// <remarks>
/// Field semantics follow ValveResourceFormat's csgo_mega player where it reads a field, and design/soundevent-preview/DESIGN.md
/// section 2 elsewhere. A retriggered event plays copies of itself: the first one interval after the start (or after
/// <c>delay</c> with <c>retrigger_first_uses_delay</c>, in which case copies have no delay of their own), the next ones each a
/// fresh interval after the previous start, so long sounds overlap; copies only start while the listener is inside
/// <c>retrigger_radius</c>, and each copy starts the child events again.
/// </remarks>
public sealed class SoundEventScheduler(SoundEventBank bank, Func<string, SoundFileInfo?> files, IReadOnlyDictionary<string, double>? mixVolumes = null)
{
    private const int MaxDepth = 8;
    // Looping copies of a retriggered event stack up in game; the preview stops adding them here to bound mixer load.
    private const int MaxLoopingCopies = 16;
    private readonly List<SoundNode> nodes = [];
    private readonly Dictionary<string, int> lanes = new(StringComparer.OrdinalIgnoreCase);
    private readonly List<SoundInstance> instances = [];
    private readonly List<SoundMarker> markers = [];
    private readonly SortedSet<string> missing = new(StringComparer.OrdinalIgnoreCase);
    private readonly List<string> diagnostics = [];
    private SoundScheduleRequest request = null!;
    private bool infinite;

    /// <summary>Schedules <paramref name="scheduleRequest"/>.</summary>
    public SoundSchedule Schedule(SoundScheduleRequest scheduleRequest)
    {
        request = scheduleRequest;
        nodes.Clear();
        instances.Clear();
        markers.Clear();
        missing.Clear();
        diagnostics.Clear();
        infinite = false;
        lanes.Clear();
        Node(request.Event, -1, 0, null, request.Event, request.Event, []);
        var visible = instances.Where(instance => instance.Start < request.To && (instance.End ?? double.PositiveInfinity) > request.From).ToList();
        return new SoundSchedule(infinite, request.To, nodes, visible, markers, [.. missing], diagnostics);
    }

    private void Node(string name, int parent, double start, Vector3? inheritedPosition, string path, string lane, HashSet<string> ancestors)
    {
        if (ancestors.Contains(name) || ancestors.Count > MaxDepth)
        {
            diagnostics.Add($"Child cycle or depth limit at '{name}'; not started again.");
            return;
        }

        var data = bank.Resolve(name);
        // One node (timeline lane) per place in the tree; a retriggered parent restarts the same child lanes.
        if (!lanes.TryGetValue(lane, out var id))
        {
            id = nodes.Count;
            lanes[lane] = id;
            var type = data is not null && data.TryGetValue("type", out var typeValue) ? typeValue as string : null;
            nodes.Add(new SoundNode(id, parent, name, type, type is not null && !type.Equals("csgo_mega", StringComparison.OrdinalIgnoreCase), data is null, data ?? []));
            if (data is null)
                diagnostics.Add($"Sound event '{name}' was not found.");
        }

        if (data is null)
            return;

        var definition = new Definition(data);
        var position = definition.SetChildPositionFromParent(inheritedPosition);
        var tracks = definition.Tracks;
        var children = definition.Children;
        var childAncestors = new HashSet<string>(ancestors, StringComparer.OrdinalIgnoreCase) { name };

        var retrigger = definition.Bool("enable_retrigger") == true;
        var firstUsesDelay = definition.Bool("retrigger_first_uses_delay") == true;
        var authoredDelay = definition.Number("delay", 0);
        var count = (int)definition.Number("retrigger_count", -1);
        var intervalMin = definition.Number("retrigger_interval_min", 1);
        var intervalMax = definition.Number("retrigger_interval_max", 1);
        var startTime = definition.Bool("randomize_start_time") == true;
        var music = definition.IsMusic;
        var radius = definition.Number("retrigger_radius", 1000);
        var outOfRange = retrigger && position is { } source && Vector3.Distance(source, request.Listener) >= radius;
        if (outOfRange)
            diagnostics.Add($"'{name}' is farther than its retrigger radius ({radius:0} u); it starts no plays here.");

        // Children start with the event, before its delay; a retriggered event starts them again with each copy.
        if (retrigger)
            StartChildren(id, children, start, definition.ChildPosition(position), path, lane, childAncestors, -1);

        var previousTrack = -1;
        var loopingCopies = 0;
        var clock = start;
        for (var index = 0; ; index++)
        {
            var random = new SoundRandom(Hash(request.Seed, path, index));
            if (retrigger)
            {
                // Copies are spawned start to start; the floor keeps a zero interval from spawning endless copies at one time.
                var wait = index == 0 && firstUsesDelay ? authoredDelay + definition.DelayRandom(random) : Lerp(intervalMin, intervalMax, random.NextDouble());
                clock += Math.Max(wait, 0.01);
            }

            if (outOfRange || clock >= request.To || (request.StopAt is { } stop && clock >= stop) || instances.Count >= request.MaxInstances
                || (retrigger && count >= 0 && index >= count))
            {
                if (retrigger && !outOfRange && count < 0 && instances.Count < request.MaxInstances && request.StopAt is null)
                    infinite = true;
                break;
            }

            // A copy waits the event's delay unless the first wait already used it.
            var delay = retrigger && firstUsesDelay ? 0 : authoredDelay + definition.DelayRandom(random);
            var volumeDraw = definition.Draw(random, "volume", 1, "volume_random_min", "volume_random_max");
            var pitchDraw = definition.Draw(random, "pitch", 1, "pitch_random_min", "pitch_random_max");
            // The game does not cap an authored volume at 1; the mixgroup scales it like the game mix does.
            var volume = Math.Max(volumeDraw[0] + Lerp(volumeDraw[1], volumeDraw[2], volumeDraw[3]), 0)
                * (definition.Mixgroup is { } group && mixVolumes is not null && mixVolumes.TryGetValue(group, out var mix) ? mix : 1);
            var pitch = Math.Clamp(pitchDraw[0] + Lerp(pitchDraw[1], pitchDraw[2], pitchDraw[3]), 0.25, 4);
            var instancePosition = music ? null : definition.InstancePosition(position, request.Listener, random);

            var time = clock + Math.Max(delay, 0);
            if (delay > 0)
                markers.Add(new SoundMarker(id, "delay", clock, time));

            double? end = time;
            if (tracks.Count > 0)
            {
                var track = PickTrack(random, tracks.Count, previousTrack);
                previousTrack = track;
                var file = tracks[track];
                var info = files(file);
                if (info is null)
                    missing.Add(file);

                var seconds = info?.Seconds ?? 0;
                // A negative delay and a random start both skip into the file.
                var skip = Math.Max(-delay, 0) + (startTime ? random.NextDouble() * seconds : 0);
                var offset = music ? definition.Number($"startpoint_{track + 1:00}", 0) : skip;
                var loops = info?.LoopStart is not null;
                if (loops && offset >= info!.LoopEnd)
                    offset = info.LoopStart!.Value + (offset - info.LoopStart.Value) % Math.Max(info.LoopEnd!.Value - info.LoopStart.Value, 0.001);
                else
                    offset = Math.Min(offset, seconds);

                var stopPoint = music && definition.Number($"endpoint_{track + 1:00}", 0) is > 0 and var point ? Math.Min(point, seconds) : seconds;
                end = loops ? null : time + Math.Max(stopPoint - offset, 0) / pitch;
                if (request.StopAt is { } stopAt && (end is null || end > stopAt))
                    end = stopAt + definition.FadeSeconds;
                if (loops)
                {
                    infinite |= request.StopAt is null;
                    markers.Add(new SoundMarker(id, "loop", time + (info!.LoopStart!.Value - Math.Min(offset, info.LoopStart.Value)) / pitch, (info.LoopEnd!.Value - info.LoopStart.Value) / pitch));
                }

                var distance = instancePosition is { } p ? Vector3.Distance(p, request.Listener) : 0;
                instances.Add(new SoundInstance(id, index, time, end, file, offset, pitch, volume, instancePosition, distance,
                    instancePosition is null ? 1 : definition.DistanceGain(distance), track, volumeDraw, pitchDraw));
                if (end is { } e && request.StopAt is null)
                    markers.Add(new SoundMarker(id, "end", e, null));
            }

            StartChildren(id, children, clock, definition.ChildPosition(instancePosition), path, lane, childAncestors, index);

            if (!retrigger)
                break;
            if (end is null && ++loopingCopies >= MaxLoopingCopies)
            {
                diagnostics.Add($"'{name}' stacks looping copies; the preview stops adding them after {MaxLoopingCopies}.");
                break;
            }
        }
    }

    private void StartChildren(int id, IReadOnlyList<string> children, double time, Vector3? position, string path, string lane, HashSet<string> ancestors, int index)
    {
        for (var child = 0; child < children.Count; child++)
        {
            markers.Add(new SoundMarker(id, "child", time, null));
            Node(children[child], id, time, position, $"{path}/{child}:{index}", $"{lane}/{child}", ancestors);
        }
    }

    private static int PickTrack(SoundRandom random, int count, int previous)
    {
        if (count == 1)
            return 0;
        // VRF never repeats the previous track.
        var track = random.Next(count - (previous >= 0 ? 1 : 0));
        return previous >= 0 && track >= previous ? track + 1 : track;
    }

    private static double Lerp(double a, double b, double t) => a + (b - a) * t;

    private static ulong Hash(ulong seed, string path, int index)
    {
        var hash = 14695981039346656037UL ^ seed;
        foreach (var c in path)
            hash = (hash ^ char.ToLowerInvariant(c)) * 1099511628211UL;
        return (hash ^ (ulong)index) * 1099511628211UL;
    }

    /// <summary>Writes the schedule as the JSON documented in NATIVE_ABI.md.</summary>
    public static byte[] ToJson(SoundSchedule schedule, int curveSamples = 64)
    {
        var buffer = new ArrayBufferWriter<byte>();
        using var writer = new Utf8JsonWriter(buffer);
        writer.WriteStartObject();
        writer.WriteNumber("abi", 1);
        writer.WriteBoolean("infinite", schedule.Infinite);
        writer.WriteNumber("computedUntil", schedule.ComputedUntil);
        writer.WriteStartArray("nodes");
        foreach (var node in schedule.Nodes)
        {
            writer.WriteStartObject();
            writer.WriteNumber("id", node.Id);
            writer.WriteNumber("parent", node.Parent);
            writer.WriteString("event", node.Event);
            writer.WriteString("type", node.Type);
            writer.WriteBoolean("approximate", node.Approximate);
            writer.WriteBoolean("missing", node.Missing);
            writer.WriteStartObject("curves");
            foreach (var key in (string[])["time_volume_mapping_curve", "fadetime_volume_mapping_curve", "distance_volume_mapping_curve"])
            {
                if (node.Resolved.TryGetValue(key, out var value) && SoundEventCurve.Parse(value) is { } curve)
                {
                    writer.WriteStartArray(key);
                    foreach (var point in curve.Sample(curveSamples))
                    {
                        writer.WriteStartArray();
                        writer.WriteNumberValue(point[0]);
                        writer.WriteNumberValue(point[1]);
                        writer.WriteEndArray();
                    }

                    writer.WriteEndArray();
                }
            }

            writer.WriteEndObject();
            writer.WriteBoolean("useTimeCurve", SoundEventValue.Bool(node.Resolved.GetValueOrDefault("use_time_volume_mapping_curve")) == true);
            WriteInfo(writer, node.Resolved);
            writer.WriteEndObject();
        }

        writer.WriteEndArray();
        writer.WriteStartArray("instances");
        foreach (var instance in schedule.Instances)
        {
            writer.WriteStartObject();
            writer.WriteNumber("node", instance.Node);
            writer.WriteNumber("index", instance.Index);
            writer.WriteNumber("start", instance.Start);
            if (instance.End is { } end)
                writer.WriteNumber("end", end);
            else
                writer.WriteNull("end");
            writer.WriteString("file", instance.File);
            writer.WriteNumber("fileOffset", instance.FileOffset);
            writer.WriteNumber("pitch", instance.Pitch);
            writer.WriteNumber("volume", instance.Volume);
            if (instance.Position is { } position)
            {
                writer.WriteStartArray("position");
                writer.WriteNumberValue(position.X);
                writer.WriteNumberValue(position.Y);
                writer.WriteNumberValue(position.Z);
                writer.WriteEndArray();
            }
            else
            {
                writer.WriteNull("position");
            }

            writer.WriteNumber("distance", instance.Distance);
            writer.WriteNumber("distanceGain", instance.DistanceGain);
            writer.WriteNumber("track", instance.Track);
            WriteNumbers(writer, "volumeDraw", instance.VolumeDraw);
            WriteNumbers(writer, "pitchDraw", instance.PitchDraw);
            writer.WriteEndObject();
        }

        writer.WriteEndArray();
        writer.WriteStartArray("markers");
        foreach (var marker in schedule.Markers)
        {
            writer.WriteStartObject();
            writer.WriteNumber("node", marker.Node);
            writer.WriteString("kind", marker.Kind);
            writer.WriteNumber("t", marker.Time);
            if (marker.Time2 is { } t2)
                writer.WriteNumber("t2", t2);
            writer.WriteEndObject();
        }

        writer.WriteEndArray();
        writer.WriteStartArray("missing");
        foreach (var file in schedule.Missing)
            writer.WriteStringValue(file);
        writer.WriteEndArray();
        writer.WriteStartArray("diagnostics");
        foreach (var message in schedule.Diagnostics)
            writer.WriteStringValue(message);
        writer.WriteEndArray();
        writer.WriteEndObject();
        writer.Flush();
        return buffer.WrittenSpan.ToArray();
    }

    /// <summary>The resolved fields the timeline headers and the play-position window describe.</summary>
    private static void WriteInfo(Utf8JsonWriter writer, Dictionary<string, object?> data)
    {
        writer.WriteStartObject("info");
        if (SoundEventValue.Vector(data.GetValueOrDefault("position")) is { } position)
            WriteNumbers(writer, "position", [position.X, position.Y, position.Z]);
        writer.WriteBoolean("relative", SoundEventValue.Bool(data.GetValueOrDefault("position_relative_to_player")) == true);
        foreach (var key in (string[])["delay", "volume", "pitch", "retrigger_interval_min", "retrigger_interval_max",
                     "randomize_position_min_radius", "randomize_position_max_radius"])
        {
            if (SoundEventValue.TryNumber(data.GetValueOrDefault(key), out var value))
                writer.WriteNumber(key, value);
        }

        writer.WriteBoolean("retrigger", SoundEventValue.Bool(data.GetValueOrDefault("enable_retrigger")) == true);
        writer.WriteEndObject();
    }

    private static void WriteNumbers(Utf8JsonWriter writer, string name, IEnumerable<double> values)
    {
        writer.WriteStartArray(name);
        foreach (var value in values)
            writer.WriteNumberValue(value);
        writer.WriteEndArray();
    }

    private sealed class Definition(Dictionary<string, object?> data)
    {
        // A curve needs two points to be evaluated at all; with fewer the game keeps the default value.
        private readonly SoundEventCurve? distanceCurve = SoundEventCurve.Parse(data.GetValueOrDefault("distance_volume_mapping_curve")) is { Count: >= 2 } distance ? distance : null;
        private readonly SoundEventCurve? fadeCurve = SoundEventCurve.Parse(data.GetValueOrDefault("fadetime_volume_mapping_curve")) is { Count: >= 2 } fade ? fade : null;

        public IReadOnlyList<string> Tracks { get; } = SoundEventValue.Strings(data.GetValueOrDefault("vsnd_files_track_01") ?? data.GetValueOrDefault("vsnd_files"));

        public IReadOnlyList<string> Children { get; } =
            SoundEventValue.Bool(data.GetValueOrDefault("enable_child_events")) == true ? SoundEventValue.Strings(data.GetValueOrDefault("soundevent_01")) : [];

        public string? Mixgroup => data.GetValueOrDefault("mixgroup") as string;

        public bool IsMusic => string.Equals(data.GetValueOrDefault("type") as string, "csgo_music", StringComparison.OrdinalIgnoreCase);

        /// <summary>Gets how long a stopped voice keeps sounding: the fade-time curve, then a short voice fade.</summary>
        public double FadeSeconds => IsMusic
            ? Math.Max(Number("volume_fade_out_input_max", 1), 0)
            : (Bool("use_fadetime_volume_mapping_curve") != false ? fadeCurve?.MaxX ?? 0 : 0) + Math.Max(Number("voice_fade_out_time", 0.2), 0);

        public double DelayRandom(SoundRandom random)
        {
            var min = Number("delay_random_min", 0);
            var max = Number("delay_random_max", 0);
            return min != 0 || max != 0 ? Lerp(min, max, random.NextDouble()) : 0;
        }

        public double Number(string key, double fallback) =>
            SoundEventValue.TryNumber(data.GetValueOrDefault(key), out var value) ? value : fallback;

        public bool? Bool(string key) => SoundEventValue.Bool(data.GetValueOrDefault(key));

        /// <summary>Returns [base, randomMin, randomMax, r]; r is drawn only when a range is authored, as in VRF.</summary>
        public double[] Draw(SoundRandom random, string key, double fallback, string minKey, string maxKey)
        {
            var min = Number(minKey, 0);
            var max = Number(maxKey, 0);
            return [Number(key, fallback), min, max, min != 0 || max != 0 ? random.NextDouble() : 0];
        }

        /// <summary>Gets the distance volume; an event without a usable distance curve does not fade with distance.</summary>
        public double DistanceGain(double distance) =>
            Bool("use_distance_volume_mapping_curve") != false && distanceCurve is not null
                ? Math.Max(distanceCurve.Evaluate(distance * Number("distance_multiplier", 1)), 0)
                : 1;

        public Vector3? SetChildPositionFromParent(Vector3? inherited)
        {
            var own = SoundEventValue.Vector(data.GetValueOrDefault("position"));
            if (own == Vector3.Zero)
                own = null;
            var position = own ?? inherited;
            var offset = SoundEventValue.Vector(data.GetValueOrDefault("position_offset"));
            return position is { } p && offset is { } o ? p + o : position;
        }

        public Vector3? ChildPosition(Vector3? instancePosition) =>
            Bool("set_child_position") != false ? instancePosition : null;

        public Vector3? InstancePosition(Vector3? position, Vector3 listener, SoundRandom random)
        {
            var relative = Bool("position_relative_to_player") == true;
            var minRadius = Number("randomize_position_min_radius", 0);
            var maxRadius = Number("randomize_position_max_radius", 0);
            if (position is null && !relative && maxRadius <= 0)
                return null;

            var result = relative ? listener + (position ?? Vector3.Zero) : position ?? Vector3.Zero;
            if (maxRadius > 0)
            {
                var hemisphere = Bool("randomize_position_hemisphere") == true;
                var azimuth = random.NextDouble() * 2 * Math.PI;
                var z = hemisphere ? random.NextDouble() : random.NextDouble() * 2 - 1;
                var ring = Math.Sqrt(1 - z * z);
                var radius = Lerp(minRadius, maxRadius, random.NextDouble());
                result += new Vector3((float)(ring * Math.Cos(azimuth) * radius), (float)(ring * Math.Sin(azimuth) * radius), (float)(z * radius));
            }

            return result;
        }
    }
}

/// <summary>xorshift64 seeded through splitmix64.</summary>
/// <remarks>Adapted from ValveResourceFormat Renderer/Audio/SoundRandom.cs @4f6b5314 (MIT).</remarks>
public sealed class SoundRandom
{
    private ulong state;

    /// <summary>Creates a sequence for <paramref name="seed"/>.</summary>
    public SoundRandom(ulong seed)
    {
        var z = unchecked(seed + 0x9E3779B97F4A7C15UL);
        z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9UL;
        z = (z ^ (z >> 27)) * 0x94D049BB133111EBUL;
        state = (z ^ (z >> 31)) | 1;
    }

    private ulong NextUInt64()
    {
        var x = state;
        x ^= x << 13;
        x ^= x >> 7;
        x ^= x << 17;
        state = x;
        return x;
    }

    /// <summary>Returns an integer in [0, <paramref name="maxExclusive"/>).</summary>
    public int Next(int maxExclusive) => (int)((NextUInt64() >> 33) % (uint)maxExclusive);

    /// <summary>Returns a number in [0, 1).</summary>
    public double NextDouble() => (NextUInt64() >> 40) * (1.0 / (1 << 24));
}
