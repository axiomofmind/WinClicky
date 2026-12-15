using System.ComponentModel;
using System.Windows;
using System.Windows.Input;
using System.Windows.Media.Imaging;

namespace WinLocalClicky.App;

public partial class DebugWindow : Window
{
    private bool _allowClose;

    public DebugWindow()
    {
        InitializeComponent();
    }

    public event EventHandler? HealthRequested;
    public event EventHandler? RestartServicesRequested;
    public event EventHandler? EmergencyStopRequested;
    public event EventHandler? CaptureRequested;
    public event EventHandler? LocateRequested;
    public event EventHandler? RunActionRequested;
    public event EventHandler? SpeakRequested;
    public event EventHandler<string>? PromptSubmitted;

    public void SetStatus(string status)
    {
        StatusText.Text = status;
    }

    public void SetScreenshot(BitmapImage? image)
    {
        PreviewImage.Source = image;
    }

    public void SetOutput(string output)
    {
        OutputBox.Text = output;
    }

    public void ClearOutput()
    {
        OutputBox.Text = "";
    }

    public void AppendLog(string message)
    {
        LogBox.AppendText($"[{DateTime.Now:HH:mm:ss}] {message}{Environment.NewLine}");
        LogBox.ScrollToEnd();
    }

    public void SetBusy(bool isBusy, bool hasPendingAction)
    {
        HealthButton.IsEnabled = !isBusy;
        RestartServicesButton.IsEnabled = !isBusy;
        EmergencyStopButton.IsEnabled = true;
        CaptureButton.IsEnabled = !isBusy;
        LocateButton.IsEnabled = !isBusy;
        SpeakButton.IsEnabled = !isBusy;
        SendPromptButton.IsEnabled = true;
        RunActionButton.IsEnabled = !isBusy && hasPendingAction;
    }

    public void SetServicesStopped(bool servicesStopped, bool hasPendingAction)
    {
        HealthButton.IsEnabled = !servicesStopped;
        RestartServicesButton.IsEnabled = true;
        EmergencyStopButton.IsEnabled = true;
        CaptureButton.IsEnabled = !servicesStopped;
        LocateButton.IsEnabled = !servicesStopped;
        SpeakButton.IsEnabled = !servicesStopped;
        SendPromptButton.IsEnabled = !servicesStopped;
        RunActionButton.IsEnabled = !servicesStopped && hasPendingAction;
    }

    public void SetRunActionEnabled(bool enabled)
    {
        RunActionButton.IsEnabled = enabled;
    }

    public void CloseForShutdown()
    {
        _allowClose = true;
        Close();
    }

    protected override void OnClosing(CancelEventArgs e)
    {
        if (!_allowClose)
        {
            e.Cancel = true;
            Hide();
            return;
        }

        base.OnClosing(e);
    }

    private void HealthButton_Click(object sender, RoutedEventArgs e) => HealthRequested?.Invoke(this, EventArgs.Empty);

    private void RestartServicesButton_Click(object sender, RoutedEventArgs e) => RestartServicesRequested?.Invoke(this, EventArgs.Empty);

    private void EmergencyStopButton_Click(object sender, RoutedEventArgs e) => EmergencyStopRequested?.Invoke(this, EventArgs.Empty);

    private void CaptureButton_Click(object sender, RoutedEventArgs e) => CaptureRequested?.Invoke(this, EventArgs.Empty);

    private void LocateButton_Click(object sender, RoutedEventArgs e) => LocateRequested?.Invoke(this, EventArgs.Empty);

    private void RunActionButton_Click(object sender, RoutedEventArgs e) => RunActionRequested?.Invoke(this, EventArgs.Empty);

    private void SpeakButton_Click(object sender, RoutedEventArgs e) => SpeakRequested?.Invoke(this, EventArgs.Empty);

    private void SendPromptButton_Click(object sender, RoutedEventArgs e) => SubmitPrompt();

    private void PromptInputBox_KeyDown(object sender, System.Windows.Input.KeyEventArgs e)
    {
        if (e.Key == Key.Enter)
        {
            e.Handled = true;
            SubmitPrompt();
        }
    }

    private void SubmitPrompt()
    {
        var text = PromptInputBox.Text.Trim();
        if (string.IsNullOrWhiteSpace(text))
        {
            return;
        }

        PromptSubmitted?.Invoke(this, text);
    }
}
