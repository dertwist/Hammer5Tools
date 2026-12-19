using System.Numerics;

using Hammer5Tools.Core.Rendering.MapViewer;

namespace Hammer5Tools.Core.Tests;

public sealed class MapViewerEntityTests
{
    [Test]
    [Arguments(10f, 30f, 45f)]
    [Arguments(-60f, 170f, -20f)]
    [Arguments(0f, -90f, 0f)]
    public async Task AnglesRoundTripThroughTheReadersRotation(float pitch, float yaw, float roll)
    {
        // Built as ValveMapSceneReader.LocalTransform builds a node's rotation.
        var rotation = Matrix4x4.CreateRotationX(float.DegreesToRadians(roll))
            * Matrix4x4.CreateRotationY(float.DegreesToRadians(pitch))
            * Matrix4x4.CreateRotationZ(float.DegreesToRadians(yaw));

        var angles = MapViewerEntity.ToAngles(rotation);

        await Assert.That(angles.X).IsEqualTo(pitch).Within(0.01f);
        await Assert.That(angles.Y).IsEqualTo(yaw).Within(0.01f);
        await Assert.That(angles.Z).IsEqualTo(roll).Within(0.01f);
    }
}
