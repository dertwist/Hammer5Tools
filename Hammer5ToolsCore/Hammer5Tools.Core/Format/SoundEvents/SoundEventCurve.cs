namespace Hammer5Tools.Core.Format.SoundEvents;

/// <summary>
/// A sound event mapping curve: points <c>[x, y, tangentIn, tangentOut, typeLeft, typeRight]</c>, cubic Hermite between points,
/// clamped to the first and last point and to the range of the authored y values.
/// </summary>
/// <remarks>Adapted from ValveResourceFormat Renderer/Audio/SoundEventCurve.cs @4f6b5314 (MIT).</remarks>
public sealed class SoundEventCurve
{
    private const double XEpsilon = 0.0001;
    private const double SineSteep = 1.6030499935150146;
    private const double SineShallow = 0.04133769869804382;

    private readonly Knot[] knots;
    private readonly double outputMin;
    private readonly double outputMax;

    private SoundEventCurve(Knot[] knots)
    {
        this.knots = knots;
        outputMin = knots.Min(knot => knot.Y);
        outputMax = knots.Max(knot => knot.Y);
    }

    /// <summary>Gets the number of distinct points.</summary>
    public int Count => knots.Length;

    /// <summary>Gets the first point's x.</summary>
    public double MinX => knots[0].X;

    /// <summary>Gets the last point's x.</summary>
    public double MaxX => knots[^1].X;

    /// <summary>Gets the authored points after sorting, as (x, y) pairs.</summary>
    public IEnumerable<(double X, double Y)> Points => knots.Select(knot => (knot.X, knot.Y));

    /// <summary>Parses a curve value (a list of numeric lists), or returns null when it has no usable point.</summary>
    public static SoundEventCurve? Parse(object? value)
    {
        if (value is not List<object?> list)
            return null;

        var authored = new List<(Knot Knot, int TypeIn, int TypeOut, int Order)>();
        foreach (var item in list)
        {
            if (item is not List<object?> point || point.Count < 2 || !SoundEventValue.TryNumber(point[0], out var x) || !SoundEventValue.TryNumber(point[1], out var y))
                continue;

            var tangentIn = point.Count > 2 && SoundEventValue.TryNumber(point[2], out var value2) ? value2 : 0;
            var tangentOut = point.Count > 3 && SoundEventValue.TryNumber(point[3], out var value3) ? value3 : 0;
            var typeIn = point.Count > 4 && SoundEventValue.TryNumber(point[4], out var value4) ? (int)value4 : 0;
            var typeOut = point.Count > 5 && SoundEventValue.TryNumber(point[5], out var value5) ? (int)value5 : 0;
            authored.Add((new Knot(x, y, tangentIn, tangentOut), typeIn, typeOut, authored.Count));
        }

        if (authored.Count == 0)
            return null;

        authored.Sort((a, b) => a.Knot.X != b.Knot.X ? a.Knot.X.CompareTo(b.Knot.X) : a.Order.CompareTo(b.Order));
        var unique = new List<(Knot Knot, int TypeIn, int TypeOut, int Order)>();
        foreach (var point in authored)
        {
            if (unique.Count > 0 && unique[^1].Knot.X == point.Knot.X)
                unique.RemoveAt(unique.Count - 1);
            unique.Add(point);
        }

        var knots = unique.Select(point => point.Knot).ToArray();
        for (var i = 1; i < knots.Length; i++)
            knots[i] = knots[i] with { X = Math.Max(knots[i].X, knots[i - 1].X + XEpsilon) };

        for (var i = 0; knots.Length > 1 && i < knots.Length; i++)
        {
            var knot = knots[i];
            var hasPrevious = i > 0;
            var hasNext = i + 1 < knots.Length;
            var previous = hasPrevious ? knots[i - 1] : knot;
            var next = hasNext ? knots[i + 1] : knot;
            var previousSlope = hasPrevious ? Slope(previous, knot) : 0;
            var nextSlope = hasNext ? Slope(knot, next) : 0;
            var spanSlope = hasPrevious && hasNext ? Slope(previous, next) : hasPrevious ? previousSlope : nextSlope;
            var typeIn = unique[i].TypeIn;
            var typeOut = unique[i].TypeOut;

            var tangentIn = typeIn switch
            {
                0 => previousSlope,
                1 => spanSlope,
                3 or 5 => 0,
                4 => Sine(knot.Y > previous.Y ? -SineShallow : -SineSteep, knot.X - previous.X),
                _ => knot.TangentIn,
            };
            var tangentOut = typeOut switch
            {
                0 => nextSlope,
                1 => spanSlope,
                3 => tangentIn,
                4 => Sine(next.Y > knot.Y ? SineSteep : SineShallow, next.X - knot.X),
                5 => 0,
                _ => knot.TangentOut,
            };
            knots[i] = knot with { TangentIn = typeIn == 3 ? tangentOut : tangentIn, TangentOut = tangentOut };
        }

        return new SoundEventCurve(knots);
    }

    /// <summary>Evaluates the curve at <paramref name="x"/>.</summary>
    public double Evaluate(double x)
    {
        if (x <= knots[0].X)
            return knots[0].Y;
        if (x >= knots[^1].X)
            return knots[^1].Y;

        var index = 1;
        while (x > knots[index].X)
            index++;

        var left = knots[index - 1];
        var right = knots[index];
        var width = right.X - left.X;
        var t = (x - left.X) / width;
        var t2 = t * t;
        var t3 = t2 * t;
        var value = (2 * t3 - 3 * t2 + 1) * left.Y + (t3 - 2 * t2 + t) * left.TangentOut * width
            + (-2 * t3 + 3 * t2) * right.Y + (t3 - t2) * right.TangentIn * width;
        return Math.Clamp(value, outputMin, outputMax);
    }

    /// <summary>Returns the authored points plus <paramref name="count"/> evenly spaced samples, sorted by x.</summary>
    public IReadOnlyList<double[]> Sample(int count)
    {
        var xs = new SortedSet<double>(knots.Select(knot => knot.X));
        for (var i = 0; i < count && knots.Length > 1; i++)
            xs.Add(MinX + (MaxX - MinX) * i / (count - 1));
        return [.. xs.Select(x => new[] { x, Evaluate(x) })];
    }

    private static double Slope(Knot from, Knot to) => (to.Y - from.Y) / (to.X - from.X);

    private static double Sine(double slope, double width) => width != 0 ? slope / width : slope;

    private readonly record struct Knot(double X, double Y, double TangentIn, double TangentOut);
}
