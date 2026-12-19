using System.Collections.Concurrent;

using Microsoft.Extensions.Logging;

namespace Hammer5Tools.Core.Rendering.MapViewer;

/// <summary>Collects VRF's warnings and errors so the host can show them; texture reads log from worker threads.</summary>
internal sealed class MapViewerLog : ILogger
{
    private const int Capacity = 500;
    private readonly ConcurrentQueue<string> messages = new();

    /// <summary>Takes the messages logged since the last call.</summary>
    public List<string> Drain()
    {
        var drained = new List<string>();
        while (messages.TryDequeue(out var message))
        {
            drained.Add(message);
        }

        return drained;
    }

    /// <summary>Queues a warning of the viewer's own.</summary>
    public void Warn(string text)
    {
        if (messages.Count < Capacity)
        {
            messages.Enqueue($"{LogLevel.Warning}: {text}");
        }
    }

    public IDisposable? BeginScope<TState>(TState state)
        where TState : notnull => null;

    public bool IsEnabled(LogLevel logLevel) => logLevel >= LogLevel.Warning;

    public void Log<TState>(LogLevel logLevel, EventId eventId, TState state, Exception? exception, Func<TState, Exception?, string> formatter)
    {
        ArgumentNullException.ThrowIfNull(formatter);
        if (!IsEnabled(logLevel) || messages.Count >= Capacity)
        {
            return;
        }

        var text = formatter(state, exception);
        messages.Enqueue(exception is null ? $"{logLevel}: {text}" : $"{logLevel}: {text} ({exception.Message})");
    }
}
