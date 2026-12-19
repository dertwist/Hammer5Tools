using System.Collections.Concurrent;
using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;
using Hammer5Tools.Core.IO.SoundEvents;

namespace Hammer5Tools.Core;

/// <summary>NativeAOT ABI for the sound event preview: sessions, deterministic scheduling and decoding.</summary>
internal static unsafe class SoundPreviewApi
{
    private static readonly ConcurrentDictionary<long, SoundPreviewSession> Sessions = new();
    private static long NextSession;

    /// <summary>Opens a session from a JSON request; returns its handle (&gt;0) or 0 on failure (JSON error in output).</summary>
    [UnmanagedCallersOnly(EntryPoint = "h5t_sound_session_open", CallConvs = [typeof(CallConvCdecl)])]
    public static long Open(byte* request, int length, byte** output, int* outputLength)
    {
        long handle = 0;
        NativeInterop.Invoke(output, outputLength, () =>
        {
            var session = new SoundPreviewSession(NativeInterop.ReadUtf8(request, length));
            handle = Interlocked.Increment(ref NextSession);
            Sessions[handle] = session;
            return [];
        });
        return handle;
    }

    /// <summary>Parses <c>.vsndevts</c> KV3 text into JSON; floating-point values keep a decimal point.</summary>
    [UnmanagedCallersOnly(EntryPoint = "h5t_soundevents_text_to_json", CallConvs = [typeof(CallConvCdecl)])]
    public static int TextToJson(byte* text, int length, byte** output, int* outputLength) =>
        NativeInterop.Invoke(output, outputLength, () => System.Text.Encoding.UTF8.GetBytes(
            Format.SoundEvents.SoundEventText.ToJson(NativeInterop.ReadUtf8(text, length))));

    [UnmanagedCallersOnly(EntryPoint = "h5t_sound_session_close", CallConvs = [typeof(CallConvCdecl)])]
    public static void Close(long handle)
    {
        try
        {
            if (Sessions.TryRemove(handle, out var session))
                session.Dispose();
        }
        catch
        {
            // Never let exceptions escape an UnmanagedCallersOnly boundary.
        }
    }

    /// <summary>Writes the schedule JSON for a JSON request (see NATIVE_ABI.md).</summary>
    [UnmanagedCallersOnly(EntryPoint = "h5t_sound_schedule_json", CallConvs = [typeof(CallConvCdecl)])]
    public static int Schedule(long handle, byte* request, int length, byte** output, int* outputLength) =>
        NativeInterop.Invoke(output, outputLength, () => Get(handle).Schedule(NativeInterop.ReadUtf8(request, length)));

    /// <summary>Writes the decoded "H5PC" binary for a vsnd path. Returns 0 = decoded, 1 = not found, &lt;0 = error (JSON).</summary>
    [UnmanagedCallersOnly(EntryPoint = "h5t_sound_decode", CallConvs = [typeof(CallConvCdecl)])]
    public static int Decode(long handle, byte* path, int length, byte** output, int* outputLength)
    {
        var found = true;
        var status = NativeInterop.Invoke(output, outputLength, () =>
        {
            var sound = Get(handle).Decode(NativeInterop.ReadUtf8(path, length));
            found = sound is not null;
            return sound?.ToBinary() ?? [];
        });
        return status == 0 && !found ? 1 : status;
    }

    private static SoundPreviewSession Get(long handle) =>
        Sessions.TryGetValue(handle, out var session) ? session : throw new ArgumentException("The sound preview session handle is invalid.");
}
