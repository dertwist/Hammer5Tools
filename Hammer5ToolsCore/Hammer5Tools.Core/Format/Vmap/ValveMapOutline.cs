using System.Numerics;

using Datamodel;

namespace Hammer5Tools.Core.Format.Vmap;

/// <summary>One row of a map's outliner: a node of the root map, keyed by its DMX id.</summary>
/// <param name="Id">The node's DMX element id; scene items carry it as their <c>Owner</c>.</param>
/// <param name="ClassName">The node's class, such as <c>CMapEntity</c> or <c>CMapMesh</c>.</param>
/// <param name="Label">The text Hammer's outliner shows for the node.</param>
/// <param name="EntityClass">The entity class name, for entities.</param>
/// <param name="TargetName">The entity target name, when set.</param>
/// <param name="Hidden">Whether the node is hidden in the editor.</param>
/// <param name="Origin">The node's map-space origin, for nodes that have one.</param>
/// <param name="Properties">The node's entity key values, for entities; otherwise empty.</param>
/// <param name="Children">The node's children, in file order.</param>
public sealed record ValveMapOutlineNode(
    Guid Id,
    string ClassName,
    string Label,
    string? EntityClass,
    string? TargetName,
    bool Hidden,
    Vector3? Origin,
    IReadOnlyDictionary<string, string> Properties,
    IReadOnlyList<ValveMapOutlineNode> Children);

/// <summary>Reads the node tree of an uncompiled VMAP for an outliner.</summary>
public static class ValveMapOutline
{
    /// <summary>Reads the outline of <paramref name="document"/>'s world node.</summary>
    public static ValveMapOutlineNode Read(VmapDocument document)
    {
        ArgumentNullException.ThrowIfNull(document);
        return ReadNode(document.World);
    }

    private static ValveMapOutlineNode ReadNode(Element node)
    {
        var children = new List<ValveMapOutlineNode>();
        if (Value(node, "children") is ElementArray elements)
        {
            foreach (var child in elements)
            {
                if (child is not null)
                {
                    children.Add(ReadNode(child));
                }
            }
        }

        var properties = new Dictionary<string, string>(StringComparer.Ordinal);
        string? entityClass = null;
        string? targetName = null;
        if (Value(node, "entity_properties") is Element entity)
        {
            foreach (var (name, value) in entity)
            {
                if (value is string text)
                {
                    properties[name] = text;
                }
            }

            entityClass = properties.GetValueOrDefault("classname");
            targetName = properties.GetValueOrDefault("targetname");
        }

        return new ValveMapOutlineNode(
            node.ID,
            node.ClassName,
            Label(node, entityClass, targetName),
            entityClass,
            string.IsNullOrEmpty(targetName) ? null : targetName,
            Value(node, "force_hidden") is true,
            Value(node, "origin") is Vector3 origin ? origin : null,
            properties,
            children);
    }

    private static string Label(Element node, string? entityClass, string? targetName)
    {
        if (!string.IsNullOrEmpty(entityClass))
        {
            return string.IsNullOrEmpty(targetName) ? entityClass : $"{targetName} ({entityClass})";
        }

        if (node.ClassName == "CMapSmartProp" && Value(node, "smartPropFilename") is string file && file.Length > 0)
        {
            return Path.GetFileNameWithoutExtension(file);
        }

        if (node.ClassName is "CMapPrefab" && Value(node, "targetMapPath") is string map && map.Length > 0)
        {
            return Path.GetFileNameWithoutExtension(map);
        }

        if (!string.IsNullOrEmpty(node.Name))
        {
            return node.Name;
        }

        return node.ClassName.StartsWith("CMap", StringComparison.Ordinal) ? node.ClassName[4..] : node.ClassName;
    }

    private static object? Value(Element node, string name) => node.ContainsKey(name) ? node[name] : null;
}
