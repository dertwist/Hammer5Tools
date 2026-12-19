using System.Buffers.Binary;
using NLayer;
using ValveResourceFormat;
using ValveResourceFormat.ResourceTypes;

namespace Hammer5Tools.Core.Format.SoundEvents;

#pragma warning disable CA1819 // The sample buffer is handed to interop and mixing code as-is; copying it would double peak memory.
/// <summary>Decoded audio: interleaved float samples at the source rate, with an optional loop region in frames.</summary>
public sealed record DecodedSound(int SampleRate, int Channels, float[] Samples, long LoopStart = -1, long LoopEnd = 0)
{
    /// <summary>Gets the frame count.</summary>
    public long Frames => Channels == 0 ? 0 : Samples.Length / Channels;

    /// <summary>Gets the length and loop region in seconds.</summary>
    public SoundFileInfo Info => SampleRate <= 0
        ? new SoundFileInfo(0, null, null)
        : new SoundFileInfo((double)Frames / SampleRate,
            LoopStart >= 0 ? (double)LoopStart / SampleRate : null,
            LoopStart >= 0 ? (double)(LoopEnd > LoopStart ? LoopEnd : Frames) / SampleRate : null);

    /// <summary>
    /// Writes the binary layout documented in NATIVE_ABI.md: "H5PC", u16 version 1, u16 channels, u32 rate,
    /// i64 frames, i64 loopStart, i64 loopEnd, u32 data offset (40), then float32 samples.
    /// </summary>
    public byte[] ToBinary()
    {
        const int header = 40;
        var bytes = new byte[header + Samples.Length * 4];
        var span = bytes.AsSpan();
        "H5PC"u8.CopyTo(span);
        BinaryPrimitives.WriteUInt16LittleEndian(span[4..], 1);
        BinaryPrimitives.WriteUInt16LittleEndian(span[6..], (ushort)Channels);
        BinaryPrimitives.WriteUInt32LittleEndian(span[8..], (uint)SampleRate);
        BinaryPrimitives.WriteInt64LittleEndian(span[12..], Frames);
        BinaryPrimitives.WriteInt64LittleEndian(span[20..], LoopStart);
        BinaryPrimitives.WriteInt64LittleEndian(span[28..], LoopEnd);
        BinaryPrimitives.WriteUInt32LittleEndian(span[36..], header);
        System.Runtime.InteropServices.MemoryMarshal.AsBytes(Samples.AsSpan()).CopyTo(span[header..]);
        return bytes;
    }
}
#pragma warning restore CA1819

/// <summary>Decodes compiled vsnd resources and source .wav (PCM 8/16/24/32, float, MS-ADPCM) and .mp3 files.</summary>
public static class SoundDecoder
{
    /// <summary>Decodes a file by its extension: .vsnd_c, .wav or .mp3.</summary>
    /// <exception cref="InvalidDataException">The data is not a supported sound.</exception>
    public static DecodedSound Decode(byte[] bytes, string extension) => extension.ToLowerInvariant() switch
    {
        ".vsnd_c" => DecodeCompiled(bytes),
        ".mp3" => DecodeMp3(bytes),
        ".wav" => DecodeWave(bytes),
        _ => throw new InvalidDataException($"Unsupported sound file '{extension}'."),
    };

    private static DecodedSound DecodeCompiled(byte[] bytes)
    {
        using var stream = new MemoryStream(bytes, writable: false);
        using var resource = new Resource();
        resource.Read(stream);
        if (resource.DataBlock is not Sound sound || sound.StreamingDataSize == 0)
            throw new InvalidDataException("The resource is not a vsnd with audio data.");

        var data = new byte[sound.StreamingDataSize];
        sound.ReadStreamingData(data);
        var rate = (int)sound.SampleRate;
        var channels = (int)sound.Channels;
        var decoded = sound.SoundType switch
        {
            Sound.AudioFileType.MP3 => DecodeMp3(data, sound.SampleCount),
            Sound.AudioFileType.WAV when sound.AudioFormat == Sound.WaveAudioFormat.ADPCM =>
                new DecodedSound(rate, channels, DecodeAdpcm(data, channels, BlockAlign(sound.Header))),
            Sound.AudioFileType.WAV when sound.Bits == 8 => new DecodedSound(rate, channels, Pcm(data, 8)),
            Sound.AudioFileType.WAV => new DecodedSound(rate, channels, Pcm(data, 16)),
            _ => throw new InvalidDataException($"Unsupported compiled audio type {sound.SoundType}."),
        };
        return sound.LoopStart >= 0 ? decoded with { LoopStart = sound.LoopStart, LoopEnd = sound.LoopEnd } : decoded;
    }

    private static DecodedSound DecodeMp3(byte[] bytes, uint sampleCount = 0)
    {
        using var stream = new MemoryStream(bytes, writable: false);
        using var file = new MpegFile(stream);
        var samples = new List<float>(1 << 16);
        var buffer = new float[1 << 14];
        int read;
        while ((read = file.ReadSamples(buffer, 0, buffer.Length)) > 0)
            samples.AddRange(buffer.AsSpan(0, read));

        // A LAME-tagged file is played gaplessly in game: the decoder's own delay is skipped, as ffmpeg does too.
        var skip = HasLameTag(bytes) ? Math.Min(Mp3DecoderDelay * file.Channels, samples.Count) : 0;
        // The game plays no more than the sample count the compiled sound declares.
        var length = samples.Count - skip;
        if (sampleCount > 0)
            length = (int)Math.Min(length, (long)sampleCount * file.Channels);
        return new DecodedSound(file.SampleRate, file.Channels, [.. samples.GetRange(skip, length)]);
    }

    private const int Mp3DecoderDelay = 529;

    private static bool HasLameTag(ReadOnlySpan<byte> bytes)
    {
        // The tag lives in the first frame: an "Xing"/"Info" header followed by the encoder name.
        var head = bytes[..Math.Min(bytes.Length, 1024)];
        var tag = head.IndexOf("Info"u8) is >= 0 and var info ? info : head.IndexOf("Xing"u8);
        if (tag < 0)
            return false;
        var rest = head[tag..];
        return rest.IndexOf("LAME"u8) >= 0 || rest.IndexOf("Lavc"u8) >= 0 || rest.IndexOf("Lavf"u8) >= 0;
    }

    private static DecodedSound DecodeWave(byte[] bytes)
    {
        var span = bytes.AsSpan();
        if (span.Length < 12 || !span[..4].SequenceEqual("RIFF"u8) || !span[8..12].SequenceEqual("WAVE"u8))
            throw new InvalidDataException("The file is not a RIFF WAVE file.");

        ReadOnlySpan<byte> format = default;
        ReadOnlySpan<byte> data = default;
        long loopStart = -1;
        long loopEnd = 0;
        for (var position = 12; position + 8 <= span.Length;)
        {
            var id = span.Slice(position, 4);
            var size = (int)Math.Min(BinaryPrimitives.ReadUInt32LittleEndian(span[(position + 4)..]), (uint)(span.Length - position - 8));
            var chunk = span.Slice(position + 8, size);
            if (id.SequenceEqual("fmt "u8))
                format = chunk;
            else if (id.SequenceEqual("data"u8))
                data = chunk;
            else if (id.SequenceEqual("smpl"u8) && chunk.Length >= 52 && BinaryPrimitives.ReadUInt32LittleEndian(chunk[28..]) > 0)
            {
                loopStart = BinaryPrimitives.ReadUInt32LittleEndian(chunk[44..]);
                loopEnd = BinaryPrimitives.ReadUInt32LittleEndian(chunk[48..]) + 1L;
            }

            position += 8 + size + (size & 1);
        }

        if (format.Length < 16 || data.IsEmpty)
            throw new InvalidDataException("The WAVE file has no fmt or data chunk.");

        var tag = BinaryPrimitives.ReadUInt16LittleEndian(format);
        var channels = BinaryPrimitives.ReadUInt16LittleEndian(format[2..]);
        var rate = (int)BinaryPrimitives.ReadUInt32LittleEndian(format[4..]);
        var blockAlign = BinaryPrimitives.ReadUInt16LittleEndian(format[12..]);
        var bits = BinaryPrimitives.ReadUInt16LittleEndian(format[14..]);
        if (tag == 0xFFFE && format.Length >= 26)
            tag = BinaryPrimitives.ReadUInt16LittleEndian(format[24..]);
        if (channels == 0)
            throw new InvalidDataException("The WAVE file has no channels.");

        var samples = tag switch
        {
            1 => Pcm(data, bits),
            2 => DecodeAdpcm(data, channels, blockAlign),
            3 when bits == 32 => System.Runtime.InteropServices.MemoryMarshal.Cast<byte, float>(data[..(data.Length / 4 * 4)]).ToArray(),
            _ => throw new InvalidDataException($"Unsupported WAVE format tag {tag} ({bits} bit)."),
        };
        return new DecodedSound(rate, channels, samples, loopStart, loopEnd);
    }

    private static float[] Pcm(ReadOnlySpan<byte> data, int bits)
    {
        var width = bits / 8;
        if (width is < 1 or > 4)
            throw new InvalidDataException($"Unsupported PCM width {bits} bit.");

        var samples = new float[data.Length / width];
        for (var i = 0; i < samples.Length; i++)
        {
            var at = data[(i * width)..];
            samples[i] = width switch
            {
                1 => (at[0] - 128) / 128f,
                2 => BinaryPrimitives.ReadInt16LittleEndian(at) / 32768f,
                3 => ((at[0] << 8 | at[1] << 16 | at[2] << 24) >> 8) / 8388608f,
                _ => BinaryPrimitives.ReadInt32LittleEndian(at) / 2147483648f,
            };
        }

        return samples;
    }

    private static int BlockAlign(byte[]? header) =>
        header is { Length: >= 14 } ? BinaryPrimitives.ReadUInt16LittleEndian(header.AsSpan(12)) : 0;

    // MS-ADPCM, adapted from ValveResourceFormat Renderer/Audio/Decoders/MsAdpcmDecoder.cs @4f6b5314 (MIT).
    private static readonly int[] AdaptationTable = [230, 230, 230, 230, 307, 409, 512, 614, 768, 614, 512, 409, 307, 230, 230, 230];
    private static readonly int[] AdaptCoeff1 = [256, 512, 0, 192, 240, 460, 392];
    private static readonly int[] AdaptCoeff2 = [0, -256, 0, 64, 0, -208, -232];

    private static float[] DecodeAdpcm(ReadOnlySpan<byte> data, int channels, int blockAlign)
    {
        if (channels is < 1 or > 2 || blockAlign < 7 * channels)
            throw new InvalidDataException("Unsupported MS-ADPCM layout.");

        var output = new List<float>(data.Length * 2);
        Span<int> coeff1 = stackalloc int[2];
        Span<int> coeff2 = stackalloc int[2];
        Span<int> delta = stackalloc int[2];
        Span<int> sample1 = stackalloc int[2];
        Span<int> sample2 = stackalloc int[2];
        for (var offset = 0; offset + 7 * channels <= data.Length; offset += blockAlign)
        {
            var block = data.Slice(offset, Math.Min(blockAlign, data.Length - offset));
            var position = 0;
            for (var ch = 0; ch < channels; ch++)
            {
                var predictor = Math.Min((int)block[position++], 6);
                coeff1[ch] = AdaptCoeff1[predictor];
                coeff2[ch] = AdaptCoeff2[predictor];
            }

            for (var ch = 0; ch < channels; ch++, position += 2)
                delta[ch] = BinaryPrimitives.ReadInt16LittleEndian(block[position..]);
            for (var ch = 0; ch < channels; ch++, position += 2)
                sample1[ch] = BinaryPrimitives.ReadInt16LittleEndian(block[position..]);
            for (var ch = 0; ch < channels; ch++, position += 2)
                sample2[ch] = BinaryPrimitives.ReadInt16LittleEndian(block[position..]);
            for (var ch = 0; ch < channels; ch++)
                output.Add(sample2[ch] / 32768f);
            for (var ch = 0; ch < channels; ch++)
                output.Add(sample1[ch] / 32768f);

            var channel = 0;
            for (; position < block.Length; position++)
            {
                foreach (var nibble in (ReadOnlySpan<int>)[block[position] >> 4, block[position] & 0xF])
                {
                    var signed = nibble >= 8 ? nibble - 16 : nibble;
                    var predicted = Math.Clamp((sample1[channel] * coeff1[channel] + sample2[channel] * coeff2[channel]) / 256 + signed * delta[channel], short.MinValue, short.MaxValue);
                    sample2[channel] = sample1[channel];
                    sample1[channel] = predicted;
                    delta[channel] = Math.Max(AdaptationTable[nibble] * delta[channel] / 256, 16);
                    output.Add(predicted / 32768f);
                    channel = (channel + 1) % channels;
                }
            }
        }

        return [.. output];
    }
}
