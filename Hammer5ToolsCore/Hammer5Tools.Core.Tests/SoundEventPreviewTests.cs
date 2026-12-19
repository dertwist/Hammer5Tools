using System.Buffers.Binary;
using System.Numerics;
using System.Text;
using System.Text.Json;
using Hammer5Tools.Core.Format.SoundEvents;

namespace Hammer5Tools.Core.Tests;

public sealed class SoundEventPreviewTests
{
    private const string Kv3 = """
        <!-- kv3 encoding:text:version{e21c7f3c-8a33-41c5-9977-a76d3a32aa0d} format:generic:version{7412167c-06e9-4698-aff2-e63eb59037e7} -->
        {
            "amb.base" =
            {
                type = "csgo_mega"
                volume = 1.0
                time_volume_mapping_curve = [ [ 0.0, 0.0, 0.0, 0.0, 2.0, 3.0 ], [ 0.297143, 1.0, 0.0, 0.0, 2.0, 3.0 ] ]
            }
            "amb.intermittent.atXYZ.base" =
            {
                base = "amb.base"
                volume_random_min = -0.3
                volume_random_max = 0.1
                enable_retrigger = true
                retrigger_interval_min = 1.0
                retrigger_interval_max = 10.0
                retrigger_radius = 3000.0
                distance_volume_mapping_curve =
                [
                    [ 97.14286, 1.0, -0.001763, -0.001763, 2.0, 3.0 ],
                    [ 2000.0, 0.0, -0.000526, -0.000526, 2.0, 3.0 ],
                ]
            }
            "ambient_example.outdoors.birds" =
            {
                base = "amb.intermittent.atXYZ.base"
                volume = 0.5
                retrigger_interval_min = 1.0
                retrigger_interval_max = 6.0
                position = [ 1264.0, -491.0, 64.0 ]
                vsnd_files_track_01 = [ "sounds/bird_01.vsnd", "sounds/bird_02.vsnd", "sounds/bird_03.vsnd" ]
            }
        }
        """;

    private static SoundEventBank PresetBank()
    {
        var bank = new SoundEventBank();
        foreach (var (name, data) in SoundEventBank.ParseKv3(Kv3))
            bank.Add(name, data);
        return bank;
    }

    private static SoundSchedule Schedule(SoundEventBank bank, string name, ulong seed = 123, double to = 60, double seconds = 0.5) =>
        new SoundEventScheduler(bank, _ => new SoundFileInfo(seconds, null, null))
            .Schedule(new SoundScheduleRequest(name, seed, 0, to, new Vector3(23, 23, 32)));

    [Test]
    public async Task DistanceCurveMatchesTheHermiteEvaluation()
    {
        var birds = PresetBank().Resolve("ambient_example.outdoors.birds")!;
        var curve = SoundEventCurve.Parse(birds["distance_volume_mapping_curve"])!;

        await Assert.That(curve.Evaluate(1343.615)).IsEqualTo(0.16154).Within(0.0005);
        await Assert.That(curve.Evaluate(0)).IsEqualTo(1.0);
        await Assert.That(curve.Evaluate(5000)).IsEqualTo(0.0);
    }

    [Test]
    public async Task BaseChainMergesWithOwnKeysWinning()
    {
        var birds = PresetBank().Resolve("ambient_example.outdoors.birds")!;

        await Assert.That(birds["type"]).IsEqualTo("csgo_mega");
        await Assert.That(birds["volume"]).IsEqualTo(0.5);
        await Assert.That(birds["retrigger_interval_max"]).IsEqualTo(6.0);
        await Assert.That(birds["volume_random_min"]).IsEqualTo(-0.3);
        await Assert.That(birds.ContainsKey("base")).IsFalse();
    }

    [Test]
    public async Task SameSeedGivesTheSameScheduleAndWindowsAgree()
    {
        var bank = PresetBank();
        var first = SoundEventScheduler.ToJson(Schedule(bank, "ambient_example.outdoors.birds"));
        var second = SoundEventScheduler.ToJson(Schedule(bank, "ambient_example.outdoors.birds"));
        var other = SoundEventScheduler.ToJson(Schedule(bank, "ambient_example.outdoors.birds", seed: 124));
        var shortWindow = Schedule(bank, "ambient_example.outdoors.birds", to: 30).Instances;
        var longWindow = Schedule(bank, "ambient_example.outdoors.birds", to: 60).Instances;

        await Assert.That(first.SequenceEqual(second)).IsTrue();
        await Assert.That(first.SequenceEqual(other)).IsFalse();
        await Assert.That(shortWindow.Count).IsGreaterThan(3);
        for (var i = 0; i < shortWindow.Count; i++)
            await Assert.That(longWindow[i].Start).IsEqualTo(shortWindow[i].Start);
    }

    [Test]
    public async Task InstancesUseAdditiveRandomRangesAndNeverRepeatATrack()
    {
        var schedule = Schedule(PresetBank(), "ambient_example.outdoors.birds");

        await Assert.That(schedule.Infinite).IsTrue();
        foreach (var instance in schedule.Instances)
        {
            await Assert.That(instance.Volume).IsBetween(0.2, 0.6);
            await Assert.That(instance.DistanceGain).IsEqualTo(0.16154).Within(0.0005);
        }

        for (var i = 1; i < schedule.Instances.Count; i++)
            await Assert.That(schedule.Instances[i].Track).IsNotEqualTo(schedule.Instances[i - 1].Track);
    }

    [Test]
    public async Task RetriggerWaitsOneIntervalAndCountsStartToStart()
    {
        var bank = new SoundEventBank();
        bank.AddJson(JsonDocument.Parse("""
            {"beep": {"type": "csgo_mega", "enable_retrigger": true, "retrigger_interval_min": 2, "retrigger_interval_max": 2,
                      "delay": 0.5, "vsnd_files_track_01": "sounds/beep.vsnd"}}
            """).RootElement);
        var starts = Schedule(bank, "beep", to: 9, seconds: 3).Instances.Select(instance => instance.Start).ToArray();

        // Copies spawn at 2, 4, 6, 8 and each waits the event's delay.
        await Assert.That(starts).IsEquivalentTo([2.5, 4.5, 6.5, 8.5]);
    }

    [Test]
    public async Task RetriggeredCopiesOfALongSoundOverlap()
    {
        var bank = new SoundEventBank();
        bank.AddJson(JsonDocument.Parse("""
            {"beep": {"type": "csgo_mega", "enable_retrigger": true, "retrigger_interval_min": 1, "retrigger_interval_max": 1,
                      "vsnd_files_track_01": "sounds/beep.vsnd"}}
            """).RootElement);
        var instances = Schedule(bank, "beep", to: 6, seconds: 3).Instances;

        // At t = 4.5 three 3-second copies (started at 2, 3 and 4) sound together.
        await Assert.That(instances.Count(instance => instance.Start <= 4.5 && instance.End > 4.5)).IsEqualTo(3);
    }

    [Test]
    public async Task LoopingRetriggeredCopiesStackUpToTheCap()
    {
        var bank = new SoundEventBank();
        bank.AddJson(JsonDocument.Parse("""
            {"hum": {"type": "csgo_mega", "enable_retrigger": true, "retrigger_interval_min": 1, "retrigger_interval_max": 1,
                     "vsnd_files_track_01": "sounds/hum.vsnd"}}
            """).RootElement);
        var schedule = new SoundEventScheduler(bank, _ => new SoundFileInfo(2, 0, 2))
            .Schedule(new SoundScheduleRequest("hum", 1, 0, 60, Vector3.Zero));

        await Assert.That(schedule.Instances.Take(5).Select(instance => instance.Start).ToArray()).IsEquivalentTo([1.0, 2.0, 3.0, 4.0, 5.0]);
        await Assert.That(schedule.Instances.All(instance => instance.End is null)).IsTrue();
        await Assert.That(schedule.Instances.Count).IsEqualTo(16);
        await Assert.That(schedule.Diagnostics.Count).IsEqualTo(1);
    }

    [Test]
    public async Task RetriggerCountZeroPlaysNothingAndChildrenRestartWithEachCopy()
    {
        var bank = new SoundEventBank();
        bank.AddJson(JsonDocument.Parse("""
            {"none": {"type": "csgo_mega", "enable_retrigger": true, "retrigger_count": 0, "vsnd_files_track_01": "sounds/a.vsnd"},
             "kid": {"type": "csgo_mega", "vsnd_files_track_01": "sounds/kid.vsnd"},
             "parent": {"type": "csgo_mega", "enable_retrigger": true, "retrigger_count": 2, "retrigger_interval_min": 1, "retrigger_interval_max": 1,
                        "enable_child_events": true, "soundevent_01": "kid", "vsnd_files_track_01": "sounds/p.vsnd"},
             "late": {"type": "csgo_mega", "delay": 3, "enable_child_events": true, "soundevent_01": "kid", "vsnd_files_track_01": "sounds/p.vsnd"}}
            """).RootElement);
        var kids = Schedule(bank, "parent").Instances.Where(instance => instance.File == "sounds/kid.vsnd").Select(instance => instance.Start).ToArray();
        var late = Schedule(bank, "late").Instances;

        await Assert.That(Schedule(bank, "none").Instances.Count).IsEqualTo(0);
        await Assert.That(kids).IsEquivalentTo([0.0, 1.0, 2.0]);
        await Assert.That(late.Single(instance => instance.File == "sounds/kid.vsnd").Start).IsEqualTo(0.0);
        await Assert.That(late.Single(instance => instance.File == "sounds/p.vsnd").Start).IsEqualTo(3.0);
    }

    [Test]
    public async Task InstalledGameMixPlaysVoQuieterThanWeapons()
    {
        // Reads the installed game's mixer file; without a CS2 install there is nothing to compare.
        if (Hammer5Tools.Core.IO.Domain.Cs2InstallLocator.TryLocate() is not { } root
            || Path.Combine(root, "game", "csgo", "pak01_dir.vpk") is not { } vpk || !File.Exists(vpk))
            return;
        using var index = new Hammer5Tools.Core.IO.Vpk.VpkIndex();
        index.MountVpk(vpk);
        var volumes = SoundMixer.ParseVolumes(Encoding.UTF8.GetString(index.TryReadBytes("scripts/soundmixers.txt")!));
        var decibels = 20 * Math.Log10(volumes["VO"] / volumes["Weapons"]);

        await Assert.That(decibels).IsBetween(-6.0, -4.0);
    }

    [Test]
    public async Task VsndevtsTextParsesToJsonKeepingIntegersAndFloatsApart()
    {
        var json = SoundEventText.ToJson("""
            ev = { type = "csgo_mega" volume = 1.0 count = 3 pitch = 0.1 enable = true files = [ "a.vsnd", "b.vsnd" ] curve = [ [ 0, 1.5 ] ] }
            """);
        using var document = JsonDocument.Parse(json);
        var ev = document.RootElement.GetProperty("ev");

        await Assert.That(ev.GetProperty("volume").GetRawText()).IsEqualTo("1.0");
        await Assert.That(ev.GetProperty("pitch").GetDouble()).IsEqualTo(0.1);
        await Assert.That(ev.GetProperty("enable").GetBoolean()).IsTrue();
        await Assert.That(ev.GetProperty("files")[1].GetString()).IsEqualTo("b.vsnd");
        await Assert.That(ev.GetProperty("count").GetRawText()).IsEqualTo("3");
        await Assert.That(ev.GetProperty("curve")[0][0].GetRawText()).IsEqualTo("0");
    }

    [Test]
    public async Task CompiledSoundHeaderGivesTheDecodedLengthAndLoop()
    {
        // Compares header-only info against full decoding across the installed game's sounds.
        if (Hammer5Tools.Core.IO.Domain.Cs2InstallLocator.TryLocate() is not { } root
            || Path.Combine(root, "game", "csgo", "pak01_dir.vpk") is not { } vpk || !File.Exists(vpk))
            return;
        using var index = new Hammer5Tools.Core.IO.Vpk.VpkIndex();
        index.MountVpk(vpk);
        var files = index.EnumerateEntries([".vsnd"]).Select(entry => entry.Path + "_c").Where((_, i) => i % 97 == 0).Take(150).ToList();
        var checkedFiles = 0;
        var mismatches = new List<string>();
        foreach (var file in files)
        {
            var bytes = index.TryReadBytes(file)!;
            DecodedSound sound;
            try
            {
                sound = SoundDecoder.Decode(bytes, ".vsnd_c");
            }
            catch (InvalidDataException)
            {
                continue;
            }
            checkedFiles++;
            var info = SoundDecoder.ReadCompiledInfo(bytes);
            var frame = 1.0 / sound.SampleRate;
            if (Math.Abs(info.Seconds - sound.Info.Seconds) > 2 * frame
                || info.LoopStart != sound.Info.LoopStart
                || (info.LoopEnd is { } end && Math.Abs(end - sound.Info.LoopEnd!.Value) > 2 * frame))
                mismatches.Add($"{file}: header {info} decoded {sound.Info}");
        }

        await Assert.That(checkedFiles).IsGreaterThan(50);
        await Assert.That(mismatches).IsEmpty();
    }

    [Test]
    public async Task WithoutADistanceCurveTheVolumeDoesNotFallOff()
    {
        var bank = new SoundEventBank();
        bank.AddJson(JsonDocument.Parse("""
            {"far": {"type": "csgo_mega", "position": [3023, 23, 32], "vsnd_files_track_01": "sounds/far.vsnd"},
             "flat": {"type": "csgo_mega", "position": [3023, 23, 32], "distance_volume_mapping_curve": [[0, 0.5, 0, 0, 2, 3]], "vsnd_files_track_01": "sounds/far.vsnd"}}
            """).RootElement);

        await Assert.That(Schedule(bank, "far").Instances.Single().DistanceGain).IsEqualTo(1.0);
        await Assert.That(Schedule(bank, "flat").Instances.Single().DistanceGain).IsEqualTo(1.0);
    }

    [Test]
    public async Task MusicPlaysBetweenTheTrackStartAndEndPoints()
    {
        var bank = new SoundEventBank();
        bank.AddJson(JsonDocument.Parse("""
            {"song": {"type": "csgo_music", "vsnd_files": ["sounds/music/a.vsnd"], "startpoint_01": 2, "endpoint_01": 7, "position": [900, 0, 0]}}
            """).RootElement);
        var song = new SoundEventScheduler(bank, _ => new SoundFileInfo(10, null, null))
            .Schedule(new SoundScheduleRequest("song", 1, 0, 60, Vector3.Zero)).Instances.Single();

        await Assert.That(song.FileOffset).IsEqualTo(2.0);
        await Assert.That(song.End).IsEqualTo(5.0);
        await Assert.That(song.Position).IsNull();
    }

    [Test]
    public async Task RetriggerFirstWaitCanUseTheDelay()
    {
        var bank = new SoundEventBank();
        bank.AddJson(JsonDocument.Parse("""
            {"beep": {"type": "csgo_mega", "enable_retrigger": true, "retrigger_first_uses_delay": true, "delay": 0.5,
                      "retrigger_interval_min": 2, "retrigger_interval_max": 2, "retrigger_count": 3, "vsnd_files_track_01": "sounds/beep.vsnd"}}
            """).RootElement);
        var schedule = Schedule(bank, "beep", to: 20);

        await Assert.That(schedule.Instances.Select(instance => instance.Start).ToArray()).IsEquivalentTo([0.5, 2.5, 4.5]);
        await Assert.That(schedule.Infinite).IsFalse();
    }

    [Test]
    public async Task RetriggerStartsNothingOutsideItsRadius()
    {
        var bank = new SoundEventBank();
        bank.AddJson(JsonDocument.Parse("""
            {"far": {"type": "csgo_mega", "enable_retrigger": true, "position": [1223, 23, 32], "vsnd_files_track_01": "sounds/far.vsnd"}}
            """).RootElement);
        var schedule = Schedule(bank, "far");

        await Assert.That(schedule.Instances.Count).IsEqualTo(0);
        await Assert.That(schedule.Infinite).IsFalse();
        await Assert.That(schedule.Diagnostics.Count).IsEqualTo(1);
    }

    [Test]
    public async Task MixgroupVolumeFollowsTheParentChainAndVolumeIsNotCapped()
    {
        var volumes = SoundMixer.ParseVolumes("""
            <!-- kv3 encoding:text:version{e21c7f3c-8a33-41c5-9977-a76d3a32aa0d} format:generic:version{7412167c-06e9-4698-aff2-e63eb59037e7} -->
            {
                MixGroups = [ { name = "All" parent = "" }, { name = "World" parent = "All" }, { name = "Birds" parent = "World" } ]
                SoundMixers = { Default_Mix = [ { mixgroup = "All" vol = 0.5 }, { mixgroup = "World" vol = 0.4 } ] }
            }
            """);
        var bank = new SoundEventBank();
        bank.AddJson(JsonDocument.Parse("""
            {"loud": {"type": "csgo_mega", "volume": 2, "mixgroup": "Birds", "vsnd_files_track_01": "sounds/loud.vsnd"},
             "plain": {"type": "csgo_mega", "volume": 2, "mixgroup": "Nowhere", "vsnd_files_track_01": "sounds/loud.vsnd"}}
            """).RootElement);
        SoundInstance Play(string name) => new SoundEventScheduler(bank, _ => new SoundFileInfo(1, null, null), volumes)
            .Schedule(new SoundScheduleRequest(name, 1, 0, 10, Vector3.Zero)).Instances.Single();

        await Assert.That(volumes["Birds"]).IsEqualTo(0.2).Within(1e-9);
        await Assert.That(Play("loud").Volume).IsEqualTo(0.4).Within(1e-9);
        await Assert.That(Play("plain").Volume).IsEqualTo(2.0);
    }

    [Test]
    public async Task ChildCyclesAreStartedOnceAndReported()
    {
        var bank = new SoundEventBank();
        bank.AddJson(JsonDocument.Parse("""
            {"pipe": {"type": "csgo_mega", "enable_child_events": true, "soundevent_01": "pipe", "vsnd_files_track_01": "sounds/pipe.vsnd"}}
            """).RootElement);
        var schedule = Schedule(bank, "pipe");

        await Assert.That(schedule.Instances.Count).IsEqualTo(1);
        await Assert.That(schedule.Diagnostics.Count).IsGreaterThan(0);
    }

    [Test]
    public async Task DelayShiftsTheStartAndLoopingInstancesNeverEnd()
    {
        var bank = new SoundEventBank();
        bank.AddJson(JsonDocument.Parse("""
            {"wind": {"type": "csgo_mega", "delay": 5, "pitch": 0.8, "vsnd_files_track_01": "sounds/wind.vsnd"}}
            """).RootElement);
        var schedule = new SoundEventScheduler(bank, _ => new SoundFileInfo(10, 1, 9))
            .Schedule(new SoundScheduleRequest("wind", 1, 0, 60, Vector3.Zero));

        await Assert.That(schedule.Instances.Single().Start).IsEqualTo(5.0);
        await Assert.That(schedule.Instances.Single().End).IsNull();
        await Assert.That(schedule.Infinite).IsTrue();
        await Assert.That(schedule.Markers.Any(marker => marker.Kind == "delay")).IsTrue();
        await Assert.That(schedule.Markers.Single(marker => marker.Kind == "loop").Time2!.Value).IsEqualTo(10.0).Within(1e-9);
    }

    [Test]
    public async Task DecodesPcm16WaveWithSmplLoop()
    {
        var wave = Wave(channels: 1, rate: 8000, samples: [0, 16384, -32768, 32767], loopStart: 1, loopEnd: 2);
        var sound = SoundDecoder.Decode(wave, ".wav");

        await Assert.That(sound.SampleRate).IsEqualTo(8000);
        await Assert.That(sound.Frames).IsEqualTo(4L);
        await Assert.That(sound.Samples[1]).IsEqualTo(0.5f);
        await Assert.That(sound.Samples[2]).IsEqualTo(-1f);
        await Assert.That(sound.LoopStart).IsEqualTo(1L);
        await Assert.That(sound.LoopEnd).IsEqualTo(3L);
        var binary = sound.ToBinary();
        await Assert.That(Encoding.ASCII.GetString(binary, 0, 4)).IsEqualTo("H5PC");
        await Assert.That(binary.Length).IsEqualTo(40 + 4 * 4);
    }

    private static byte[] Wave(short channels, int rate, short[] samples, int loopStart, int loopEnd)
    {
        using var stream = new MemoryStream();
        using var writer = new BinaryWriter(stream);
        writer.Write("RIFF"u8);
        writer.Write(0);
        writer.Write("WAVE"u8);
        writer.Write("fmt "u8);
        writer.Write(16);
        writer.Write((short)1);
        writer.Write(channels);
        writer.Write(rate);
        writer.Write(rate * channels * 2);
        writer.Write((short)(channels * 2));
        writer.Write((short)16);
        writer.Write("data"u8);
        writer.Write(samples.Length * 2);
        foreach (var sample in samples)
            writer.Write(sample);
        writer.Write("smpl"u8);
        writer.Write(60);
        for (var i = 0; i < 7; i++)
            writer.Write(0);
        writer.Write(1);
        writer.Write(0);
        writer.Write(0);
        writer.Write(0);
        writer.Write(loopStart);
        writer.Write(loopEnd);
        writer.Write(0);
        writer.Write(0);
        writer.Flush();
        var bytes = stream.ToArray();
        BinaryPrimitives.WriteInt32LittleEndian(bytes.AsSpan(4), bytes.Length - 8);
        return bytes;
    }
}
