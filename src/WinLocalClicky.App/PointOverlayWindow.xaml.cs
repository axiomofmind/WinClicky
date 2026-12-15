using System.Windows;
using System.Windows.Threading;

namespace WinLocalClicky.App;

public partial class PointOverlayWindow : Window
{
    private static PointOverlayWindow? _active;

    public PointOverlayWindow()
    {
        InitializeComponent();
    }

    public static void ShowPoint(ScreenCaptureResult capture, double screenshotX, double screenshotY, string label)
    {
        _active?.Close();

        var screenX = capture.Bounds.Left + (screenshotX / capture.Width) * capture.Bounds.Width;
        var screenY = capture.Bounds.Top + (screenshotY / capture.Height) * capture.Bounds.Height;

        var window = new PointOverlayWindow
        {
            Left = screenX - 50,
            Top = screenY - 50,
        };
        window.LabelText.Text = label;
        _active = window;
        window.Show();

        var timer = new DispatcherTimer { Interval = TimeSpan.FromSeconds(4.5) };
        timer.Tick += (_, _) =>
        {
            timer.Stop();
            if (_active == window)
            {
                _active = null;
            }
            window.Close();
        };
        timer.Start();
    }
}
