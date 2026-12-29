using System.Drawing.Drawing2D;
using System.Runtime.InteropServices;

namespace Shiwen.Tray;

internal enum Indicator { Ready, Paused, Attention }

internal static class Appearance
{
    private const int BackdropType = 38;
    private const int MainWindow = 2;

    internal static void Apply(Form form)
    {
        // Windows supplies the frame material and its own reduced-transparency fallback.
        if (SystemInformation.HighContrast || !OperatingSystem.IsWindowsVersionAtLeast(10, 0, 22621)) return;
        int material = MainWindow;
        _ = DwmSetWindowAttribute(form.Handle, BackdropType, ref material, sizeof(int));
    }

    internal static Icon TrayIcon(Indicator indicator)
    {
        using var bitmap = new Bitmap(48, 48);
        using var g = Graphics.FromImage(bitmap);
        g.SmoothingMode = SmoothingMode.AntiAlias;
        g.Clear(Color.Transparent);
        using var baseBrush = new LinearGradientBrush(new Rectangle(0, 0, 48, 48),
            Color.FromArgb(36, 148, 151), Color.FromArgb(20, 65, 127), 60);
        g.FillEllipse(baseBrush, 1, 1, 46, 46);
        using var line = new Pen(Color.White, 3.7f)
        {
            LineJoin = LineJoin.Round,
            StartCap = LineCap.Round,
            EndCap = LineCap.Round
        };
        g.DrawLines(line, new Point[] { new(12, 14), new(12, 31), new(23, 35), new(34, 31), new(34, 14) });
        g.DrawLines(line, new Point[] { new(12, 14), new(23, 18), new(34, 14) });
        g.DrawLine(line, 23, 18, 23, 35);
        if (indicator != Indicator.Ready)
        {
            g.FillEllipse(Brushes.White, 26, 26, 22, 22);
            if (indicator == Indicator.Paused)
            {
                g.FillRectangle(Brushes.MidnightBlue, 32, 31, 4, 12);
                g.FillRectangle(Brushes.MidnightBlue, 38, 31, 4, 12);
            }
            else
            {
                g.FillEllipse(Brushes.DarkOrange, 28, 28, 18, 18);
                g.FillRectangle(Brushes.Black, 35, 30, 4, 8);
                g.FillEllipse(Brushes.Black, 35, 39, 4, 4);
            }
        }
        nint handle = bitmap.GetHicon();
        try
        {
            using var borrowed = Icon.FromHandle(handle);
            return (Icon)borrowed.Clone();
        }
        finally
        {
            _ = DestroyIcon(handle);
        }
    }

    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    [DllImport("dwmapi.dll", ExactSpelling = true)]
    private static extern int DwmSetWindowAttribute(nint handle, int attribute, ref int value, int size);

    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    [DllImport("user32.dll", ExactSpelling = true)]
    private static extern bool DestroyIcon(nint handle);
}
