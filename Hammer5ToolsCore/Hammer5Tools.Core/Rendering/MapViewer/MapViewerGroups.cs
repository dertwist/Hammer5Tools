using System.Collections;

using Datamodel;

using Hammer5Tools.Core.Format.Vmap;

namespace Hammer5Tools.Core.Rendering.MapViewer;

/// <summary>
/// A named set of map nodes: an auto visibility group or a selection set. <see cref="Count"/> is the number of
/// objects the group names, as Hammer's Num column shows it; <see cref="Ids"/> also holds everything inside
/// them, so hiding or selecting a group reaches every node that draws.
/// </summary>
internal sealed record MapViewerGroup(string Name, int Count, IReadOnlyList<Guid> Ids, IReadOnlyList<MapViewerGroup> Children);

/// <summary>Reads Hammer's visibility state and selection sets from a VMAP, and builds its auto visibility groups.</summary>
internal static class MapViewerGroups
{
    private static readonly HashSet<string> ObjectClasses =
        ["CMapWorld", "CMapGroup", "CMapPrefab", "CMapMesh", "CMapEntity", "CMapSmartProp", "CMapStaticOverlay", "CMapInstance"];

    /// <summary>
    /// Hammer's Auto Vis Groups: Entities (Lighting, Physics, Physics Props, Dynamic Props, Player Positions),
    /// Tool Brushes (Clip, Trigger) and World.
    /// </summary>
    /// <remarks>
    /// shortcut: classified by entity class name and mesh material path, which matches Hammer's groups for
    /// stock classes; Hammer's own rules live in its FGD-driven tool code. Revisit if a group's Num differs.
    /// </remarks>
    public static List<MapViewerGroup> AutoVisibility(ValveMapOutlineNode outline, IEnumerable<MapViewerMesh> meshes)
    {
        var materials = meshes.GroupBy(mesh => mesh.Owner).ToDictionary(group => group.Key, group => group.Select(mesh => mesh.Material).ToList());
        var buckets = new Dictionary<string, List<ValveMapOutlineNode>>();
        void Put(string name, ValveMapOutlineNode node)
        {
            if (!buckets.TryGetValue(name, out var list))
            {
                buckets[name] = list = [];
            }

            list.Add(node);
        }

        void Visit(ValveMapOutlineNode node)
        {
            switch (node.ClassName)
            {
                case "CMapEntity" when node.EntityClass is { } entityClass && !entityClass.Equals("prop_static", StringComparison.OrdinalIgnoreCase):
                    Put("Entities", node);
                    if (EntityGroup(entityClass) is { } group)
                    {
                        Put(group, node);
                    }

                    break;
                case "CMapMesh" or "CMapStaticOverlay"
                    when materials.TryGetValue(node.Id, out var used) && used.Count > 0
                        && used.All(material => material.StartsWith("materials/tools/", StringComparison.OrdinalIgnoreCase)):
                    Put("Tool Brushes", node);
                    if (used.Any(material => material.Contains("clip", StringComparison.OrdinalIgnoreCase)))
                    {
                        Put("Clip", node);
                    }

                    if (used.Any(material => material.Contains("trigger", StringComparison.OrdinalIgnoreCase)))
                    {
                        Put("Trigger", node);
                    }

                    break;
                case "CMapEntity" or "CMapMesh" or "CMapStaticOverlay" or "CMapSmartProp" or "CMapPrefab" or "CMapInstance":
                    Put("World", node);
                    break;
            }

            // A prefab or instance draws its contents under its own id, so its children are not separate objects.
            if (node.ClassName is not ("CMapPrefab" or "CMapInstance"))
            {
                foreach (var child in node.Children)
                {
                    Visit(child);
                }
            }
        }

        foreach (var child in outline.Children)
        {
            Visit(child);
        }

        MapViewerGroup? Group(string name, params MapViewerGroup?[] children)
        {
            var nodes = buckets.GetValueOrDefault(name) ?? [];
            return nodes.Count == 0 ? null : new MapViewerGroup(name, nodes.Count, Expand(nodes), [.. children.OfType<MapViewerGroup>()]);
        }

        return [.. new[]
        {
            Group("Entities", Group("Lighting"), Group("Physics"), Group("Physics Props"), Group("Dynamic Props"), Group("Player Positions")),
            Group("Tool Brushes", Group("Clip"), Group("Trigger")),
            Group("World"),
        }.OfType<MapViewerGroup>()];
    }

    /// <summary>The selection sets under the map's <c>rootSelectionSet</c>, nested as Hammer nests them.</summary>
    public static List<MapViewerGroup> SelectionSets(VmapDocument document, ValveMapOutlineNode outline)
    {
        var index = Index(outline);
        var sets = new List<MapViewerGroup>();
        if (Value(document.Root, "rootSelectionSet") is Element root && Value(root, "children") is ElementArray children)
        {
            foreach (var child in children)
            {
                if (child is not null && SelectionSet(child, index) is { } set)
                {
                    sets.Add(set);
                }
            }
        }

        return sets;
    }

    /// <summary>The nodes Hammer's visibility manager has hidden (quick hide and hidden groups), with their contents.</summary>
    public static List<Guid> Hidden(VmapDocument document, ValveMapOutlineNode outline)
    {
        var index = Index(outline);
        var hidden = new List<ValveMapOutlineNode>();
        var visibility = Value(document.Root, "visbility") as Element ?? Value(document.Root, "visibility") as Element;
        if (visibility is not null && Value(visibility, "nodes") is ElementArray nodes && Value(visibility, "hiddenFlags") is IntArray flags)
        {
            for (var position = 0; position < Math.Min(nodes.Count, flags.Count); position++)
            {
                if (flags[position] != 0 && nodes[position] is { } node && index.TryGetValue(node.ID, out var found))
                {
                    hidden.Add(found);
                }
            }
        }

        return Expand(hidden);
    }

    private static MapViewerGroup? SelectionSet(Element set, Dictionary<Guid, ValveMapOutlineNode> index)
    {
        var objects = new List<ValveMapOutlineNode>();
        var visited = new HashSet<Guid>();
        void References(object? value)
        {
            if (value is Element element)
            {
                if (!visited.Add(element.ID))
                {
                    return;
                }

                if (ObjectClasses.Contains(element.ClassName))
                {
                    if (index.TryGetValue(element.ID, out var node))
                    {
                        objects.Add(node);
                    }

                    return;
                }

                foreach (var (_, child) in element)
                {
                    References(child);
                }
            }
            else if (value is IEnumerable array and not string)
            {
                foreach (var child in array)
                {
                    References(child);
                }
            }
        }

        References(Value(set, "selectionSetData"));
        var children = new List<MapViewerGroup>();
        if (Value(set, "children") is ElementArray nested)
        {
            foreach (var child in nested)
            {
                if (child is not null && SelectionSet(child, index) is { } childSet)
                {
                    children.Add(childSet);
                }
            }
        }

        var name = Value(set, "selectionSetName") as string;
        return string.IsNullOrEmpty(name) && children.Count == 0 ? null : new MapViewerGroup(name ?? "", objects.Count, Expand(objects), children);
    }

    private static string? EntityGroup(string entityClass) => entityClass.ToLowerInvariant() switch
    {
        var name when name.StartsWith("light_", StringComparison.Ordinal) || name.StartsWith("env_cubemap", StringComparison.Ordinal)
            || name.Contains("light_probe", StringComparison.Ordinal) || name is "env_sky" or "env_light_probe_volume" => "Lighting",
        var name when name.StartsWith("prop_physics", StringComparison.Ordinal) => "Physics Props",
        var name when name.StartsWith("phys_", StringComparison.Ordinal) || name.StartsWith("func_physbox", StringComparison.Ordinal) => "Physics",
        var name when name.StartsWith("prop_dynamic", StringComparison.Ordinal) => "Dynamic Props",
        var name when name.StartsWith("info_player_", StringComparison.Ordinal) => "Player Positions",
        _ => null,
    };

    private static Dictionary<Guid, ValveMapOutlineNode> Index(ValveMapOutlineNode outline)
    {
        var index = new Dictionary<Guid, ValveMapOutlineNode>();
        void Add(ValveMapOutlineNode node)
        {
            index[node.Id] = node;
            foreach (var child in node.Children)
            {
                Add(child);
            }
        }

        Add(outline);
        return index;
    }

    /// <summary>The nodes with everything inside them, each once.</summary>
    private static List<Guid> Expand(IEnumerable<ValveMapOutlineNode> nodes)
    {
        var ids = new HashSet<Guid>();
        var ordered = new List<Guid>();
        void Add(ValveMapOutlineNode node)
        {
            if (ids.Add(node.Id))
            {
                ordered.Add(node.Id);
            }

            foreach (var child in node.Children)
            {
                Add(child);
            }
        }

        foreach (var node in nodes)
        {
            Add(node);
        }

        return ordered;
    }

    private static object? Value(Element node, string name) => node.ContainsKey(name) ? node[name] : null;
}
