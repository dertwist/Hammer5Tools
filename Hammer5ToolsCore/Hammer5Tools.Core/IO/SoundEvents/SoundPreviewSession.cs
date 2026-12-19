using System.Text.Json;
using Hammer5Tools.Core.Format.SoundEvents;
using Hammer5Tools.Core.IO.Vpk;

namespace Hammer5Tools.Core.IO.SoundEvents;

/// <summary>
/// The files a sound event preview reads: the game VPK, the addon's compiled game folder, the addon's uncompiled
/// .wav/.mp3 sources and a folder of extracted game .vsndevts files for events the edited document does not define.
/// Decoded sounds are cached up to a byte budget.
/// </summary>
public sealed class SoundPreviewSession : IDisposable
{
    private const long CacheBudgetBytes = 256L * 1024 * 1024;
    private static readonly string[] SourceExtensions = [".wav", ".mp3"];
    private readonly VpkIndex index = new();
    private readonly string? contentRoot;
    private readonly Lock gate = new();
    private readonly Dictionary<string, DecodedSound?> decoded = new(StringComparer.OrdinalIgnoreCase);
    private readonly LinkedList<string> recent = new();
    private readonly Dictionary<string, SoundFileInfo?> infos = new(StringComparer.OrdinalIgnoreCase);
    private readonly Dictionary<string, string> gameEventFiles = new(StringComparer.OrdinalIgnoreCase);
    private readonly Dictionary<string, Dictionary<string, Dictionary<string, object?>>> parsedGameFiles = new(StringComparer.OrdinalIgnoreCase);
    private long cachedBytes;
    private Dictionary<string, double>? mixVolumes;

    /// <summary>Opens the sources named in a JSON request: <c>{gameVpk?, gameRoots?: [..], contentRoot?, gameEventsDir?}</c>.</summary>
    public SoundPreviewSession(string requestJson)
    {
        using var document = JsonDocument.Parse(requestJson);
        var root = document.RootElement;
        if (root.TryGetProperty("gameVpk", out var vpk) && vpk.GetString() is { Length: > 0 } vpkPath && File.Exists(vpkPath))
            index.MountVpk(vpkPath);
        if (root.TryGetProperty("gameRoots", out var roots))
        {
            foreach (var item in roots.EnumerateArray())
            {
                if (item.GetString() is { Length: > 0 } directory && Directory.Exists(directory))
                    index.AddLooseRoot(directory);
            }
        }

        if (root.TryGetProperty("contentRoot", out var content) && content.GetString() is { Length: > 0 } contentPath && Directory.Exists(contentPath))
            contentRoot = contentPath;
        if (root.TryGetProperty("gameEventsDir", out var events) && events.GetString() is { Length: > 0 } eventsPath && Directory.Exists(eventsPath))
            IndexGameEvents(eventsPath);
    }

    /// <summary>Schedules an event from a JSON request; the request's <c>events</c> object overrides game events.</summary>
    public byte[] Schedule(string requestJson)
    {
        using var document = JsonDocument.Parse(requestJson);
        var root = document.RootElement;
        var bank = new SoundEventBank(GameEvent);
        if (root.TryGetProperty("events", out var events) && events.ValueKind == JsonValueKind.Object)
            bank.AddJson(events);

        var listener = root.TryGetProperty("listener", out var position) && SoundEventValue.Vector(SoundEventValue.FromJson(position)) is { } vector ? vector : Vector3.Zero;
        var request = new SoundScheduleRequest(
            root.GetProperty("event").GetString() ?? "",
            root.TryGetProperty("seed", out var seed) ? seed.GetUInt64() : 0,
            root.TryGetProperty("from", out var from) ? from.GetDouble() : 0,
            root.TryGetProperty("to", out var to) ? to.GetDouble() : 60,
            listener,
            root.TryGetProperty("stopAt", out var stop) && stop.ValueKind == JsonValueKind.Number ? stop.GetDouble() : null,
            root.TryGetProperty("maxInstances", out var max) ? max.GetInt32() : 5000);
        var schedule = new SoundEventScheduler(bank, Info, MixVolumes()).Schedule(request);
        return SoundEventScheduler.ToJson(schedule);
    }

    /// <summary>
    /// Returns a sound's length and loop region, or null when it does not exist. Compiled sounds are read from their
    /// header, so scheduling does not have to decode long files; source files are decoded (and cached).
    /// </summary>
    public SoundFileInfo? Info(string path)
    {
        var key = path.Replace('\\', '/').Trim();
        lock (gate)
        {
            if (infos.TryGetValue(key, out var known))
                return known;
            if (decoded.TryGetValue(key, out var cached))
                return cached?.Info;
        }

        SoundFileInfo? info;
        if (FindSource(key) is not null)
            info = Decode(key)?.Info;
        else
        {
            var compiled = key.EndsWith("_c", StringComparison.OrdinalIgnoreCase) ? key : Path.ChangeExtension(key, ".vsnd") + "_c";
            try
            {
                info = index.TryReadBytes(compiled) is { } bytes ? SoundDecoder.ReadCompiledInfo(bytes) : null;
            }
            catch (InvalidDataException)
            {
                info = null;
            }
        }

        lock (gate)
            infos[key] = info;
        return info;
    }

    /// <summary>Returns the decoded sound for a vsnd path (source first, then compiled), or null when none exists.</summary>
    public DecodedSound? Decode(string path)
    {
        var key = path.Replace('\\', '/').Trim();
        lock (gate)
        {
            if (decoded.TryGetValue(key, out var cached))
            {
                recent.Remove(key);
                recent.AddFirst(key);
                return cached;
            }
        }

        DecodedSound? sound = null;
        if (FindSource(key) is { } source)
            sound = SoundDecoder.Decode(File.ReadAllBytes(source), Path.GetExtension(source));
        else
        {
            var compiled = key.EndsWith("_c", StringComparison.OrdinalIgnoreCase) ? key : Path.ChangeExtension(key, ".vsnd") + "_c";
            if (index.TryReadBytes(compiled) is { } bytes)
                sound = SoundDecoder.Decode(bytes, ".vsnd_c");
        }

        lock (gate)
        {
            if (decoded.TryAdd(key, sound))
            {
                recent.AddFirst(key);
                cachedBytes += (sound?.Samples.Length ?? 0) * 4L;
                while (cachedBytes > CacheBudgetBytes && recent.Count > 1 && recent.Last is { } last)
                {
                    cachedBytes -= (decoded[last.Value]?.Samples.Length ?? 0) * 4L;
                    decoded.Remove(last.Value);
                    recent.RemoveLast();
                }
            }

            return decoded.GetValueOrDefault(key, sound);
        }
    }

    private string? FindSource(string path)
    {
        if (contentRoot is null)
            return null;

        var relative = path.EndsWith("_c", StringComparison.OrdinalIgnoreCase) ? path[..^2] : path;
        if (Path.IsPathRooted(relative) || relative.Split('/').Contains(".."))
            return null;

        var extension = Path.GetExtension(relative);
        string[] candidates = SourceExtensions.Contains(extension, StringComparer.OrdinalIgnoreCase)
            ? [relative]
            : [.. SourceExtensions.Select(item => Path.ChangeExtension(relative, item))];
        return candidates.Select(item => Path.Combine(contentRoot, item)).FirstOrDefault(File.Exists);
    }

    private void IndexGameEvents(string directory)
    {
        foreach (var file in Directory.EnumerateFiles(directory, "*.vsndevts", SearchOption.AllDirectories))
        {
            var depth = 0;
            foreach (var line in File.ReadLines(file))
            {
                var text = line.Trim();
                if (text.Length == 0 || text.StartsWith("<!--", StringComparison.Ordinal) || text.StartsWith("//", StringComparison.Ordinal))
                    continue;
                if (depth == 1 && text.Contains('=', StringComparison.Ordinal))
                {
                    var name = text.Split('=', 2)[0].Trim().Trim('"');
                    if (name.Length > 0)
                        gameEventFiles.TryAdd(name, file);
                }

                depth += text.Count(c => c is '{' or '[') - text.Count(c => c is '}' or ']');
            }
        }
    }

    private Dictionary<string, object?>? GameEvent(string name)
    {
        lock (gate)
        {
            if (!gameEventFiles.TryGetValue(name, out var file))
                return null;
            if (!parsedGameFiles.TryGetValue(file, out var events))
            {
                events = SoundEventBank.ParseKv3(File.ReadAllText(file));
                parsedGameFiles[file] = events;
            }

            return events.GetValueOrDefault(name);
        }
    }

    private Dictionary<string, double> MixVolumes()
    {
        lock (gate)
        {
            if (mixVolumes is null)
            {
                try
                {
                    mixVolumes = index.TryReadBytes("scripts/soundmixers.txt") is { } bytes
                        ? SoundMixer.ParseVolumes(System.Text.Encoding.UTF8.GetString(bytes))
                        : [];
                }
                catch (Exception exception) when (exception is not OutOfMemoryException)
                {
                    // A mixer file the reader cannot parse plays every group at volume 1.
                    mixVolumes = [];
                }
            }

            return mixVolumes;
        }
    }

    /// <inheritdoc />
    public void Dispose() => index.Dispose();
}
