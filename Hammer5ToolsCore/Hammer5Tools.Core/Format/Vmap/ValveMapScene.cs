using System.Collections.Immutable;

namespace Hammer5Tools.Core.Format.Vmap;

/// <summary>One contiguous index range of a <see cref="ValveMapSceneMesh"/> sharing a material.</summary>
public sealed record ValveMapSceneSubMesh(int IndexOffset, int IndexCount, string Material);

/// <summary>
/// A triangulated brush/displacement mesh, already baked into world space so the
/// viewer draws it with an identity transform.
/// </summary>
public sealed record ValveMapSceneMesh(
    string Name,
    ImmutableArray<float> Positions,
    ImmutableArray<float> Normals,
    ImmutableArray<float> TextureCoordinates,
    ImmutableArray<uint> Indices,
    ImmutableArray<ValveMapSceneSubMesh> SubMeshes,
    Guid Owner = default)
{
    /// <summary>Per-vertex tangent and bitangent sign (4 floats each), or empty when the mesh has none.</summary>
    public ImmutableArray<float> Tangents { get; init; } = [];

    /// <summary>Per-vertex paint blend weights (4 floats each, 0-255), or empty when the mesh is unpainted.</summary>
    public ImmutableArray<float> VertexPaintBlend { get; init; } = [];

    /// <summary>Per-vertex paint tint (4 floats each, 0-255), or empty when the mesh is unpainted.</summary>
    public ImmutableArray<float> VertexPaintTint { get; init; } = [];
}

/// <summary>A point or brush entity: its class, keyvalues and world transform, for editor helpers such as lights.</summary>
public sealed record ValveMapSceneEntity(
    string ClassName,
    ImmutableArray<float> Transform,
    IReadOnlyDictionary<string, string> Properties,
    Guid Id,
    Guid Owner = default);

/// <summary>A model placement (prop_static and every other entity carrying a <c>model</c> key).</summary>
public sealed record ValveMapSceneProp(
    string Name,
    string ClassName,
    string Model,
    ImmutableArray<float> Transform,
    Guid Owner = default);

/// <summary>
/// A <c>CMapSmartProp</c> placement: the referenced <c>.vsmart</c>, its world transform, and the
/// per-placement parameter overrides Hammer stores under <c>nodeData</c>.
/// </summary>
public sealed record ValveMapSceneSmartProp(
    string Name,
    string File,
    ImmutableArray<float> Transform,
    IReadOnlyDictionary<string, object?> Variables,
    Guid Owner = default);

/// <summary>Vmap reading experiments: the renderable projection of an uncompiled VMAP.</summary>
/// <remarks>
/// <c>Owner</c> on every scene item is the DMX id of the root-map node that placed it: the item's
/// own node, or the prefab or instance node it was expanded from. It is not part of the binary contract.
/// </remarks>
public sealed record ValveMapScene(
    string Path,
    ImmutableArray<ValveMapSceneMesh> Meshes,
    ImmutableArray<ValveMapSceneProp> Props,
    ImmutableArray<ValveMapSceneSmartProp> SmartProps,
    ImmutableArray<string> Diagnostics)
{
    /// <summary>Every entity, with or without a model; not part of the binary contract.</summary>
    public ImmutableArray<ValveMapSceneEntity> Entities { get; init; } = [];
}
