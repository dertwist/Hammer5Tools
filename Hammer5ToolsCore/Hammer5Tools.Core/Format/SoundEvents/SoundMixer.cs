using ValveKeyValue;

namespace Hammer5Tools.Core.Format.SoundEvents;

/// <summary>Mixgroup volumes of a game's <c>scripts/soundmixers.txt</c>.</summary>
public static class SoundMixer
{
    /// <summary>
    /// Returns each mixgroup's volume in the named mix, multiplied along the group's parent chain
    /// (a group under "All" is scaled by "All" too). Groups the mix does not list count as 1.
    /// </summary>
    public static Dictionary<string, double> ParseVolumes(string kv3Text, string mix = "Default_Mix")
    {
        using var stream = new MemoryStream(System.Text.Encoding.UTF8.GetBytes(kv3Text));
        var root = SoundEventValue.FromKv(KVSerializer.Create(KVSerializationFormat.KeyValues3Text).Deserialize(stream).Root) as Dictionary<string, object?>;
        var parents = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        var own = new Dictionary<string, double>(StringComparer.OrdinalIgnoreCase);
        foreach (var group in root?.GetValueOrDefault("MixGroups") as List<object?> ?? [])
        {
            if (group is Dictionary<string, object?> map && map.GetValueOrDefault("name") is string name)
                parents[name] = map.GetValueOrDefault("parent") as string ?? "";
        }

        var mixers = root?.GetValueOrDefault("SoundMixers") as Dictionary<string, object?>;
        foreach (var entry in mixers?.GetValueOrDefault(mix) as List<object?> ?? [])
        {
            if (entry is Dictionary<string, object?> map && map.GetValueOrDefault("mixgroup") is string name
                && SoundEventValue.TryNumber(map.GetValueOrDefault("vol"), out var volume))
                own[name] = volume;
        }

        var result = new Dictionary<string, double>(StringComparer.OrdinalIgnoreCase);
        foreach (var name in parents.Keys.Union(own.Keys, StringComparer.OrdinalIgnoreCase))
        {
            var volume = 1.0;
            var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            for (var group = name; group.Length > 0 && seen.Add(group); group = parents.GetValueOrDefault(group, ""))
                volume *= own.GetValueOrDefault(group, 1);
            result[name] = volume;
        }

        return result;
    }
}
