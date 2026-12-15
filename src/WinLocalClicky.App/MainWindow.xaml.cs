using System.IO;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text.Json;
using System.Windows;
using System.Windows.Media.Imaging;
using System.Windows.Threading;

namespace WinLocalClicky.App;

public partial class MainWindow : Window
{
    private readonly RouterClient _router = new("http://127.0.0.1:8787");
    private readonly ScreenCaptureService _captureService = new();
    private readonly MicrophoneRecorder _microphone = new();
    private readonly AudioPlaybackQueue _audioPlayback = new();
    private readonly JsonSerializerOptions _jsonOptions = new() { WriteIndented = true };
    private readonly List<ConversationTurn> _conversationHistory = [];
    private readonly AgentContext _agentContext = new();
    private PushToTalkHook? _pushToTalk;
    private ScreenCaptureResult? _lastCapture;
    private ActionPlan? _pendingActionPlan;
    private string _lastSpokenText = "";
    private bool _isBusy;

    public MainWindow()
    {
        InitializeComponent();
        Loaded += MainWindow_Loaded;
        Closed += MainWindow_Closed;
    }

    private async void HealthButton_Click(object sender, RoutedEventArgs e)
    {
        await RunUiTask("Health", async () =>
        {
            var health = await _router.GetHealthAsync();
            OutputBox.Text = Pretty(health);
        });
    }

    private async void RestartServicesButton_Click(object sender, RoutedEventArgs e)
    {
        await RunUiTask("Restart Services", async () =>
        {
            _pendingActionPlan = null;
            _lastSpokenText = "";
            _lastCapture = null;
            PreviewImage.Source = null;
            OutputBox.Text = "";
            UpdateRunActionButton();

            Log("Restarting WinClicky services...");
            var output = await RestartServicesAsync();
            if (!string.IsNullOrWhiteSpace(output))
            {
                Log(output.Trim());
            }

            var health = await _router.GetHealthAsync();
            OutputBox.Text = Pretty(health);
            Log("Restart complete.");
        });
    }

    private async void CaptureButton_Click(object sender, RoutedEventArgs e)
    {
        await RunUiTask("Capture", async () =>
        {
            await CaptureScreenAsync(hideWindow: true);
        });
    }

    private async void LocateButton_Click(object sender, RoutedEventArgs e)
    {
        await RunUiTask("Locate", async () =>
        {
            var capture = await CaptureScreenAsync(hideWindow: true);
            var target = PromptBox.Text.Trim();
            if (string.IsNullOrWhiteSpace(target))
            {
                Log("Enter a target first.");
                return;
            }

            var result = await _router.LocateAsync(new LocateRequest
            {
                Target = target,
                ImageBase64 = capture.Base64,
                Mode = "gui_point",
                MimeType = "image/jpeg",
            });

            OutputBox.Text = Pretty(result);
            if (result.Points.Count > 0)
            {
                var point = result.Points[0];
                PointOverlayWindow.ShowPoint(capture, point.X, point.Y, point.Label ?? target);
                Log($"Locate point: {point.X:0},{point.Y:0}");
            }
            else
            {
                Log("Locate3b returned no point.");
            }
        });
    }

    private async void AskButton_Click(object sender, RoutedEventArgs e)
    {
        await AskCurrentPromptAsync();
    }

    private async void SpeakButton_Click(object sender, RoutedEventArgs e)
    {
        await RunUiTask("Speak", async () =>
        {
            if (string.IsNullOrWhiteSpace(_lastSpokenText))
            {
                Log("No assistant text to speak yet.");
                return;
            }

            await PlayTextToSpeechAsync(_lastSpokenText);
        });
    }

    private async void RunActionButton_Click(object sender, RoutedEventArgs e)
    {
        await RunUiTask("Run Action", async () =>
        {
            if (_pendingActionPlan is null)
            {
                Log("No pending action plan.");
                return;
            }

            if (_lastCapture is null)
            {
                Log("No capture is available for coordinate conversion.");
                return;
            }

            var result = await ExecuteActionPlanAsync(_pendingActionPlan, _lastCapture);
            OutputBox.Text = Pretty(result);
            Log($"Run Action: {result.Status}, executed {result.ExecutedActions} step(s).");
            _agentContext.LastActionResult = $"{result.Status}, executed {result.ExecutedActions} step(s)";
            _pendingActionPlan = null;
            UpdateRunActionButton();
        });
    }

    private async Task PlayTextToSpeechAsync(string text)
    {
        var wav = await _router.TextToSpeechAsync(new TtsRequest
        {
            Text = text,
            Voice = "af_sarah",
            Speed = 1.0,
            Lang = "en-us",
        });

        _audioPlayback.Enqueue(wav);
        Log("Queued TTS audio.");
    }

    private void MainWindow_Loaded(object sender, RoutedEventArgs e)
    {
        try
        {
            _pushToTalk = new PushToTalkHook();
            _pushToTalk.Pressed += PushToTalk_Pressed;
            _pushToTalk.Released += PushToTalk_Released;
            Log("Push-to-talk ready: hold F8.");
        }
        catch (Exception ex)
        {
            PushToTalkText.Text = "Push-to-talk hook unavailable";
            Log($"Push-to-talk hook failed: {ex.Message}");
        }
    }

    private void MainWindow_Closed(object? sender, EventArgs e)
    {
        _pushToTalk?.Dispose();
        _microphone.Dispose();
        _audioPlayback.Dispose();
    }

    private void PushToTalk_Pressed(object? sender, EventArgs e)
    {
        Dispatcher.Invoke(() =>
        {
            if (_isBusy || _microphone.IsRecording)
            {
                return;
            }

            try
            {
                _microphone.Start();
                PushToTalkText.Text = "Recording... release F8 to transcribe";
                StatusText.Text = "Recording...";
                Log("Recording started.");
            }
            catch (Exception ex)
            {
                Log($"Recording failed: {ex.Message}");
            }
        });
    }

    private void PushToTalk_Released(object? sender, EventArgs e)
    {
        Dispatcher.Invoke(async () =>
        {
            if (!_microphone.IsRecording)
            {
                return;
            }

            await RunUiTask("Transcribe", async () =>
            {
                PushToTalkText.Text = "Transcribing...";
                var wavBytes = await _microphone.StopAsync();
                if (wavBytes.Length == 0)
                {
                    Log("No audio was captured.");
                    return;
                }

                var started = Stopwatch.StartNew();
                var captureTask = CaptureScreenAsync(hideWindow: true);
                var transcriptTask = _router.TranscribeAsync(wavBytes);
                var transcript = await transcriptTask;
                var capture = await captureTask;
                if (string.IsNullOrWhiteSpace(transcript))
                {
                    Log("Whisper returned an empty transcript.");
                    return;
                }

                _agentContext.LastTranscript = transcript;
                PromptBox.Text = transcript;
                Log($"Transcript: {transcript}");
                Log($"Transcribe + capture ready in {started.Elapsed.TotalSeconds:0.0}s.");

                await AskPromptWithCaptureAsync(transcript, capture);
            });
            PushToTalkText.Text = "Push-to-talk: hold F8";
        });
    }

    private Task AskCurrentPromptAsync()
    {
        return RunUiTask("Ask", AskCurrentPromptCoreAsync);
    }

    private async Task AskCurrentPromptCoreAsync()
    {
        var capture = await CaptureScreenAsync(hideWindow: true);
        var prompt = PromptBox.Text.Trim();
        await AskPromptWithCaptureAsync(prompt, capture);
    }

    private async Task AskPromptWithCaptureAsync(string prompt, ScreenCaptureResult capture)
    {
        prompt = prompt.Trim();
        if (string.IsNullOrWhiteSpace(prompt))
        {
            Log("Enter a prompt first.");
            return;
        }

        _agentContext.LastScreenshot = $"{capture.ScreenName} {capture.Width}x{capture.Height}";
        var request = new ChatRequest
        {
            UserPrompt = prompt,
            UseLocate = true,
            Stream = false,
            ConversationHistory = [.. _conversationHistory.TakeLast(6)],
            AgentContext = _agentContext,
            AgentAutoExecuteActions = ApproveActionsCheckBox.IsChecked != true,
            AgentMaxSteps = 5,
            Screens =
            [
                new ScreenPayload
                {
                    Label = $"cursor screen {capture.ScreenName}",
                    MimeType = "image/jpeg",
                    Base64 = capture.Base64,
                    IsCursorScreen = true,
                    ScreenNumber = 1,
                    ScreenshotWidthPixels = capture.Width,
                    ScreenshotHeightPixels = capture.Height,
                }
            ],
        };

        ChatResponse response;
        var speechQueued = false;
        try
        {
            (response, speechQueued) = await RunAgentStreamAsync(request);
        }
        catch (Exception ex)
        {
            Log($"Agent stream unavailable; falling back to /chat: {ex.Message}");
            response = await _router.ChatAsync(request);
        }

        await HandleChatResponseAsync(prompt, response, capture, skipTts: speechQueued);
    }

    private async Task<(ChatResponse Response, bool SpeechQueued)> RunAgentStreamAsync(ChatRequest request)
    {
        ChatResponse? finalResponse = null;
        var speechQueued = false;
        await foreach (var agentEvent in _router.RunAgentAsync(request))
        {
            switch (agentEvent.Type)
            {
                case "session_started":
                    Log("Agent session started.");
                    break;
                case "heard_command":
                case "captured_screen":
                case "skipped_screen_capture":
                case "querying_uia":
                case "executing_action":
                case "observing_result":
                    if (!string.IsNullOrWhiteSpace(agentEvent.Message))
                    {
                        Log($"Timeline: {agentEvent.Message}");
                    }
                    break;
                case "status":
                    if (!string.IsNullOrWhiteSpace(agentEvent.Message))
                    {
                        StatusText.Text = agentEvent.Message;
                        Log($"Agent: {agentEvent.Message}");
                    }
                    break;
                case "small_model_result":
                case "classified_intent":
                    if (!string.IsNullOrWhiteSpace(agentEvent.Message))
                    {
                        StatusText.Text = agentEvent.Message;
                        Log($"Route: {agentEvent.Message}");
                    }
                    break;
                case "observation_ready":
                    Log($"Observation ready: {agentEvent.Message}");
                    break;
                case "plan_ready":
                    var planSource = TryGetAgentEventString(agentEvent, "source");
                    Log(string.IsNullOrWhiteSpace(planSource)
                        ? $"Plan ready: {agentEvent.Message}"
                        : $"Plan ready [{planSource}]: {agentEvent.Message}");
                    break;
                case "action_started":
                    Log($"Action started: {agentEvent.Message}");
                    break;
                case "action_finished":
                    Log($"Action finished: {agentEvent.Message}");
                    _agentContext.LastActionResult = agentEvent.Message;
                    break;
                case "action_failed":
                    Log($"Action failed: {agentEvent.Message}");
                    _agentContext.LastActionResult = $"failed: {agentEvent.Message}";
                    break;
                case "run_finished":
                    Log($"Action run finished: {agentEvent.Message}");
                    _agentContext.LastActionResult = agentEvent.Message;
                    break;
                case "speech_ready":
                    Log($"Speech ready: {agentEvent.Message}");
                    if (!string.IsNullOrWhiteSpace(agentEvent.Message))
                    {
                        await PlayTextToSpeechAsync(agentEvent.Message);
                        speechQueued = true;
                    }
                    break;
                case "final_response":
                    if (agentEvent.Data.ValueKind == JsonValueKind.Object)
                    {
                        finalResponse = JsonSerializer.Deserialize<ChatResponse>(
                            agentEvent.Data.GetRawText(),
                            _jsonOptions);
                    }
                    break;
                case "error":
                    throw new InvalidOperationException(agentEvent.Message);
                case "done":
                    Log("Agent session complete.");
                    break;
            }
        }

        return (
            finalResponse ?? throw new InvalidOperationException("Agent stream ended without a final response."),
            speechQueued);
    }

    private static string TryGetAgentEventString(AgentEvent agentEvent, string propertyName)
    {
        if (agentEvent.Data.ValueKind != JsonValueKind.Object ||
            !agentEvent.Data.TryGetProperty(propertyName, out var value) ||
            value.ValueKind != JsonValueKind.String)
        {
            return "";
        }

        return value.GetString() ?? "";
    }

    private async Task HandleChatResponseAsync(string prompt, ChatResponse response, ScreenCaptureResult capture, bool skipTts)
    {
        _lastSpokenText = response.SpokenText;
        _pendingActionPlan = response.ActionPlan is { Actions.Count: > 0 } ? response.ActionPlan : null;
        UpdateRunActionButton();
        OutputBox.Text = Pretty(response);
        if (response.Point is not null)
        {
            PointOverlayWindow.ShowPoint(capture, response.Point.X, response.Point.Y, response.Point.Label ?? "target");
            Log($"Chat point: {response.Point.X:0},{response.Point.Y:0}");
        }
        Log($"Assistant: {response.SpokenText}");
        if (_pendingActionPlan is not null)
        {
            Log($"Pending action: {_pendingActionPlan.Summary}");
            if (ApproveActionsCheckBox.IsChecked == true)
            {
                Log("Approve actions is enabled; press Run Action to execute.");
            }
            else
            {
                var result = await ExecuteActionPlanAsync(_pendingActionPlan, capture);
                Log($"Auto action: {result.Status}, executed {result.ExecutedActions} step(s).");
                _agentContext.LastActionResult = $"{result.Status}, executed {result.ExecutedActions} step(s)";
                _pendingActionPlan = null;
                UpdateRunActionButton();
            }
        }

        if (!skipTts && !string.IsNullOrWhiteSpace(_lastSpokenText))
        {
            await PlayTextToSpeechAsync(_lastSpokenText);
        }

        RecordConversationTurn(prompt: prompt, assistant: response.SpokenText);
    }

    private void RecordConversationTurn(string prompt, string assistant)
    {
        _conversationHistory.Add(new ConversationTurn
        {
            User = prompt,
            Assistant = assistant,
        });

        while (_conversationHistory.Count > 8)
        {
            _conversationHistory.RemoveAt(0);
        }

        if (!string.IsNullOrWhiteSpace(assistant))
        {
            _agentContext.ActiveTaskSummary = assistant.Length > 180 ? assistant[..180] : assistant;
        }
    }

    private async Task<ScreenCaptureResult> CaptureScreenAsync(bool hideWindow)
    {
        var wasVisible = IsVisible;
        if (hideWindow && wasVisible)
        {
            Hide();
            await WaitForDesktopToPresentAsync();
        }

        try
        {
            _lastCapture = _captureService.CaptureCursorScreen();
            PreviewImage.Source = LoadBitmap(_lastCapture.JpegBytes);
            Log($"Captured {_lastCapture.Width}x{_lastCapture.Height} from {_lastCapture.ScreenName}.");

            return _lastCapture;
        }
        finally
        {
            if (hideWindow && wasVisible)
            {
                RestoreToForeground();
            }
        }
    }

    private static BitmapImage LoadBitmap(byte[] bytes)
    {
        using var stream = new MemoryStream(bytes);
        var image = new BitmapImage();
        image.BeginInit();
        image.CacheOption = BitmapCacheOption.OnLoad;
        image.StreamSource = stream;
        image.EndInit();
        image.Freeze();
        return image;
    }

    private async Task RunUiTask(string name, Func<Task> action)
    {
        SetBusy(name);
        try
        {
            await action();
        }
        catch (Exception ex)
        {
            Log($"{name} failed: {ex.Message}");
            OutputBox.Text = ex.ToString();
        }
        finally
        {
            SetReady();
        }
    }

    private void SetBusy(string action)
    {
        _isBusy = true;
        StatusText.Text = $"{action}...";
        HealthButton.IsEnabled = false;
        RestartServicesButton.IsEnabled = false;
        CaptureButton.IsEnabled = false;
        LocateButton.IsEnabled = false;
        AskButton.IsEnabled = false;
        RunActionButton.IsEnabled = false;
        SpeakButton.IsEnabled = false;
        ApproveActionsCheckBox.IsEnabled = false;
    }

    private void SetReady()
    {
        _isBusy = false;
        StatusText.Text = "Ready";
        HealthButton.IsEnabled = true;
        RestartServicesButton.IsEnabled = true;
        CaptureButton.IsEnabled = true;
        LocateButton.IsEnabled = true;
        AskButton.IsEnabled = true;
        UpdateRunActionButton();
        SpeakButton.IsEnabled = true;
        ApproveActionsCheckBox.IsEnabled = true;
    }

    private void UpdateRunActionButton()
    {
        RunActionButton.IsEnabled = !_isBusy && _pendingActionPlan is { Actions.Count: > 0 };
    }

    private static ActionPlan ConvertActionPlanToScreenCoordinates(ActionPlan plan, ScreenCaptureResult capture)
    {
        if (!string.Equals(plan.CoordinateSpace, "screenshot", StringComparison.OrdinalIgnoreCase))
        {
            return plan;
        }

        return new ActionPlan
        {
            Summary = plan.Summary,
            RequiresConfirmation = plan.RequiresConfirmation,
            CoordinateSpace = "screen",
            Refusal = plan.Refusal,
            Source = plan.Source,
            Actions = plan.Actions.Select(action => new ActionStep
            {
                Type = action.Type,
                X = action.X.HasValue ? capture.Bounds.Left + action.X.Value : null,
                Y = action.Y.HasValue ? capture.Bounds.Top + action.Y.Value : null,
                StartX = action.StartX.HasValue ? capture.Bounds.Left + action.StartX.Value : null,
                StartY = action.StartY.HasValue ? capture.Bounds.Top + action.StartY.Value : null,
                EndX = action.EndX.HasValue ? capture.Bounds.Left + action.EndX.Value : null,
                EndY = action.EndY.HasValue ? capture.Bounds.Top + action.EndY.Value : null,
                DeltaX = action.DeltaX,
                DeltaY = action.DeltaY,
                Button = action.Button,
                Text = action.Text,
                Key = action.Key,
                Keys = [.. action.Keys],
                Amount = action.Amount,
                DurationMs = action.DurationMs,
                Label = action.Label,
            }).ToList(),
        };
    }

    private async Task<RunActionResponse> ExecuteActionPlanAsync(ActionPlan plan, ScreenCaptureResult capture)
    {
        var screenPlan = ConvertActionPlanToScreenCoordinates(plan, capture);
        var wasVisible = IsVisible;
        if (wasVisible)
        {
            Hide();
            await WaitForDesktopToPresentAsync();
        }

        try
        {
            var result = await _router.RunActionAsync(screenPlan);
            return result;
        }
        finally
        {
            if (wasVisible)
            {
                ShowActivated = false;
                Show();
            }
        }
    }

    private static string ResolveRepositoryRoot()
    {
        var configured = Environment.GetEnvironmentVariable("WINCLICKY_ROOT");
        if (!string.IsNullOrWhiteSpace(configured) && Directory.Exists(configured))
        {
            return configured;
        }

        var current = new DirectoryInfo(AppContext.BaseDirectory);
        while (current is not null)
        {
            if (File.Exists(Path.Combine(current.FullName, "scripts", "windows", "start-all.ps1")))
            {
                return current.FullName;
            }

            current = current.Parent;
        }

        return AppContext.BaseDirectory;
    }

    private static async Task<string> RestartServicesAsync()
    {
        var root = ResolveRepositoryRoot();
        var stopScript = Path.Combine(root, "scripts", "windows", "stop-all.ps1");
        var startScript = Path.Combine(root, "scripts", "windows", "start-all.ps1");
        var command = $"& '{stopScript}'; & '{startScript}'";

        var startInfo = new ProcessStartInfo
        {
            FileName = "powershell.exe",
            Arguments = $"-NoProfile -ExecutionPolicy Bypass -Command \"{command}\"",
            WorkingDirectory = root,
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
        };

        using var process = Process.Start(startInfo)
            ?? throw new InvalidOperationException("Failed to start PowerShell restart process.");
        var stdoutTask = process.StandardOutput.ReadToEndAsync();
        var stderrTask = process.StandardError.ReadToEndAsync();
        await process.WaitForExitAsync();

        await Task.WhenAny(Task.WhenAll(stdoutTask, stderrTask), Task.Delay(500));
        var stdout = stdoutTask.IsCompletedSuccessfully ? stdoutTask.Result : string.Empty;
        var stderr = stderrTask.IsCompletedSuccessfully ? stderrTask.Result : string.Empty;
        if (process.ExitCode != 0)
        {
            throw new InvalidOperationException($"Restart scripts failed with exit code {process.ExitCode}: {stderr}");
        }

        await Task.Delay(2500);
        return string.Join(Environment.NewLine, new[] { stdout, stderr }.Where(text => !string.IsNullOrWhiteSpace(text)));
    }

    private void RestoreToForeground()
    {
        if (WindowState == WindowState.Minimized)
        {
            WindowState = WindowState.Normal;
        }

        Show();
        Topmost = true;
        Activate();
        Focus();
        Topmost = false;
    }

    private static async Task WaitForDesktopToPresentAsync()
    {
        await Dispatcher.Yield(DispatcherPriority.ApplicationIdle);
        FlushDesktopWindowManager();
        await Task.Delay(250);
        FlushDesktopWindowManager();
    }

    private static void FlushDesktopWindowManager()
    {
        try
        {
            _ = NativeMethods.DwmFlush();
        }
        catch (DllNotFoundException)
        {
        }
        catch (EntryPointNotFoundException)
        {
        }
    }

    private void Log(string message)
    {
        LogBox.AppendText($"[{DateTime.Now:HH:mm:ss}] {message}{Environment.NewLine}");
        LogBox.ScrollToEnd();
    }

    private string Pretty<T>(T value) => JsonSerializer.Serialize(value, _jsonOptions);

    private static partial class NativeMethods
    {
        [DllImport("dwmapi.dll")]
        internal static extern int DwmFlush();
    }
}
