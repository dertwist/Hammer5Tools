using System.Diagnostics;
using System.Diagnostics.CodeAnalysis;
using System.Numerics;
using System.Runtime.InteropServices;

using OpenTK;
using OpenTK.Graphics.OpenGL;

using ValveResourceFormat;
using ValveResourceFormat.Blocks;
using ValveResourceFormat.CompiledShader;
using ValveResourceFormat.IO;
using ValveResourceFormat.Renderer;
using ValveResourceFormat.Renderer.Editor;
using ValveResourceFormat.Renderer.Editor.Entities;
using ValveResourceFormat.Renderer.Editor.Helpers;
using ValveResourceFormat.Renderer.Editor.Picking;
using ValveResourceFormat.Renderer.Editor.Selection;
using ValveResourceFormat.Renderer.Editor.ToolRender;
using ValveResourceFormat.Renderer.Materials;
using ValveResourceFormat.Renderer.SceneEnvironment;
using ValveResourceFormat.Renderer.SceneNodes;
using ValveResourceFormat.ResourceTypes;
using ValveResourceFormat.Utils;

using VrfRenderer = ValveResourceFormat.Renderer.Renderer;

namespace Hammer5Tools.Core.Rendering.MapViewer;

/// <summary>How the viewer shades the scene.</summary>
internal enum MapViewerShading
{
    /// <summary>Materials with default lighting.</summary>
    Lit,

    /// <summary>Material colour without lighting.</summary>
    Unlit,

    /// <summary>Triangle edges.</summary>
    Wireframe,
}

/// <summary>The camera and options for one frame. Positions are in map (Source) space.</summary>
internal sealed record MapViewerFrame(
    int Framebuffer,
    int Width,
    int Height,
    Vector3 Eye,
    Vector3 Target,
    MapViewerShading Shading = MapViewerShading.Lit,
    bool ShowGrid = true,
    float GridStep = 16,
    int LoadBudgetMilliseconds = 12,
    (int X, int Y)? Pick = null,
    bool CompleteTextures = false,
    bool ShowToolMaterials = false);

/// <summary>What a frame did: load progress, the owners under any pick that completed, and VRF warnings logged since the last frame.</summary>
internal sealed record MapViewerFrameResult(int Loaded, int Total, IReadOnlyList<Guid?> Picks, IReadOnlyList<string> Messages);

/// <summary>
/// Draws a <see cref="MapViewerScene"/> with VRF's renderer into a framebuffer of an OpenGL 4.6 context owned
/// by the caller, such as a Qt <c>QOpenGLWidget</c>. Every member must run on the thread where that context is
/// current. Uploading a scene is spread over frames, so the host stays responsive while a map loads.
/// </summary>
[SuppressMessage("Design", "CA1001", Justification = "GPU objects are released by Dispose with the owning context current.")]
internal sealed partial class MapViewerRenderer : IDisposable
{
    private sealed class Bindings : IBindingsContext
    {
        private readonly IntPtr openGl = LoadLibrary("opengl32.dll");

        public IntPtr GetProcAddress(string procName)
        {
            // wglGetProcAddress returns small sentinels for OpenGL 1.1 entry points, which opengl32 exports itself.
            var address = WglGetProcAddress(procName);
            return address is 0 or 1 or 2 or 3 or -1 ? GetExport(openGl, procName) : address;
        }
    }

    private readonly MapViewerLog log = new();
    private readonly GameFileLoader files;
    private readonly RendererContext context;
    private readonly GraphicsContext graphics;
    private readonly VrfRenderer renderer;
    private readonly HammerEntityVisuals toolVisuals;
    private readonly InfiniteGrid grid;
    private readonly ScenePicker picker;
    private readonly TextRenderer text;
    private readonly SelectionSet selection = new();
    private readonly SelectionVisuals selectionVisuals;
    private readonly ToolsPass tools;
    private readonly ToolGeometry overlay = new();
    private readonly Framebuffer hdr;
    private readonly Framebuffer output;
    private readonly RenderTexture environment;
    private readonly List<Resource> resources = [];
    private readonly Dictionary<uint, Guid> owners = [];
    private readonly Dictionary<Guid, List<SceneNode>> nodesByOwner = [];
    private readonly List<Guid?> picks = [];
    private readonly List<SceneNode> toolNodes = [];
    private bool toolsShown;
    private IEnumerator<int>? loading;
    private int loaded;
    private long uploads;
    private readonly List<string> uploadedMeshes = [];
    private int total;
    private MapViewerShading? shading;
    private HashSet<Guid> selected = [];
    private HashSet<Guid> hidden = [];

    /// <summary>Creates the renderer; an OpenGL 4.6 core context must be current on the calling thread.</summary>
    /// <param name="gameDirectory">The CS2 <c>game</c> directory to mount.</param>
    /// <param name="addon">The addon whose compiled files take priority, or empty for none.</param>
    public MapViewerRenderer(string gameDirectory, string addon)
    {
        ArgumentException.ThrowIfNullOrWhiteSpace(gameDirectory);
        GL.LoadBindings(new Bindings());
        files = OpenFiles(gameDirectory, addon ?? "");
        try
        {
            context = new RendererContext(files, log);
            graphics = context.Device.CreateContext();
            graphics.Begin();
            // As VRF's own viewer does: without it the driver compiles each new shader variant on the GL thread.
            GLEnvironment.Initialize(log);
            GLEnvironment.EnableParallelShaderCompile();
            renderer = new VrfRenderer(context);
            text = new TextRenderer(context, renderer.Camera);
            hdr = Framebuffer.Prepare("Map viewer HDR", 4, 4, 4, ImageFormat.RGBA16161616F, ImageFormat.D32);
            output = Framebuffer.Prepare("Map viewer output", 4, 4, 0, ImageFormat.RGBA8888, null);
            hdr.Initialize();
            output.Initialize();
            toolVisuals = new HammerEntityVisuals(files, log);
            selectionVisuals = new SelectionVisuals(selection, toolVisuals, new ToolsVisibility(), context);
            tools = new ToolsPass(context, hdr);
            renderer.MainFramebuffer = hdr;
            renderer.Scene.Initialize();
            renderer.Settings.EnableOcclusionCulling = false;
            renderer.Postprocess.Load(0);
            renderer.Initialize();
            renderer.LoadRendererResources();
            using var environmentStream = typeof(VrfRenderer).Assembly.GetManifestResourceStream("Renderer.Resources.sky_furnace.vtex_c")
                ?? throw new InvalidDataException("VRF's default environment texture is missing.");
            using var environmentResource = new Resource { FileName = "h5t-default-environment.vtex_c" };
            environmentResource.Read(environmentStream);
            VrfRenderer.LoadDefaultLighting(renderer.Scene, environmentResource);
            environment = renderer.Scene.LightingInfo.EnvMaps.Single().EnvMapTexture;
            grid = new InfiniteGrid(context);
            picker = new ScenePicker(context, result =>
                picks.Add(owners.TryGetValue(result.Pixel.ObjectId, out var owner) ? owner : null));
        }
        catch
        {
            selectionVisuals?.Delete();
            tools?.Dispose();
            hdr?.Delete();
            output?.Delete();
            renderer?.Dispose();
            environment?.Delete();
            context?.Dispose();
            files.Dispose();
            throw;
        }
    }

    /// <summary>Whether the last shown scene has finished uploading.</summary>
    public bool IsLoaded => loading is null;

    /// <summary>Replaces the drawn scene; uploading happens over the following <see cref="Render"/> calls.</summary>
    public void Show(MapViewerScene scene)
    {
        ArgumentNullException.ThrowIfNull(scene);
        graphics.Begin();
        selection.Clear();
        selected = [];
        renderer.Scene.Clear();
        foreach (var resource in resources)
        {
            resource.Dispose();
        }

        resources.Clear();
        owners.Clear();
        nodesByOwner.Clear();
        picks.Clear();
        toolNodes.Clear();
        foreach (var name in uploadedMeshes)
        {
            context.MeshBufferCache.DeleteVertexIndexBuffers(name);
        }

        uploadedMeshes.Clear();
        loaded = 0;
        total = scene.ItemCount;
        loading?.Dispose();
        loading = Load(scene).GetEnumerator();
    }

    /// <summary>Outlines the nodes owned by <paramref name="ids"/>, replacing the previous selection.</summary>
    public void Select(IEnumerable<Guid> ids)
    {
        ArgumentNullException.ThrowIfNull(ids);
        selected = [.. ids];
        ApplySelection();
    }

    /// <summary>Hides the nodes owned by <paramref name="ids"/>, replacing the previous hidden set.</summary>
    public void Hide(IEnumerable<Guid> ids)
    {
        ArgumentNullException.ThrowIfNull(ids);
        hidden = [.. ids];
        ApplyVisibility();
    }

    private void ApplyVisibility()
    {
        var tools = toolNodes.ToHashSet();
        foreach (var (owner, nodes) in nodesByOwner)
        {
            var shown = !hidden.Contains(owner);
            foreach (var node in nodes)
            {
                node.Visible = shown && (toolsShown || !tools.Contains(node));
            }
        }
    }

    private void ApplySelection()
    {
        selection.Clear();
        foreach (var id in selected)
        {
            foreach (var node in nodesByOwner.GetValueOrDefault(id) ?? [])
            {
                selection.Select(node);
            }
        }
    }

    private IEnumerable<int> Load(MapViewerScene scene)
    {
        foreach (var mesh in scene.Meshes)
        {
            var material = context.MaterialLoader.GetMaterial(mesh.Material, []);
            var buffers = new VBIB { Resource = null! };
            buffers.VertexBuffers.Add(new VBIB.OnDiskBufferData
            {
                ElementCount = (uint)mesh.Vertices.Length,
                ElementSizeInBytes = (uint)MapViewerVertex.InputLayout.Stride,
                Data = MemoryMarshal.AsBytes(mesh.Vertices.AsSpan()).ToArray(),
                InputLayoutFields = MapViewerVertex.InputLayout.Fields(),
            });
            buffers.IndexBuffers.Add(new VBIB.OnDiskBufferData
            {
                ElementCount = (uint)mesh.Indices.Length,
                ElementSizeInBytes = 4,
                Data = MemoryMarshal.AsBytes(mesh.Indices.AsSpan()).ToArray(),
                InputLayoutFields = [],
            });
            // VRF's mesh buffer cache is keyed by name, so every upload needs its own, across scenes too.
            var name = $"h5t-map-viewer/{++uploads}/{mesh.Name}";
            uploadedMeshes.Add(name);
            var renderable = RenderableMesh.CreateMesh(name, material, buffers, new AABB(mesh.Minimum, mesh.Maximum), context);
            var node = new MeshSceneNode(renderer.Scene, renderable);
            // VRF draws tool materials (clip, trigger, nodraw) opaque, where Hammer shows them see-through.
            if (mesh.Material.StartsWith("materials/tools/", StringComparison.OrdinalIgnoreCase))
            {
                node.Visible = toolsShown;
                toolNodes.Add(node);
            }

            Add(mesh.Owner, node);
            yield return ++loaded;
        }

        var models = new Dictionary<string, Model?>(StringComparer.OrdinalIgnoreCase);
        Model? LoadModel(string name)
        {
            if (!models.TryGetValue(name, out var model))
            {
                var resource = name.EndsWith("_c", StringComparison.OrdinalIgnoreCase) ? files.LoadFile(name) : files.LoadFileCompiled(name);
                if (resource is not null)
                {
                    resources.Add(resource);
                }

                models[name] = model = resource?.DataBlock as Model;
            }

            return model;
        }

        foreach (var placement in scene.Models)
        {
            if (LoadModel(placement.Model) is { } model)
            {
                Add(placement.Owner, new ModelSceneNode(renderer.Scene, model, placement.MaterialGroup, isWorldPreview: true)
                {
                    Transform = placement.Transform,
                    TintAlpha = placement.Tint,
                });
            }
            else
            {
                AddMarker(placement.Owner, placement.Transform.Translation);
            }

            yield return ++loaded;
        }

        // Entities go through VRF's Hammer helpers, which place editor models, realtime light previews, the sky,
        // fog, tonemapping and icons from the entity's keyvalues and its FGD class.
        var lump = new EntityLump { Resource = null! };
        var entities = new List<MapViewerEntity>(scene.Entities.Count);
        foreach (var source in scene.Entities)
        {
            entities.Add(new MapViewerEntity(renderer.Scene, source, lump, toolVisuals.Classes.FindClass(source.ClassName), entities,
                (owner, node) => Add(owner, node, dynamic: true)));
        }

        foreach (var entity in entities)
        {
            try
            {
                entity.Helpers = EntityHelperFactory.CreateHelpers(entity);
                foreach (var helper in entity.Helpers)
                {
                    helper.AddToScene();
                }

                // A class whose FGD declares no model helper still draws the model it names, as the game would.
                if (!entity.Helpers.Any(helper => helper is ModelHelper)
                    && entity.KeyValues.GetStringProperty("model") is { Length: > 0 } name && LoadModel(name) is { } model)
                {
                    entity.AddNode(new ModelSceneNode(renderer.Scene, model, null, isWorldPreview: true), followsEntity: true);
                }
            }
            catch (Exception error) when (error is not OutOfMemoryException)
            {
                log.Warn($"{entity.Classname}: {error.Message}");
                AddMarker(entity.Owner, entity.Transform.Translation);
            }

            yield return ++loaded;
        }

        foreach (var helper in entities.SelectMany(entity => entity.Helpers))
        {
            helper.Link();
        }

        renderer.Scene.LightingInfo.StoreLights([.. renderer.Scene.AllNodes.OfType<SceneLight>()]);
        // A map's baked cubemaps (env_cubemap_box through its bake cache) come as one cubemap array, and VRF then
        // drops every environment map outside it, the default one too, leaving everything outside the baked boxes
        // without ambient light; the bake may also be stale. Hammer's preview lights with neither, so keep the default.
        renderer.Scene.LightingInfo.EnvMaps.RemoveAll(map => map.EnvMapTexture != environment);

        // VRF's helpers leave choosing the map's one gradient fog to the host, as its own viewer does.
        renderer.Scene.FogInfo.GradientFogActive = false;
        renderer.Scene.FogInfo.GradientFog = null;
        if (entities.FirstOrDefault(entity => entity.Classname == "env_gradient_fog" && !entity.KeyValues.GetBooleanProperty("startdisabled")) is { } fog)
        {
            renderer.Scene.FogInfo.GradientFog = SceneGradientFog.FromEntityProperties(renderer.Scene, fog.KeyValues);
            renderer.Scene.FogInfo.GradientFogActive = true;
        }

        foreach (var marker in scene.Markers)
        {
            AddMarker(marker.Owner, marker.Origin);
            yield return ++loaded;
        }

        renderer.Scene.UpdateNodeIndices();
        foreach (var (owner, nodes) in nodesByOwner)
        {
            foreach (var node in nodes)
            {
                owners[node.Id] = owner;
            }
        }

        renderer.Scene.Initialize();
        ApplyVisibility();
        ApplySelection();
    }

    private void AddMarker(Guid owner, Vector3 origin)
    {
        var node = new ToolSceneNode(renderer.Scene) { Transform = Matrix4x4.CreateTranslation(origin) };
        node.Draw(draw =>
        {
            draw.PushRenderMode(ToolRenderMode.Shaded);
            draw.DrawBoxFaces(new Vector3(-MapViewerScene.MarkerExtent), new Vector3(MapViewerScene.MarkerExtent), new Color32(220, 120, 255, 255));
            draw.PopRenderMode();
        });
        Add(owner, node);
    }

    private void Add(Guid owner, SceneNode node, bool dynamic = false)
    {
        renderer.Scene.Add(node, dynamic);
        if (!nodesByOwner.TryGetValue(owner, out var list))
        {
            nodesByOwner[owner] = list = [];
        }

        list.Add(node);
    }

    private static float SrgbToLinear(float value) => value <= 0.04045f ? value / 12.92f : MathF.Pow((value + 0.055f) / 1.055f, 2.4f);

    /// <summary>Uploads more of the scene within the frame's budget, then renders it into the frame's framebuffer.</summary>
    public MapViewerFrameResult Render(MapViewerFrame frame)
    {
        ArgumentNullException.ThrowIfNull(frame);
        var width = Math.Max(1, frame.Width);
        var height = Math.Max(1, frame.Height);
        graphics.Begin();
        if (loading is not null)
        {
            var clock = Stopwatch.StartNew();
            while (clock.ElapsedMilliseconds < frame.LoadBudgetMilliseconds)
            {
                if (!loading.MoveNext())
                {
                    loading.Dispose();
                    loading = null;
                    break;
                }
            }
        }

        // VRF tracks GL state behind its own cache; the host (Qt) shares this context, so restore a known baseline.
        GL.ClipControl(ClipOrigin.LowerLeft, ClipDepthMode.ZeroToOne);
        GL.ClearDepth(0);
        GL.DepthFunc(DepthFunction.Greater);
        GL.Enable(EnableCap.DepthTest);
        GL.DepthMask(true);
        GL.ColorMask(true, true, true, true);
        GL.Enable(EnableCap.CullFace);
        GL.CullFace(TriangleFace.Back);
        GL.FrontFace(FrontFaceDirection.Ccw);
        GL.Disable(EnableCap.Blend);
        GL.BlendFunc(BlendingFactor.SrcAlpha, BlendingFactor.OneMinusSrcAlpha);
        GL.Disable(EnableCap.StencilTest);
        GL.Disable(EnableCap.ScissorTest);
        GL.Disable(EnableCap.PolygonOffsetFill);
        GL.Disable(EnableCap.DepthClamp);
        GL.Enable(EnableCap.Multisample);
        GL.PolygonMode(TriangleFace.FrontAndBack, PolygonMode.Fill);
        GraphicsContext.RenderState.Apply(RenderState.Default);
        hdr.Resize(width, height);
        output.Resize(width, height);
        picker.Resize(width, height);
        if (frame.Pick is { } pick && loading is null)
        {
            picker.Request(new PickRequest(Math.Clamp(pick.X, 0, width - 1), Math.Clamp(pick.Y, 0, height - 1), PickIntent.Select));
        }

        // Without an env_sky the background stays Hammer's viewport grey; the HDR target holds linear colour, so
        // decode the sRGB value first. A map's sky is the scene's own and takes precedence over this.
        var background = SrgbToLinear(0.24f);
        hdr.ClearColor = new OpenTK.Mathematics.Color4(background, background, background, 1);
        renderer.Camera.SetViewportSize(width, height);
        renderer.Camera.SetLocation(frame.Eye);
        renderer.Camera.LookAt(frame.Target);
        renderer.Camera.RecalculateMatrices();
        renderer.Skybox2D = null;
        renderer.IsWireframe = frame.Shading == MapViewerShading.Wireframe;
        if (toolsShown != frame.ShowToolMaterials)
        {
            toolsShown = frame.ShowToolMaterials;
            ApplyVisibility();
        }

        if (shading != frame.Shading)
        {
            shading = frame.Shading;
            renderer.ViewBuffer!.Data.RenderMode = RenderModes.GetShaderId(frame.Shading == MapViewerShading.Unlit ? "FullBright" : "Default");
            renderer.Postprocess.Enabled = renderer.ViewBuffer.Data.RenderMode == 0;
        }

        // Interactive views let VRF stream texture mips in over the following frames; a one-off render waits for them.
        context.TextureStreaming.Mode = frame.CompleteTextures ? TextureStreamingMode.Immediate : TextureStreamingMode.Timesliced;
        renderer.DeltaTime = 1f / 60f;
        renderer.Uptime += renderer.DeltaTime;
        renderer.PerfStats.MarkFrameBegin();
        try
        {
            renderer.Update(new Scene.UpdateContext { Camera = renderer.Camera, TextRenderer = text, Timestep = renderer.DeltaTime });
            var draw = new Scene.RenderContext
            {
                Scene = renderer.Scene,
                Camera = renderer.Camera,
                Framebuffer = hdr,
                Textures = renderer.Textures,
            };
            // The selection outline reads the resolved scene depth.
            renderer.ForceResolveSceneDepth = !selection.IsEmpty;
            if (loading is null)
            {
                picker.Render(renderer, draw);
            }

            if (loading is null)
            {
                renderer.Render(draw);
            }
            else
            {
                // A draw waits for its shader to link, about a second per new variant even on the driver's
                // threads; drawing only once everything is loaded lets them all compile at the same time.
                hdr.Bind(FramebufferTarget.Framebuffer);
                GL.Viewport(0, 0, width, height);
                GL.ClearColor(background, background, background, 1);
                GL.Clear(ClearBufferMask.ColorBufferBit | ClearBufferMask.DepthBufferBit);
            }

            if (frame.ShowGrid)
            {
                // VRF's fine grid spacing is 15 units; rescale its coordinate frame to the requested step.
                var scale = MathF.Max(1f, frame.GridStep) / 15f;
                var view = renderer.ViewBuffer!.Data;
                view.WorldToView = Matrix4x4.CreateScale(scale) * renderer.Camera.CameraViewMatrix;
                view.CameraPosition = renderer.Camera.Location / scale;
                renderer.ViewBuffer.Update();
                hdr.Bind(FramebufferTarget.Framebuffer);
                GL.Viewport(0, 0, width, height);
                grid.Render();
                renderer.Camera.SetViewConstants(view);
                renderer.ViewBuffer.Update();
            }

            // Post-processes the scene into output and draws the selection outline over it.
            overlay.Clear();
            tools.Render(renderer, output, selectionVisuals, overlay, text);
            GL.BindFramebuffer(FramebufferTarget.ReadFramebuffer, output.FboHandle);
            GL.BindFramebuffer(FramebufferTarget.DrawFramebuffer, frame.Framebuffer);
            GL.BlitFramebuffer(0, 0, width, height, 0, 0, width, height, ClearBufferMask.ColorBufferBit, BlitFramebufferFilter.Nearest);
            picker.DispatchResults();
        }
        finally
        {
            renderer.PerfStats.MarkFrameEnd();
            GL.ClipControl(ClipOrigin.LowerLeft, ClipDepthMode.NegativeOneToOne);
            GL.ClearDepth(1);
            GL.DepthRange(0.0, 1.0);
            GL.DepthFunc(DepthFunction.Less);
            GL.DepthMask(true);
            GL.PolygonMode(TriangleFace.FrontAndBack, PolygonMode.Fill);
            GL.BindFramebuffer(FramebufferTarget.Framebuffer, frame.Framebuffer);
            GL.BindVertexArray(0);
            GL.UseProgram(0);
            GL.Disable(EnableCap.DepthTest);
            GL.Disable(EnableCap.Blend);
            GL.Disable(EnableCap.CullFace);
        }

        var result = new MapViewerFrameResult(loaded, total, [.. picks], log.Drain());
        picks.Clear();
        return result;
    }

    /// <inheritdoc />
    public void Dispose()
    {
        graphics.Begin();
        loading?.Dispose();
        selectionVisuals.Delete();
        tools.Dispose();
        overlay.Delete();
        picker.Delete();
        renderer.Scene.Clear();
        foreach (var resource in resources)
        {
            resource.Dispose();
        }

        hdr.Delete();
        output.Delete();
        renderer.Dispose();
        environment.Delete();
        context.Dispose();
        files.Dispose();
    }

    private static GameFileLoader OpenFiles(string gameDirectory, string addon)
    {
        var game = Path.GetFullPath(gameDirectory);
        var addonFolder = Path.Combine(game, "csgo_addons", addon);
        var hasAddon = addon.Length > 0 && Directory.Exists(addonFolder);
        // VRF mounts the game from the gameinfo above the "current file"; the file itself need not exist.
        var loader = new GameFileLoader(null, Path.Combine(hasAddon ? addonFolder : Path.Combine(game, "csgo"), "h5t-map-viewer.vmdl_c"));
        if (hasAddon)
        {
            loader.AddDiskPathToSearch(addonFolder);
        }

        return loader;
    }

    [LibraryImport("opengl32.dll", EntryPoint = "wglGetProcAddress", StringMarshalling = StringMarshalling.Utf8)]
    private static partial IntPtr WglGetProcAddress(string name);

    [LibraryImport("kernel32.dll", EntryPoint = "GetProcAddress", StringMarshalling = StringMarshalling.Utf8)]
    private static partial IntPtr GetExport(IntPtr module, string name);

    [LibraryImport("kernel32.dll", EntryPoint = "LoadLibraryW", StringMarshalling = StringMarshalling.Utf16)]
    private static partial IntPtr LoadLibrary(string name);
}
