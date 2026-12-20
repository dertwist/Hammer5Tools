using System.Linq;
using System.Text.Json;
using System.Text.Json.Nodes;

using ValveKeyValue;

namespace Hammer5Tools.Core.Format.SmartProps;

internal static class SmartPropJsonConverter
{
    public static KVObject Convert(string json)
    {
        using var document = JsonDocument.Parse(json);
        return ConvertValue(document.RootElement);
    }

    /// <summary>
    /// Converts a parsed node directly, without writing it to text and parsing it again. Every
    /// <c>m_nElementID</c> inside <paramref name="shiftRoot"/> (a node of this tree) is offset by
    /// <paramref name="shift"/>, which lets placement passes evaluate re-salted copies of a subtree
    /// without cloning the document.
    /// </summary>
    public static KVObject Convert(JsonNode? node, JsonNode? shiftRoot = null, long shift = 0)
        => ConvertNode(node, shiftRoot, shift, shifting: false);

    /// <summary>
    /// Like <see cref="Convert(JsonNode?, JsonNode?, long)"/> for a tree already converted to
    /// <paramref name="converted"/>: only the path down to <paramref name="shiftRoot"/> and its
    /// subtree are rebuilt, every other branch is shared with <paramref name="converted"/>.
    /// Evaluation only reads the KV tree, so sharing is safe.
    /// </summary>
    public static KVObject ConvertShifted(JsonNode root, KVObject converted, JsonNode shiftRoot, long shift)
    {
        var path = new HashSet<JsonNode>(ReferenceEqualityComparer.Instance);
        for (var node = shiftRoot.Parent; node is not null; node = node.Parent)
            path.Add(node);
        return Rebuild(root, converted);

        KVObject Rebuild(JsonNode node, KVObject kv)
        {
            if (ReferenceEquals(node, shiftRoot))
                return ConvertNode(node, shiftRoot, shift, shifting: true);
            if (!path.Contains(node))
                return kv;
            if (node is JsonArray array)
            {
                var result = KVObject.Array(array.Count);
                for (var i = 0; i < array.Count; i++)
                    result.Add(array[i] is { } item ? Rebuild(item, kv[i]) : kv[i]);
                return result;
            }
            var obj = (JsonObject)node;
            var copy = KVObject.Collection(obj.Count);
            foreach (var (name, child) in obj)
                copy[name] = child is null ? kv[name] : Rebuild(child, kv[name]);
            return copy;
        }
    }

    private static KVObject ConvertNode(JsonNode? node, JsonNode? shiftRoot, long shift, bool shifting)
    {
        shifting |= shiftRoot is not null && ReferenceEquals(node, shiftRoot);
        switch (node)
        {
            case null:
                return KVObject.Null();
            case JsonObject obj:
                {
                    var result = KVObject.Collection(obj.Count);
                    foreach (var (name, child) in obj)
                    {
                        if (name == "m_Expression" && child is JsonValue number && number.GetValueKind() == JsonValueKind.Number)
                            result[name] = new KVObject(number.ToJsonString());  // see ConvertObject
                        else if (shifting && name == "m_nElementID" && child is JsonValue id && id.TryGetValue<int>(out var elementId))
                            result[name] = new KVObject((int)(elementId + shift));
                        else
                            result[name] = ConvertNode(child, shiftRoot, shift, shifting);
                    }
                    return result;
                }
            case JsonArray array:
                {
                    var result = KVObject.Array(array.Count);
                    foreach (var item in array)
                        result.Add(ConvertNode(item, shiftRoot, shift, shifting));
                    return result;
                }
            default:
                {
                    var value = (JsonValue)node;
                    return value.GetValueKind() switch
                    {
                        JsonValueKind.String => new KVObject(value.GetValue<string>()),
                        JsonValueKind.Number when TryReadInt(value, out var integer) => new KVObject(integer),
                        JsonValueKind.Number => new KVObject(ReadFloat(value)),
                        JsonValueKind.True => new KVObject(true),
                        JsonValueKind.False => new KVObject(false),
                        JsonValueKind.Null => KVObject.Null(),
                        _ => new KVObject(string.Empty),
                    };
                }
        }
    }

    // Same integer test as the text route: whole numbers that fit Int32 stay integers.
    private static bool TryReadInt(JsonValue value, out int result)
    {
        if (value.TryGetValue(out result))
            return true;
        if (value.TryGetValue<long>(out var int64) && int64 is >= int.MinValue and <= int.MaxValue)
        {
            result = (int)int64;
            return true;
        }
        return false;
    }

    // Nodes built in code hold their CLR type (long, double, ...); parsed ones hold a JsonElement.
    private static float ReadFloat(JsonValue value)
    {
        if (value.TryGetValue<float>(out var single))
            return single;
        if (value.TryGetValue<double>(out var dbl))
            return (float)dbl;
        if (value.TryGetValue<long>(out var int64))
            return int64;
        return float.Parse(value.ToJsonString(), System.Globalization.CultureInfo.InvariantCulture);
    }

    private static KVObject ConvertValue(JsonElement element)
    {
        return element.ValueKind switch
        {
            JsonValueKind.Object => ConvertObject(element),
            JsonValueKind.Array => ConvertArray(element),
            JsonValueKind.String => new KVObject(element.GetString() ?? string.Empty),
            JsonValueKind.Number when element.TryGetInt32(out var value) => new KVObject(value),
            JsonValueKind.Number => new KVObject(element.GetSingle()),
            JsonValueKind.True => new KVObject(true),
            JsonValueKind.False => new KVObject(false),
            JsonValueKind.Null => KVObject.Null(),
            _ => new KVObject(string.Empty),
        };
    }

    private static KVObject ConvertObject(JsonElement element)
    {
        var result = KVObject.Collection();
        foreach (var property in element.EnumerateObject())
        {
            // m_Expression is always expression source text, but a numeric-looking one (e.g.
            // "1") can arrive here as a JSON number — the KV3 text parser doesn't distinguish a
            // quoted "1" from a bare 1 by content, only by the surrounding grammar, and that
            // distinction is already lost by the time SmartPropDocumentSerializer hands us JSON.
            // VRF's expression resolver requires m_Expression to be a string and silently no-ops
            // the whole containing value otherwise, so coerce it back here before it reaches VRF.
            result[property.Name] = property.Name == "m_Expression" && property.Value.ValueKind == JsonValueKind.Number
                ? new KVObject(property.Value.GetRawText())
                : ConvertValue(property.Value);
        }
        return result;
    }

    private static KVObject ConvertArray(JsonElement element)
    {
        var result = KVObject.Array(element.GetArrayLength());
        foreach (var item in element.EnumerateArray())
        {
            result.Add(ConvertValue(item));
        }
        return result;
    }

    /// <summary>
    /// Same fix as <see cref="ConvertObject"/>'s m_Expression guard, applied directly to a KV3
    /// document parsed straight from text (<c>SmartPropEvaluator.EvaluateText</c> never goes
    /// through this converter's JSON path, so a numeric-looking m_Expression there is never
    /// coerced back to a string unless this walk does it).
    /// </summary>
    public static void NormalizeExpressionStrings(KVObject node)
    {
        if (node.ValueType is not (KVValueType.Collection or KVValueType.Array))
            return;

        // Snapshot first: reassigning node[name] below (an existing-key overwrite) can
        // invalidate the live Children enumerator mid-walk.
        foreach (var (name, child) in node.Children.ToArray())
        {
            if (node.ValueType == KVValueType.Collection && name == "m_Expression" && IsNumeric(child.ValueType))
                node[name] = new KVObject(child.ToString(null));
            else
                NormalizeExpressionStrings(child);
        }
    }

    private static bool IsNumeric(KVValueType type) => type is
        KVValueType.Int16 or KVValueType.Int32 or KVValueType.Int64
        or KVValueType.UInt16 or KVValueType.UInt32 or KVValueType.UInt64
        or KVValueType.FloatingPoint or KVValueType.FloatingPoint64 or KVValueType.Pointer;
}
