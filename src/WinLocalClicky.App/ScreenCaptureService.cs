using System.Drawing.Imaging;
using System.IO;
using System.Windows;
using Forms = System.Windows.Forms;
using Drawing = System.Drawing;

namespace WinLocalClicky.App;

public sealed class ScreenCaptureService
{
    public ScreenCaptureResult CaptureCursorScreen()
    {
        var cursor = Forms.Cursor.Position;
        var screen = Forms.Screen.FromPoint(cursor);
        var bounds = screen.Bounds;

        using var bitmap = new Drawing.Bitmap(bounds.Width, bounds.Height);
        using (var graphics = Drawing.Graphics.FromImage(bitmap))
        {
            graphics.CopyFromScreen(bounds.Left, bounds.Top, 0, 0, bounds.Size);
        }

        using var stream = new MemoryStream();
        bitmap.Save(stream, ImageFormat.Jpeg);
        var bytes = stream.ToArray();
        var base64 = Convert.ToBase64String(bytes);
        var wpfBounds = new Rect(bounds.Left, bounds.Top, bounds.Width, bounds.Height);

        return new ScreenCaptureResult(
            bytes,
            base64,
            screen.DeviceName,
            bounds.Width,
            bounds.Height,
            wpfBounds);
    }
}
