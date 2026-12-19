using System.Collections.Immutable;
using System.Globalization;
using System.Numerics;

using Hammer5Tools.Core.Format.Vmap;

using ValveKeyValue;

using ValveResourceFormat;
using ValveResourceFormat.IO.Fgd;
using ValveResourceFormat.Renderer;
using ValveResourceFormat.Renderer.Editor.Entities;
using ValveResourceFormat.Renderer.Editor.Helpers;
using ValveResourceFormat.Renderer.Editor.ToolRender;
using ValveResourceFormat.Renderer.SceneNodes;
using ValveResourceFormat.ResourceTypes;
using ValveResourceFormat.Serialization.KeyValues;
using ValveResourceFormat.Utils;

namespace Hammer5Tools.Core.Rendering.MapViewer;

/// <summary>
/// A source-map entity as VRF's editor helpers see it, so lights, the sky, fog, tonemapping, icons and editor
/// models come from VRF's own Hammer preview code rather than from ours.
/// </summary>
internal sealed class MapViewerEntity : IHelperOwner
{
    private static readonly ImmutableArray<WorldLayer> EntityLayers = [WorldLayer.Entities];

    private readonly IReadOnlyList<MapViewerEntity> all;
    private readonly Action<Guid, SceneNode> add;

    public MapViewerEntity(Scene scene, ValveMapSceneEntity source, EntityLump lump, EntityClass? entityClass,
        IReadOnlyList<MapViewerEntity> all, Action<Guid, SceneNode> add)
    {
        Scene = scene;
        Owner = source.Owner;
        Classname = source.ClassName;
        EntityClass = entityClass;
        this.all = all;
        this.add = add;
        Transform = MapViewerScene.ToMatrix(source.Transform);
        Matrix4x4.Decompose(Transform, out var scale, out var rotation, out var origin);
        RigidTransform = Matrix4x4.CreateFromQuaternion(rotation) * Matrix4x4.CreateTranslation(origin);
        KeyValues = new EntityLump.Entity { ParentLump = lump };
        foreach (var (key, value) in source.Properties)
        {
            KeyValues[key] = value;
        }

        // Hammer keeps placement on the node, not in the keyvalues; helpers read it from both.
        var angles = ToAngles(Matrix4x4.CreateFromQuaternion(rotation));
        KeyValues["origin"] = Format(origin);
        KeyValues["angles"] = Format(angles);
        KeyValues["scales"] = Format(scale);
    }

    /// <summary>The root-map node the entity belongs to, for picking, selection and visibility.</summary>
    public Guid Owner { get; }

    public Scene Scene { get; }

    public EntityLump.Entity KeyValues { get; }

    public string Classname { get; }

    public EntityClass? EntityClass { get; }

    public Matrix4x4 Transform { get; }

    public Matrix4x4 RigidTransform { get; }

    public ImmutableArray<WorldLayer> Layers => EntityLayers;

    public AABB? ContentBounds => null;

    public AABB? LocalBounds => null;

    public IReadOnlyList<EntityHelper> Helpers { get; set; } = [];

    public IHelperOwner? Path => KeyValues.GetStringProperty("path_uniqueid") is { } path
        ? all.FirstOrDefault(other => other.KeyValues.ContainsKey("pathnodes") && other.KeyValues.GetStringProperty("hammeruniqueid") == path)
        : null;

    public void AddNode(SceneNode node, bool followsEntity = false)
    {
        // As VRF's own helper owner: shapes without a layer are editor markers.
        if (node is ToolSceneNode && node.Layers.Length == 0)
        {
            node.Layers = [HammerEntityVisuals.MarkerLayer];
        }

        if (node.Layers.Length == 0)
        {
            node.Layers = EntityLayers;
        }

        if (followsEntity)
        {
            node.Transform = node.KeepsWorldAxes ? Matrix4x4.CreateTranslation(Transform.Translation) : Transform;
        }

        add(Owner, node);
    }

    public IReadOnlyList<IHelperOwner> FindByName(string name) =>
        [.. all.Where(other => string.Equals(other.KeyValues.GetStringProperty("targetname"), name, StringComparison.OrdinalIgnoreCase))];

    public IHelperOwner? FindByKey(string key, string value) =>
        all.FirstOrDefault(other => string.Equals(other.KeyValues.GetStringProperty(key), value, StringComparison.OrdinalIgnoreCase));

    public IEnumerable<IHelperOwner> FindByClass(string classname) =>
        all.Where(other => other.Classname.Equals(classname, StringComparison.OrdinalIgnoreCase));

    public IHelperOwner? FindPathNode(int index)
    {
        if (!KeyValues.ContainsKey("pathnodes") || KeyValues.GetStringProperty("hammeruniqueid") is not { } path)
        {
            return null;
        }

        return all.FirstOrDefault(other => other.KeyValues.GetStringProperty("path_uniqueid") == path
            && other.KeyValues.ContainsKey("path_index") && other.KeyValues.GetInt32Property("path_index") == index);
    }

    /// <summary>
    /// Source's pitch, yaw and roll (degrees) of a rotation built as roll about X, then pitch about Y, then yaw
    /// about Z, in the row-vector convention of <see cref="ValveMapSceneReader"/>.
    /// </summary>
    internal static Vector3 ToAngles(Matrix4x4 rotation)
    {
        var pitch = MathF.Asin(Math.Clamp(-rotation.M13, -1f, 1f));
        float yaw;
        float roll;
        if (MathF.Abs(rotation.M13) < 0.99999f)
        {
            yaw = MathF.Atan2(rotation.M12, rotation.M11);
            roll = MathF.Atan2(rotation.M23, rotation.M33);
        }
        else
        {
            // Gimbal lock: fold roll into yaw.
            yaw = MathF.Atan2(-rotation.M21, rotation.M22);
            roll = 0;
        }

        return new Vector3(float.RadiansToDegrees(pitch), float.RadiansToDegrees(yaw), float.RadiansToDegrees(roll));
    }

    private static KVObject Format(Vector3 value) => string.Create(CultureInfo.InvariantCulture, $"{value.X} {value.Y} {value.Z}");
}
