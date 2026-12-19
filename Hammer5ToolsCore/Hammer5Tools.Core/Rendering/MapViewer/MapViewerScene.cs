using System.Numerics;
using System.Runtime.InteropServices;

using Hammer5Tools.Core.Format.SmartProps;
using Hammer5Tools.Core.Format.Vmap;

using ValveResourceFormat;
using ValveResourceFormat.Renderer;
using ValveResourceFormat.Utils;

namespace Hammer5Tools.Core.Rendering.MapViewer;

/// <summary>The vertex the map viewer uploads for source meshes, in the layout VRF's mesh shaders read.</summary>
[StructLayout(LayoutKind.Sequential)]
internal readonly struct MapViewerVertex(Vector3 position, Vector3 normal, Vector2 uv)
{
    /// <summary>Map-space position.</summary>
    [VertexAttribute(VertexSlot.Position, DXGI_FORMAT.UNKNOWN)]
    public readonly Vector3 Position = position;

    /// <summary>Map-space normal.</summary>
    [VertexAttribute(VertexSlot.Normal, DXGI_FORMAT.UNKNOWN)]
    public readonly Vector3 Normal = normal;

    // shortcut: a fixed tangent frame, so normal maps shade slightly off; derive tangents from UVs when it shows.
    /// <summary>Tangent and bitangent sign.</summary>
    [VertexAttribute(VertexSlot.Tangent, DXGI_FORMAT.UNKNOWN)]
    public readonly Vector4 Tangent = new(1, 0, 0, 1);

    /// <summary>Texture coordinates.</summary>
    [VertexAttribute(VertexSlot.TexCoord, DXGI_FORMAT.UNKNOWN)]
    public readonly Vector2 UV = uv;

    /// <summary>Vertex paint blend parameters; unused, as source meshes are drawn unpainted.</summary>
    [VertexAttribute(VertexSlot.TexCoord4, DXGI_FORMAT.UNKNOWN)]
    public readonly Color32 VertexPaint = default;

    /// <summary>The layout of this vertex.</summary>
    public static readonly VertexInputLayout InputLayout = VertexInputLayout.FromStruct<MapViewerVertex>();
}

/// <summary>One material's triangles of a source mesh, ready to upload.</summary>
internal sealed record MapViewerMesh(Guid Owner, string Name, string Material, MapViewerVertex[] Vertices, uint[] Indices, Vector3 Minimum, Vector3 Maximum);

/// <summary>A model to place.</summary>
internal sealed record MapViewerModel(Guid Owner, string Model, Matrix4x4 Transform, string? MaterialGroup, Vector4 Tint);

/// <summary>A node that draws nothing of its own, such as a light or a spawn point, shown as a small box.</summary>
internal sealed record MapViewerMarker(Guid Owner, Vector3 Origin);

/// <summary>
/// Everything the map viewer draws for one source VMAP, prepared without OpenGL so it can be built on a
/// worker thread. Only resource loading and upload are left for <see cref="MapViewerRenderer"/>.
/// </summary>
internal sealed class MapViewerScene
{
    /// <summary>Half the edge of a marker box, in units.</summary>
    public const float MarkerExtent = 8;

    private MapViewerScene(string path, ValveMapOutlineNode outline)
    {
        Path = path;
        Outline = outline;
    }

    /// <summary>The map file.</summary>
    public string Path { get; }

    /// <summary>The root map's node tree.</summary>
    public ValveMapOutlineNode Outline { get; }

    /// <summary>Source meshes, one per material.</summary>
    public List<MapViewerMesh> Meshes { get; } = [];

    /// <summary>Entity models and evaluated SmartProp models.</summary>
    public List<MapViewerModel> Models { get; } = [];

    /// <summary>Nodes drawn as boxes.</summary>
    public List<MapViewerMarker> Markers { get; } = [];

    /// <summary>What could not be read or drawn.</summary>
    public List<string> Diagnostics { get; } = [];

    /// <summary>The map-space box most drawn items sit in, for framing the camera; zero when nothing is drawn.</summary>
    public (Vector3 Minimum, Vector3 Maximum) Bounds { get; private set; }

    /// <summary>The number of items the renderer uploads, for progress.</summary>
    public int ItemCount => Meshes.Count + Models.Count + Markers.Count;

    /// <summary>Reads and flattens <paramref name="path"/>, evaluating its SmartProps.</summary>
    public static MapViewerScene Prepare(string path, CancellationToken cancellationToken = default)
    {
        ArgumentException.ThrowIfNullOrWhiteSpace(path);
        var document = VmapDocument.LoadInMemory(path);
        var scene = new MapViewerScene(document.Path, ValveMapOutline.Read(document));
        var flattened = new ValveMapSceneReader().Read(document);
        scene.Diagnostics.AddRange(flattened.Diagnostics);
        var drawn = new HashSet<Guid>();

        foreach (var mesh in flattened.Meshes)
        {
            cancellationToken.ThrowIfCancellationRequested();
            scene.AddMesh(mesh);
            drawn.Add(mesh.Owner);
        }

        foreach (var prop in flattened.Props)
        {
            scene.Models.Add(new MapViewerModel(prop.Owner, prop.Model, ToMatrix(prop.Transform), null, Vector4.One));
            drawn.Add(prop.Owner);
        }

        foreach (var smartProp in flattened.SmartProps)
        {
            cancellationToken.ThrowIfCancellationRequested();
            if (scene.AddSmartProp(smartProp))
            {
                drawn.Add(smartProp.Owner);
            }
        }

        scene.AddMarkers(scene.Outline, drawn, inPrefab: false);
        scene.Bounds = scene.ComputeBounds();
        return scene;
    }

    private void AddMesh(ValveMapSceneMesh mesh)
    {
        var positions = mesh.Positions.AsSpan();
        var normals = mesh.Normals.AsSpan();
        var uvs = mesh.TextureCoordinates.AsSpan();
        foreach (var subMesh in mesh.SubMeshes)
        {
            // Each material becomes its own compact vertex buffer, as VRF draws one material per mesh.
            var remap = new Dictionary<uint, uint>();
            var vertices = new List<MapViewerVertex>();
            var indices = new uint[subMesh.IndexCount];
            var minimum = new Vector3(float.PositiveInfinity);
            var maximum = new Vector3(float.NegativeInfinity);
            for (var index = 0; index < subMesh.IndexCount; index++)
            {
                var source = mesh.Indices[subMesh.IndexOffset + index];
                if (!remap.TryGetValue(source, out var target))
                {
                    var offset = (int)source;
                    var position = new Vector3(positions[offset * 3], positions[offset * 3 + 1], positions[offset * 3 + 2]);
                    var normal = normals.Length > offset * 3 + 2
                        ? new Vector3(normals[offset * 3], normals[offset * 3 + 1], normals[offset * 3 + 2])
                        : Vector3.UnitZ;
                    var uv = uvs.Length > offset * 2 + 1 ? new Vector2(uvs[offset * 2], uvs[offset * 2 + 1]) : Vector2.Zero;
                    target = (uint)vertices.Count;
                    remap[source] = target;
                    vertices.Add(new MapViewerVertex(position, normal, uv));
                    minimum = Vector3.Min(minimum, position);
                    maximum = Vector3.Max(maximum, position);
                }

                indices[index] = target;
            }

            if (vertices.Count > 0)
            {
                Meshes.Add(new MapViewerMesh(mesh.Owner, mesh.Name, subMesh.Material, [.. vertices], indices, minimum, maximum));
            }
        }
    }

    private bool AddSmartProp(ValveMapSceneSmartProp smartProp)
    {
        var file = ValveMapSceneReader.ResolveContentRelative(Path, smartProp.File);
        if (file is null)
        {
            Diagnostics.Add($"SmartProp not found: {smartProp.File}");
            return false;
        }

        // shortcut: evaluates with the document's defaults; per-placement variable overrides and nested
        // .vsmart references are not resolved yet, so some SmartProps draw only their default branch.
        var result = SmartPropEvaluator.EvaluateText(File.ReadAllText(file));
        foreach (var diagnostic in result.Diagnostics.Where(item => item.Severity == CoreDiagnosticSeverity.Error))
        {
            Diagnostics.Add($"{smartProp.File}: {diagnostic.Message}");
        }

        var placement = ToMatrix(smartProp.Transform);
        foreach (var model in result.Models)
        {
            Models.Add(new MapViewerModel(smartProp.Owner, model.ModelName, model.Transform * placement, model.MaterialGroup, model.TintColor ?? Vector4.One));
        }

        return result.Models.Count > 0;
    }

    private void AddMarkers(ValveMapOutlineNode node, HashSet<Guid> drawn, bool inPrefab)
    {
        // Entities without a model and SmartProps that evaluated to nothing get a box, so they can be seen and picked.
        if (!inPrefab && !node.Hidden && node.Origin is { } origin && !drawn.Contains(node.Id)
            && (node.EntityClass is not null || node.ClassName == "CMapSmartProp"))
        {
            Markers.Add(new MapViewerMarker(node.Id, origin));
        }

        if (node.Hidden)
        {
            return;
        }

        foreach (var child in node.Children)
        {
            AddMarkers(child, drawn, inPrefab || node.ClassName is "CMapPrefab" or "CMapInstance");
        }
    }

    private (Vector3, Vector3) ComputeBounds()
    {
        // Framing on the full extent shows a speck when a few items sit far out (3D skybox, distant instances),
        // so take the 5th to 95th percentile of item centres on each axis.
        var centres = Meshes.Select(mesh => (mesh.Minimum + mesh.Maximum) / 2)
            .Concat(Models.Select(model => model.Transform.Translation))
            .Concat(Markers.Select(marker => marker.Origin))
            .ToArray();
        if (centres.Length == 0)
        {
            return (Vector3.Zero, Vector3.Zero);
        }

        float Percentile(Func<Vector3, float> axis, float fraction)
        {
            var values = centres.Select(axis).Order().ToArray();
            return values[(int)MathF.Round((values.Length - 1) * fraction)];
        }

        return (
            new Vector3(Percentile(v => v.X, 0.05f), Percentile(v => v.Y, 0.05f), Percentile(v => v.Z, 0.05f)),
            new Vector3(Percentile(v => v.X, 0.95f), Percentile(v => v.Y, 0.95f), Percentile(v => v.Z, 0.95f)));
    }

    private static Matrix4x4 ToMatrix(IReadOnlyList<float> values) => new(
        values[0], values[1], values[2], values[3], values[4], values[5], values[6], values[7],
        values[8], values[9], values[10], values[11], values[12], values[13], values[14], values[15]);
}
