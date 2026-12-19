using System.Globalization;
using System.Text;
using System.Text.Json;

using ValveKeyValue;
using ValveResourceFormat.Serialization.KeyValues;

namespace Hammer5Tools.Core.Format.SoundEvents;

/// <summary>Parses <c>.vsndevts</c> KeyValues3 text into JSON for the sound event editor.</summary>
public static class SoundEventText
{
    private const string Header =
        "<!-- kv3 encoding:text:version{e21c7f3c-8a33-41c5-9977-a76d3a32aa0d} format:generic:version{7412167c-06e9-4698-aff2-e63eb59037e7} -->";

    /// <summary>
    /// Converts KV3 text (with or without the KV3 header and outer braces) to JSON. Integers stay integers and
    /// floating-point values keep a decimal point, so saving a document does not turn 1.0 into 1.
    /// </summary>
    public static string ToJson(string text)
    {
        ArgumentNullException.ThrowIfNull(text);
        if (!text.Contains("<!-- kv3 encoding:", StringComparison.Ordinal))
            text = $"{Header}\n{{{text}\n}}";
        using var input = new MemoryStream(Encoding.UTF8.GetBytes(text));
        var root = KVDocumentExtensions.ParseKV3(input).Root;
        using var output = new MemoryStream();
        using (var writer = new Utf8JsonWriter(output))
            Write(writer, root);
        return Encoding.UTF8.GetString(output.ToArray());
    }

    private static void Write(Utf8JsonWriter writer, KVObject value)
    {
        switch (value.ValueType)
        {
            case KVValueType.Null:
                writer.WriteNullValue();
                break;
            case KVValueType.Collection:
                writer.WriteStartObject();
                foreach (var (name, child) in value.Children)
                {
                    writer.WritePropertyName(name);
                    Write(writer, child);
                }
                writer.WriteEndObject();
                break;
            case KVValueType.Array:
                writer.WriteStartArray();
                foreach (var child in value.AsArraySpan())
                    Write(writer, child);
                writer.WriteEndArray();
                break;
            case KVValueType.Boolean:
                writer.WriteBooleanValue(value.ToBoolean(null));
                break;
            case KVValueType.String:
                writer.WriteStringValue(value.ToString(null));
                break;
            case KVValueType.FloatingPoint:
                Number(writer, value.ToSingle(null).ToString("R", CultureInfo.InvariantCulture));
                break;
            case KVValueType.FloatingPoint64:
                Number(writer, value.ToDouble(null).ToString("R", CultureInfo.InvariantCulture));
                break;
            case KVValueType.Int16 or KVValueType.Int32 or KVValueType.Int64 or KVValueType.Pointer:
                writer.WriteNumberValue(value.ToInt64(null));
                break;
            case KVValueType.UInt16 or KVValueType.UInt32 or KVValueType.UInt64:
                writer.WriteNumberValue(value.ToUInt64(null));
                break;
            case KVValueType.BinaryBlob:
                writer.WriteBase64StringValue(value.AsBlob());
                break;
            default:
                throw new InvalidDataException($"Unsupported KV3 value type: {value.ValueType}");
        }
    }

    private static void Number(Utf8JsonWriter writer, string text)
    {
        if (text is "NaN" or "Infinity" or "-Infinity" or "∞" or "-∞")
        {
            writer.WriteNullValue();
            return;
        }
        writer.WriteRawValue(text.AsSpan().IndexOfAny(".eE") >= 0 ? text : text + ".0", skipInputValidation: true);
    }
}
