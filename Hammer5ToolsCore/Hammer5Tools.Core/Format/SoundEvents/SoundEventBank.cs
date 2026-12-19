using System.Globalization;
using System.Text.Json;
using ValveKeyValue;

namespace Hammer5Tools.Core.Format.SoundEvents;

/// <summary>Reads loosely typed sound event values: strings, numbers, booleans, lists and objects.</summary>
public static class SoundEventValue
{
    /// <summary>Converts a JSON element to plain values (Dictionary, List, double, bool, string).</summary>
    public static object? FromJson(JsonElement element) => element.ValueKind switch
    {
        JsonValueKind.Object => element.EnumerateObject().ToDictionary(property => property.Name, property => FromJson(property.Value), StringComparer.OrdinalIgnoreCase),
        JsonValueKind.Array => element.EnumerateArray().Select(FromJson).ToList(),
        JsonValueKind.Number => element.GetDouble(),
        JsonValueKind.True => true,
        JsonValueKind.False => false,
        JsonValueKind.String => element.GetString(),
        _ => null,
    };

    /// <summary>Converts a KV3 value to plain values.</summary>
    public static object? FromKv(KVObject value) => value.ValueType switch
    {
        KVValueType.Collection => value.Children.Where(child => child.Key is not null)
            .GroupBy(child => child.Key, StringComparer.OrdinalIgnoreCase)
            .ToDictionary(group => group.Key, group => FromKv(group.Last().Value), StringComparer.OrdinalIgnoreCase),
        KVValueType.Array => value.Values.Select(FromKv).ToList(),
        KVValueType.Boolean => value.ToBoolean(CultureInfo.InvariantCulture),
        KVValueType.FloatingPoint or KVValueType.FloatingPoint64 => value.ToDouble(CultureInfo.InvariantCulture),
        KVValueType.Int16 or KVValueType.Int32 or KVValueType.Int64 or KVValueType.UInt16 or KVValueType.UInt32 or KVValueType.UInt64
            => (double)value.ToInt64(CultureInfo.InvariantCulture),
        KVValueType.Null => null,
        _ => value.ToString(CultureInfo.InvariantCulture),
    };

    /// <summary>Reads a number, accepting numeric strings.</summary>
    public static bool TryNumber(object? value, out double number)
    {
        switch (value)
        {
            case double d:
                number = d;
                return true;
            case bool b:
                number = b ? 1 : 0;
                return true;
            case string s when double.TryParse(s, NumberStyles.Float, CultureInfo.InvariantCulture, out var parsed):
                number = parsed;
                return true;
            default:
                number = 0;
                return false;
        }
    }

    /// <summary>Reads a boolean, accepting numbers and "true"/"false" strings.</summary>
    public static bool? Bool(object? value) => value switch
    {
        bool b => b,
        double d => d != 0,
        string s when bool.TryParse(s, out var parsed) => parsed,
        _ => null,
    };

    /// <summary>Reads a string or list of strings, dropping empty entries.</summary>
    public static IReadOnlyList<string> Strings(object? value) => value switch
    {
        string s when s.Length > 0 => [s],
        List<object?> list => [.. list.OfType<string>().Where(s => s.Length > 0)],
        _ => [],
    };

    /// <summary>Reads a three-component vector.</summary>
    public static Vector3? Vector(object? value)
    {
        if (value is List<object?> list && list.Count >= 3 && TryNumber(list[0], out var x) && TryNumber(list[1], out var y) && TryNumber(list[2], out var z))
            return new Vector3((float)x, (float)y, (float)z);
        if (value is string text)
        {
            var parts = text.Split([' ', ','], StringSplitOptions.RemoveEmptyEntries);
            if (parts.Length >= 3 && TryNumber(parts[0], out x) && TryNumber(parts[1], out y) && TryNumber(parts[2], out z))
                return new Vector3((float)x, (float)y, (float)z);
        }

        return null;
    }
}

/// <summary>
/// Sound event definitions by name (case-insensitive) with <c>base</c> inheritance resolved:
/// the event's own keys win, a string base also gives its <c>type</c>, an array base merges each fragment's
/// <c>event_name</c> in order without its <c>type</c>.
/// </summary>
/// <remarks>Base resolution follows ValveResourceFormat Renderer/Audio/SoundEventBank.cs @4f6b5314 (MIT).</remarks>
public sealed class SoundEventBank
{
    private const int MaxDepth = 8;
    private readonly Dictionary<string, Dictionary<string, object?>> events = new(StringComparer.OrdinalIgnoreCase);
    private readonly Func<string, Dictionary<string, object?>?>? fallback;

    /// <summary>Creates a bank that asks <paramref name="fallback"/> for events it does not hold (for example game events).</summary>
    public SoundEventBank(Func<string, Dictionary<string, object?>?>? fallback = null) => this.fallback = fallback;

    /// <summary>Adds or replaces an event.</summary>
    public void Add(string name, Dictionary<string, object?> data) => events[name] = data;

    /// <summary>Adds every top-level event of a JSON object.</summary>
    public void AddJson(JsonElement document)
    {
        foreach (var property in document.EnumerateObject())
        {
            if (SoundEventValue.FromJson(property.Value) is Dictionary<string, object?> data)
                Add(property.Name, data);
        }
    }

    /// <summary>Parses the events of KV3 text (a .vsndevts file).</summary>
    public static Dictionary<string, Dictionary<string, object?>> ParseKv3(string text)
    {
        using var stream = new MemoryStream(System.Text.Encoding.UTF8.GetBytes(text));
        var root = KVSerializer.Create(KVSerializationFormat.KeyValues3Text).Deserialize(stream);
        var result = new Dictionary<string, Dictionary<string, object?>>(StringComparer.OrdinalIgnoreCase);
        foreach (var child in root.Root.Children)
        {
            if (child.Key is not null && SoundEventValue.FromKv(child.Value) is Dictionary<string, object?> data)
                result[child.Key] = data;
        }

        return result;
    }

    /// <summary>Returns the unresolved event data, or null.</summary>
    public Dictionary<string, object?>? Raw(string name) =>
        events.TryGetValue(name, out var data) ? data : fallback?.Invoke(name);

    /// <summary>Returns the event with its base chain merged in, or null when it does not exist.</summary>
    public Dictionary<string, object?>? Resolve(string name) => Resolve(name, 0);

    private Dictionary<string, object?>? Resolve(string name, int depth)
    {
        var data = Raw(name);
        if (data is null || depth > MaxDepth || !data.TryGetValue("base", out var baseValue))
            return data;

        var merged = new Dictionary<string, object?>(StringComparer.OrdinalIgnoreCase);
        foreach (var (key, value) in data)
        {
            if (!key.Equals("base", StringComparison.OrdinalIgnoreCase))
                merged[key] = value;
        }

        if (baseValue is List<object?> fragments)
        {
            foreach (var fragment in fragments)
            {
                if (fragment is Dictionary<string, object?> map && map.TryGetValue("event_name", out var fragmentName) && fragmentName is string fragmentText)
                    MergeBase(merged, fragmentText, depth, inheritType: false);
            }
        }
        else if (baseValue is string baseName)
        {
            MergeBase(merged, baseName, depth, inheritType: true);
        }

        return merged;
    }

    private void MergeBase(Dictionary<string, object?> merged, string baseName, int depth, bool inheritType)
    {
        if (baseName.Length == 0 || Resolve(baseName, depth + 1) is not { } resolved)
            return;

        foreach (var (key, value) in resolved)
        {
            if (!inheritType && key.Equals("type", StringComparison.OrdinalIgnoreCase))
                continue;
            merged.TryAdd(key, value);
        }
    }
}
