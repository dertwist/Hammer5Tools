using System.Text.Json;
using System.Text.Json.Nodes;

using Hammer5Tools.Core.Format.SmartProps.Evaluation;
using ValveResourceFormat.Serialization.KeyValues;

namespace Hammer5Tools.Core.Format.SmartProps;

/// <summary>
/// Adapts uncompiled SmartProp document data to the VRF evaluator.
/// </summary>
public static class SmartPropEvaluator
{
    /// <summary>
    /// Evaluates a JSON representation of an uncompiled SmartProp document.
    /// </summary>
    public static SmartPropEvaluationResult EvaluateJson(string json)
        => EvaluateJson(json, SmartPropEvaluationOptions.Default);

    /// <summary>
    /// Evaluates a JSON representation of an uncompiled SmartProp document.
    /// </summary>
    public static SmartPropEvaluationResult EvaluateJson(string json, SmartPropEvaluationOptions options)
    {
        ArgumentNullException.ThrowIfNull(json);
        ArgumentNullException.ThrowIfNull(options);
        options.Validate();

        try
        {
            // Parsed once: the widget and correction passes all read this tree and never modify it.
            var tree = JsonNode.Parse(json);
            var result = Evaluate(SmartPropJsonConverter.Convert(tree), null, options);
            if (tree is not JsonObject root)
                return result with { Widgets = [] };
            var withWidgets = result with { Widgets = SmartPropWidgetEvaluator.EvaluateJson(root, null, options) };
            return withWidgets with { Models = ApplyCorrectionPasses(root, null, withWidgets.Models, options) };
        }
        catch (JsonException exception)
        {
            return new SmartPropEvaluationResult([], [], [new CoreDiagnostic(
                CoreDiagnosticSeverity.Error,
                "smartprop.invalid_json",
                exception.Message)]);
        }
    }

    /// <summary>
    /// Evaluates a JSON SmartProp document with nested documents keyed by resource path.
    /// </summary>
    public static SmartPropEvaluationResult EvaluateJson(string json, string nestedDocumentsJson)
        => EvaluateJson(json, nestedDocumentsJson, SmartPropEvaluationOptions.Default);

    /// <summary>
    /// Evaluates a JSON SmartProp document with nested documents keyed by resource path.
    /// </summary>
    public static SmartPropEvaluationResult EvaluateJson(
        string json,
        string nestedDocumentsJson,
        SmartPropEvaluationOptions options)
    {
        ArgumentNullException.ThrowIfNull(json);
        ArgumentNullException.ThrowIfNull(nestedDocumentsJson);
        ArgumentNullException.ThrowIfNull(options);
        options.Validate();

        try
        {
            var nestedDocuments = ReadNestedDocuments(nestedDocumentsJson);
            var tree = JsonNode.Parse(json);
            var result = Evaluate(
                SmartPropJsonConverter.Convert(tree),
                path => nestedDocuments.GetValueOrDefault(NormalizeResourcePath(path)),
                options);
            if (tree is not JsonObject root)
                return result with { Widgets = [] };
            var nestedTree = JsonNode.Parse(nestedDocumentsJson) as JsonObject;
            var withWidgets = result with { Widgets = SmartPropWidgetEvaluator.EvaluateJson(root, nestedTree, options) };
            return withWidgets with
            {
                Models = ApplyCorrectionPasses(root, nestedTree, withWidgets.Models, options),
            };
        }
        catch (JsonException exception)
        {
            return new SmartPropEvaluationResult([], [], [new CoreDiagnostic(
                CoreDiagnosticSeverity.Error,
                "smartprop.invalid_json",
                exception.Message)]);
        }
    }

    /// <summary>
    /// Evaluates an uncompiled SmartProp document encoded as KeyValues3 text.
    /// </summary>
    public static SmartPropEvaluationResult EvaluateText(string text)
        => EvaluateText(text, SmartPropEvaluationOptions.Default);

    /// <summary>
    /// Evaluates an uncompiled SmartProp document encoded as KeyValues3 text.
    /// </summary>
    public static SmartPropEvaluationResult EvaluateText(string text, SmartPropEvaluationOptions options)
    {
        ArgumentNullException.ThrowIfNull(text);
        ArgumentNullException.ThrowIfNull(options);
        options.Validate();

        try
        {
            using var stream = new MemoryStream(System.Text.Encoding.UTF8.GetBytes(text));
            var root = KVDocumentExtensions.ParseKV3(stream).Root;
            SmartPropJsonConverter.NormalizeExpressionStrings(root);
            return Evaluate(root, null, options);
        }
        catch (Exception exception) when (exception is InvalidDataException or InvalidOperationException)
        {
            return new SmartPropEvaluationResult([], [], [new CoreDiagnostic(
                CoreDiagnosticSeverity.Error,
                "smartprop.invalid_kv3",
                exception.Message)]);
        }
    }

    private static SmartPropEvaluationResult Evaluate(
        ValveKeyValue.KVObject root,
        Func<string, ValveKeyValue.KVObject?>? nestedPropResolver,
        SmartPropEvaluationOptions options)
    {
        try
        {
            options.CancellationToken.ThrowIfCancellationRequested();
            Func<string, ValveKeyValue.KVObject?>? cancellableResolver = nestedPropResolver is null
                ? null
                : path =>
                {
                    options.CancellationToken.ThrowIfCancellationRequested();
                    return nestedPropResolver(path);
                };
            SmartPropSizerVariableEvaluator.SeedSizerVariableDefaults(root);
            var result = SmartPropEvaluation.Evaluate(root, cancellableResolver, options.MaximumDepth);
            options.CancellationToken.ThrowIfCancellationRequested();
            var models = result.Models.Take(options.MaximumModels).Select(model => new EvaluatedSmartPropModel(
                model.ElementId,
                model.ModelName,
                model.Transform,
                model.MaterialGroup,
                model.TintColor)).ToArray();
            var diagnostics = result.Models.Count > options.MaximumModels
                ? new[] { new CoreDiagnostic(
                    CoreDiagnosticSeverity.Error,
                    "smartprop.model_limit_reached",
                    $"Evaluation produced more than {options.MaximumModels} model placements.") }
                : [];
            return new SmartPropEvaluationResult(models, [], diagnostics);
        }
        catch (OperationCanceledException)
        {
            return new SmartPropEvaluationResult([], [], [new CoreDiagnostic(
                CoreDiagnosticSeverity.Warning,
                "smartprop.cancelled",
                "SmartProp evaluation was cancelled.")]);
        }
        catch (Exception exception) when (exception is InvalidDataException or InvalidOperationException or ArgumentException)
        {
            return new SmartPropEvaluationResult([], [], [new CoreDiagnostic(
                CoreDiagnosticSeverity.Error,
                "smartprop.evaluation_failed",
                exception.Message)]);
        }
    }

    /// <summary>
    /// Runs the correction passes that patch elements VRF's evaluator treats as transparent
    /// pass-throughs — see each pass's own remarks for what it fixes and why.
    /// </summary>
    private static IReadOnlyList<EvaluatedSmartPropModel> ApplyCorrectionPasses(
        JsonObject root,
        JsonObject? nestedDocuments,
        IReadOnlyList<EvaluatedSmartPropModel> models,
        SmartPropEvaluationOptions options)
    {
        models = SmartPropBendDeformerEvaluator.ApplyBendDeformers(root, nestedDocuments, models, options);
        models = SmartPropMidpointDeformerEvaluator.ApplyMidpointDeformers(root, nestedDocuments, models, options);
        models = SmartPropLayout2DGridEvaluator.ApplyGrids(root, nestedDocuments, models, options);
        models = SmartPropFitOnLineEvaluator.ApplyFitOnLine(root, nestedDocuments, models, options);
        models = SmartPropPlaceInSphereEvaluator.ApplyPlaceInSphere(root, nestedDocuments, models, options);
        models = SmartPropPlaceMultipleEvaluator.ApplyPlaceMultiple(root, nestedDocuments, models, options);
        // Last: the material pass reads placements back by element id, and the multiplicity
        // passes above are what create the cloned ids it has to resolve.
        models = SmartPropMaterialEvaluator.ApplyMaterialOperations(root, models, options);
        return models;
    }

    private static Dictionary<string, ValveKeyValue.KVObject> ReadNestedDocuments(string json)
    {
        using var document = JsonDocument.Parse(json);
        var nestedDocuments = new Dictionary<string, ValveKeyValue.KVObject>(StringComparer.OrdinalIgnoreCase);
        foreach (var property in document.RootElement.EnumerateObject())
        {
            nestedDocuments[NormalizeResourcePath(property.Name)] =
                SmartPropJsonConverter.Convert(property.Value.GetRawText());
        }
        return nestedDocuments;
    }

    private static string NormalizeResourcePath(string path)
        => path.Replace('\\', '/').TrimStart('/');
}
