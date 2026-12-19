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

    /// <summary>Reads a compiled vsnd's length and loop region from its header, without decoding the audio.</summary>
    /// <exception cref="InvalidDataException">The data is not a vsnd with audio data.</exception>
    public static SoundFileInfo ReadCompiledInfo(byte[] bytes)
    {
        using var stream = new MemoryStream(bytes, writable: false);
        using var resource = new Resource();
        resource.Read(stream);
        if (resource.DataBlock is not Sound sound || sound.StreamingDataSize == 0 || sound.SampleRate == 0)
            throw new InvalidDataException("The resource is not a vsnd with audio data.");

        double rate = sound.SampleRate;
        var seconds = sound.SampleCount > 0 ? sound.SampleCount / rate : sound.Duration;
        if (sound.LoopStart < 0)
            return new SoundFileInfo(seconds, null, null);
        var loopEnd = sound.LoopEnd > sound.LoopStart ? sound.LoopEnd / rate : seconds;
        return new SoundFileInfo(seconds, sound.LoopStart / rate, loopEnd);
    }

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
        // Decode without the gapless tag so the decoder trims nothing, then trim exactly what the tag says.
        var tag = ReadGaplessTag(bytes);
        var input = tag is { } found ? [.. bytes.AsSpan(0, found.Offset), .. bytes.AsSpan(found.Offset + found.Length)] : bytes;
        using var stream = new MemoryStream(input, writable: false);
        using var file = new MpegFile(stream);
        var samples = new List<float>(1 << 16);
        var buffer = new float[1 << 14];
        int read;
        while ((read = file.ReadSamples(buffer, 0, buffer.Length)) > 0)
            samples.AddRange(buffer.AsSpan(0, read));

        var channels = Math.Max(file.Channels, 1);
        var frames = samples.Count / channels;
        // A tagged file plays gaplessly, as in game: skip the encoder delay plus the decoder's own delay.
        var skip = tag is { } gapless ? Math.Min(gapless.Delay + Mp3DecoderDelay, frames) : 0;
        var length = frames - skip;
        if (tag is { } info && info.Frames > 0)
            length = Math.Min(length, info.Frames * info.SamplesPerFrame - info.Delay - info.Padding);
        // The game plays no more than the sample count the compiled sound declares.
        if (sampleCount > 0)
            length = (int)Math.Min(length, sampleCount);
        length = Math.Max(length, 0);
        return new DecodedSound(file.SampleRate, channels, [.. samples.GetRange(skip * channels, length * channels)]);
    }

    private const int Mp3DecoderDelay = 529;

    private readonly record struct GaplessTag(int Offset, int Length, int Frames, int SamplesPerFrame, int Delay, int Padding);

    private static readonly int[] Mpeg1Bitrates = [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320];
    private static readonly int[] Mpeg2Bitrates = [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160];

    /// <summary>Finds the Xing/Info frame of an mp3 and its LAME-style encoder delay and padding, if any.</summary>
    private static GaplessTag? ReadGaplessTag(ReadOnlySpan<byte> bytes)
    {
        var offset = 0;
        if (bytes.Length >= 10 && bytes[..3].SequenceEqual("ID3"u8))
            offset = 10 + ((bytes[6] & 0x7F) << 21 | (bytes[7] & 0x7F) << 14 | (bytes[8] & 0x7F) << 7 | (bytes[9] & 0x7F));
        if (offset + 4 > bytes.Length)
            return null;
        var header = BinaryPrimitives.ReadUInt32BigEndian(bytes[offset..]);
        var version = (int)(header >> 19) & 3;
        var bitrateIndex = (int)(header >> 12) & 15;
        var rateIndex = (int)(header >> 10) & 3;
        if (header >> 21 != 0x7FF || version == 1 || ((header >> 17) & 3) != 1 || bitrateIndex is 0 or 15 || rateIndex == 3)
            return null;
        var mpeg1 = version == 3;
        int[] rates = version switch { 3 => [44100, 48000, 32000], 2 => [22050, 24000, 16000], _ => [11025, 12000, 8000] };
        var size = (mpeg1 ? 144 : 72) * (mpeg1 ? Mpeg1Bitrates : Mpeg2Bitrates)[bitrateIndex] * 1000 / rates[rateIndex] + (int)((header >> 9) & 1);
        var mono = ((header >> 6) & 3) == 3;
        var at = offset + 4 + (mpeg1 ? (mono ? 17 : 32) : (mono ? 9 : 17));
        if (at + 8 > bytes.Length || offset + size > bytes.Length
            || !(bytes.Slice(at, 4).SequenceEqual("Xing"u8) || bytes.Slice(at, 4).SequenceEqual("Info"u8)))
            return null;
        var flags = BinaryPrimitives.ReadUInt32BigEndian(bytes[(at + 4)..]);
        at += 8;
        var frameCount = 0;
        if ((flags & 1) != 0)
        {
            frameCount = (int)BinaryPrimitives.ReadUInt32BigEndian(bytes[at..]);
            at += 4;
        }
        at += ((flags & 2) != 0 ? 4 : 0) + ((flags & 4) != 0 ? 100 : 0) + ((flags & 8) != 0 ? 4 : 0);
        // The encoder extension: a 9-byte encoder name, then delay and padding as two 12-bit numbers at byte 21.
        var delay = 0;
        var padding = 0;
        if (at + 24 <= offset + size && (bytes.Slice(at, 4).SequenceEqual("LAME"u8) || bytes.Slice(at, 4).SequenceEqual("Lavc"u8)
            || bytes.Slice(at, 4).SequenceEqual("Lavf"u8) || bytes.Slice(at, 4).SequenceEqual("L3.9"u8)))
        {
            delay = bytes[at + 21] << 4 | bytes[at + 22] >> 4;
            padding = (bytes[at + 22] & 0x0F) << 8 | bytes[at + 23];
        }

        return new GaplessTag(offset, size, frameCount, mpeg1 ? 1152 : 576, delay, padding);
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
