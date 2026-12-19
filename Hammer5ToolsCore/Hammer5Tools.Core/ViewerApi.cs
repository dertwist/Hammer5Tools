using System.Buffers;
using System.Collections.Concurrent;
using System.Diagnostics.CodeAnalysis;
using System.Numerics;
using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;
using System.Text.Json;

using Hammer5Tools.Core.Format.Vmap;
using Hammer5Tools.Core.Rendering.MapViewer;

namespace Hammer5Tools.Core;

/// <summary>
/// NativeAOT ABI for the map viewer. <c>prepare</c> reads a source VMAP without OpenGL, so it can run on a
/// worker thread, and returns a scene handle with the outline. Every other export needs the caller's
/// OpenGL 4.6 core context current on the calling thread: <c>create</c> a viewer, <c>show</c> a prepared
/// scene in it, then <c>render</c> once per frame, which also uploads the scene a little at a time.
/// </summary>
internal static unsafe class ViewerApi
{
    private static readonly ConcurrentDictionary<long, MapViewerScene> Scenes = new();
    private static readonly ConcurrentDictionary<long, MapViewerRenderer> Viewers = new();
    private static long nextHandle;

    [DynamicDependency(DynamicallyAccessedMemberTypes.PublicParameterlessConstructor, "Datamodel.Codecs.Binary", "Datamodel.NET")]
    [DynamicDependency(DynamicallyAccessedMemberTypes.PublicParameterlessConstructor, "Datamodel.Codecs.KeyValues2", "Datamodel.NET")]
    /// <summary>
    /// Request: {path}. Response: {scene, outline, bounds, counts, visibilityGroups, selectionSets, hidden, diagnostics}.
    /// A group is {name, count, ids, children}. No OpenGL needed.
    /// </summary>
    [UnmanagedCallersOnly(EntryPoint = "h5t_viewer_prepare_json", CallConvs = [typeof(CallConvCdecl)])]
    public static int Prepare(byte* request, int requestLength, byte** output, int* outputLength) =>
        NativeInterop.Invoke(output, outputLength, () =>
        {
            var root = JsonElement.Parse(NativeInterop.ReadUtf8(request, requestLength));
            var scene = MapViewerScene.Prepare(RequireString(root, "path"));
            var handle = Interlocked.Increment(ref nextHandle);
            Scenes[handle] = scene;
            return Write(writer =>
            {
                writer.WriteNumber("scene", handle);
                writer.WritePropertyName("outline");
                WriteOutline(writer, scene.Outline);
                writer.WritePropertyName("bounds");
                writer.WriteStartArray();
                foreach (var value in new[] { scene.Bounds.Minimum, scene.Bounds.Maximum })
                {
                    WriteVector(writer, value);
                }

                writer.WriteEndArray();
                writer.WriteNumber("meshes", scene.Meshes.Count);
                writer.WriteNumber("models", scene.Models.Count);
                writer.WriteNumber("markers", scene.Markers.Count);
                writer.WriteNumber("entities", scene.Entities.Count);
                WriteGroups(writer, "visibilityGroups", scene.VisibilityGroups);
                WriteGroups(writer, "selectionSets", scene.SelectionSets);
                writer.WriteStartArray("hidden");
                foreach (var id in scene.Hidden)
                {
                    writer.WriteStringValue(id);
                }

                writer.WriteEndArray();
                writer.WriteStartArray("diagnostics");
                foreach (var diagnostic in scene.Diagnostics)
                {
                    writer.WriteStringValue(diagnostic);
                }

                writer.WriteEndArray();
            });
        });

    /// <summary>Request: {scene}. Releases a prepared scene that was not shown.</summary>
    [UnmanagedCallersOnly(EntryPoint = "h5t_viewer_release_scene_json", CallConvs = [typeof(CallConvCdecl)])]
    public static int ReleaseScene(byte* request, int requestLength, byte** output, int* outputLength) =>
        NativeInterop.Invoke(output, outputLength, () =>
        {
            var root = JsonElement.Parse(NativeInterop.ReadUtf8(request, requestLength));
            Scenes.TryRemove(root.GetProperty("scene").GetInt64(), out _);
            return Write(_ => { });
        });

    /// <summary>Request: {gameDirectory, addon?}. Response: {viewer}. Context current.</summary>
    [UnmanagedCallersOnly(EntryPoint = "h5t_viewer_create_json", CallConvs = [typeof(CallConvCdecl)])]
    public static int Create(byte* request, int requestLength, byte** output, int* outputLength) =>
        NativeInterop.Invoke(output, outputLength, () =>
        {
            var root = JsonElement.Parse(NativeInterop.ReadUtf8(request, requestLength));
            var viewer = new MapViewerRenderer(RequireString(root, "gameDirectory"), OptionalString(root, "addon") ?? "");
            var handle = Interlocked.Increment(ref nextHandle);
            Viewers[handle] = viewer;
            return Write(writer => writer.WriteNumber("viewer", handle));
        });

    /// <summary>Request: {viewer, scene}. Starts uploading the scene, which the viewer then owns. Context current.</summary>
    [UnmanagedCallersOnly(EntryPoint = "h5t_viewer_show_json", CallConvs = [typeof(CallConvCdecl)])]
    public static int Show(byte* request, int requestLength, byte** output, int* outputLength) =>
        NativeInterop.Invoke(output, outputLength, () =>
        {
            var root = JsonElement.Parse(NativeInterop.ReadUtf8(request, requestLength));
            var viewer = GetViewer(root);
            if (!Scenes.TryRemove(root.GetProperty("scene").GetInt64(), out var scene))
                throw new ArgumentException("Unknown scene handle.");
            viewer.Show(scene);
            return Write(writer => writer.WriteNumber("total", scene.ItemCount));
        });

    /// <summary>
    /// Request: {viewer, framebuffer, width, height, eye:[x,y,z], target:[x,y,z], shading?, grid?, gridStep?,
    /// budgetMs?, pick?:[x,y], completeTextures?, tools?}. Response: {loaded, total, picks:[id|null], messages:[text]}. Context current.
    /// </summary>
    [UnmanagedCallersOnly(EntryPoint = "h5t_viewer_render_json", CallConvs = [typeof(CallConvCdecl)])]
    public static int Render(byte* request, int requestLength, byte** output, int* outputLength) =>
        NativeInterop.Invoke(output, outputLength, () =>
        {
            var root = JsonElement.Parse(NativeInterop.ReadUtf8(request, requestLength));
            var viewer = GetViewer(root);
            (int, int)? pick = root.TryGetProperty("pick", out var pickValue) && pickValue.ValueKind == JsonValueKind.Array
                ? (pickValue[0].GetInt32(), pickValue[1].GetInt32())
                : null;
            var shading = OptionalString(root, "shading") switch
            {
                null or "lit" => MapViewerShading.Lit,
                "unlit" => MapViewerShading.Unlit,
                "wireframe" => MapViewerShading.Wireframe,
                var other => throw new ArgumentException($"Unknown shading '{other}'."),
            };
            var result = viewer.Render(new MapViewerFrame(
                root.GetProperty("framebuffer").GetInt32(),
                root.GetProperty("width").GetInt32(),
                root.GetProperty("height").GetInt32(),
                ReadVector(root.GetProperty("eye")),
                ReadVector(root.GetProperty("target")),
                shading,
                !root.TryGetProperty("grid", out var grid) || grid.GetBoolean(),
                root.TryGetProperty("gridStep", out var step) ? step.GetSingle() : 16,
                root.TryGetProperty("budgetMs", out var budget) ? budget.GetInt32() : 12,
                pick,
                root.TryGetProperty("completeTextures", out var complete) && complete.GetBoolean(),
                root.TryGetProperty("tools", out var tools) && tools.GetBoolean()));
            return Write(writer =>
            {
                writer.WriteNumber("loaded", result.Loaded);
                writer.WriteNumber("total", result.Total);
                writer.WriteStartArray("picks");
                foreach (var id in result.Picks)
                {
                    if (id is { } value)
                        writer.WriteStringValue(value);
                    else
                        writer.WriteNullValue();
                }

                writer.WriteEndArray();
                writer.WriteStartArray("messages");
                foreach (var message in result.Messages)
                {
                    writer.WriteStringValue(message);
                }

                writer.WriteEndArray();
            });
        });

    /// <summary>Request: {viewer, ids:[id]}. Outlines the nodes the ids own. Context current.</summary>
    [UnmanagedCallersOnly(EntryPoint = "h5t_viewer_select_json", CallConvs = [typeof(CallConvCdecl)])]
    public static int Select(byte* request, int requestLength, byte** output, int* outputLength) =>
        NativeInterop.Invoke(output, outputLength, () =>
        {
            var root = JsonElement.Parse(NativeInterop.ReadUtf8(request, requestLength));
            GetViewer(root).Select(root.GetProperty("ids").EnumerateArray().Select(id => id.GetGuid()));
            return Write(_ => { });
        });

    /// <summary>Request: {viewer, ids:[id]}. Hides the nodes the ids own, replacing the previous hidden set. Context current.</summary>
    [UnmanagedCallersOnly(EntryPoint = "h5t_viewer_hide_json", CallConvs = [typeof(CallConvCdecl)])]
    public static int Hide(byte* request, int requestLength, byte** output, int* outputLength) =>
        NativeInterop.Invoke(output, outputLength, () =>
        {
            var root = JsonElement.Parse(NativeInterop.ReadUtf8(request, requestLength));
            GetViewer(root).Hide(root.GetProperty("ids").EnumerateArray().Select(id => id.GetGuid()));
            return Write(_ => { });
        });

    /// <summary>Request: {viewer}. Releases the viewer's GPU objects. Context current.</summary>
    [UnmanagedCallersOnly(EntryPoint = "h5t_viewer_destroy_json", CallConvs = [typeof(CallConvCdecl)])]
    public static int Destroy(byte* request, int requestLength, byte** output, int* outputLength) =>
        NativeInterop.Invoke(output, outputLength, () =>
        {
            var root = JsonElement.Parse(NativeInterop.ReadUtf8(request, requestLength));
            if (Viewers.TryRemove(root.GetProperty("viewer").GetInt64(), out var viewer))
                viewer.Dispose();
            return Write(_ => { });
        });

    private static MapViewerRenderer GetViewer(JsonElement root) =>
        Viewers.TryGetValue(root.GetProperty("viewer").GetInt64(), out var viewer)
            ? viewer
            : throw new ArgumentException("Unknown viewer handle.");

    private static void WriteOutline(Utf8JsonWriter writer, ValveMapOutlineNode node)
    {
        writer.WriteStartObject();
        writer.WriteString("id", node.Id);
        writer.WriteString("class", node.ClassName);
        writer.WriteString("label", node.Label);
        if (node.EntityClass is not null)
            writer.WriteString("entityClass", node.EntityClass);
        if (node.TargetName is not null)
            writer.WriteString("targetName", node.TargetName);
        if (node.Hidden)
            writer.WriteBoolean("hidden", true);
        if (node.Origin is { } origin)
        {
            writer.WritePropertyName("origin");
            WriteVector(writer, origin);
        }

        if (node.Properties.Count > 0)
        {
            writer.WriteStartObject("properties");
            foreach (var (key, value) in node.Properties)
            {
                writer.WriteString(key, value);
            }

            writer.WriteEndObject();
        }

        if (node.Children.Count > 0)
        {
            writer.WriteStartArray("children");
            foreach (var child in node.Children)
            {
                WriteOutline(writer, child);
            }

            writer.WriteEndArray();
        }

        writer.WriteEndObject();
    }

    private static void WriteGroups(Utf8JsonWriter writer, string name, IEnumerable<MapViewerGroup> groups)
    {
        writer.WriteStartArray(name);
        foreach (var group in groups)
        {
            writer.WriteStartObject();
            writer.WriteString("name", group.Name);
            writer.WriteNumber("count", group.Count);
            writer.WriteStartArray("ids");
            foreach (var id in group.Ids)
            {
                writer.WriteStringValue(id);
            }

            writer.WriteEndArray();
            WriteGroups(writer, "children", group.Children);
            writer.WriteEndObject();
        }

        writer.WriteEndArray();
    }

    private static void WriteVector(Utf8JsonWriter writer, Vector3 value)
    {
        writer.WriteStartArray();
        writer.WriteNumberValue(value.X);
        writer.WriteNumberValue(value.Y);
        writer.WriteNumberValue(value.Z);
        writer.WriteEndArray();
    }

    private static Vector3 ReadVector(JsonElement value) =>
        new(value[0].GetSingle(), value[1].GetSingle(), value[2].GetSingle());

    private static byte[] Write(Action<Utf8JsonWriter> body)
    {
        var buffer = new ArrayBufferWriter<byte>();
        using (var writer = new Utf8JsonWriter(buffer))
        {
            writer.WriteStartObject();
            body(writer);
            writer.WriteEndObject();
        }

        return buffer.WrittenSpan.ToArray();
    }

    private static string RequireString(JsonElement root, string name) =>
        OptionalString(root, name) is { Length: > 0 } value ? value : throw new ArgumentException($"'{name}' is required.");

    private static string? OptionalString(JsonElement root, string name) =>
        root.TryGetProperty(name, out var value) && value.ValueKind == JsonValueKind.String ? value.GetString() : null;
}
