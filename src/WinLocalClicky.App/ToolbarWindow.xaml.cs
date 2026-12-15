using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text.Json;
using System.Text.RegularExpressions;
using System.Windows;
using System.Windows.Input;
using System.Windows.Media.Imaging;
using System.Windows.Threading;

namespace WinLocalClicky.App;

public enum ListeningMode
{
    PushToTalk,
    AlwaysOn,
}

public partial class ToolbarWindow : Window
{
    private readonly RouterClient _router = new("http://127.0.0.1:8787");
    private readonly ScreenCaptureService _captureService = new();
    private readonly MicrophoneRecorder _microphone = new();
    private readonly AlwaysOnListeningService _alwaysOnListening = new();
    private readonly AudioPlaybackQueue _audioPlayback = new();
    private readonly JsonSerializerOptions _jsonOptions = new() { WriteIndented = true };
    private readonly List<ConversationTurn> _conversationHistory = [];
    private readonly AgentContext _agentContext = new();
    private readonly DebugWindow _debugWindow = new();
    private PushToTalkHook? _pushToTalk;
    private ScreenCaptureResult? _lastCapture;
    private ActionPlan? _pendingActionPlan;
    private CancellationTokenSource? _activeRequestCts;
    private CancellationTokenSource? _alwaysOnSegmentCts;
    private byte[]? _queuedAlwaysOnSegment;
    private CancellationTokenSource _ttsCts = new();
    private int _ttsGeneration;
    private string _lastSpokenText = "";
    private ListeningMode _listeningMode = ListeningMode.PushToTalk;
    private DateTimeOffset _wakeWindowUntil = DateTimeOffset.MinValue;
    private bool _isBusy;
    private bool _servicesStopped;
    private bool _hardMuted;

    public ToolbarWindow()
    {
        InitializeComponent();
        Loaded += ToolbarWindow_Loaded;
        Closed += ToolbarWindow_Closed;
        WireDebugWindow();
    }

    private void WireDebugWindow()
    {
        _debugWindow.HealthRequested += async (_, _) => await RunUiTask("Health", ShowHealthAsync);
        _debugWindow.RestartServicesRequested += async (_, _) => await RunUiTask("Restart Services", RestartServicesCoreAsync);
        _debugWindow.EmergencyStopRequested += async (_, _) => await EmergencyStopCoreAsync();
        _debugWindow.CaptureRequested += async (_, _) => await RunUiTask("Capture", async () => await CaptureScreenAsync(hideWindow: true));
        _debugWindow.LocateRequested += async (_, _) => await RunUiTask("Locate", LocateCoreAsync);
        _debugWindow.RunActionRequested += async (_, _) => await RunPendingActionAsync();
        _debugWindow.SpeakRequested += async (_, _) => await RunUiTask("Speak", SpeakLastAsync);
        _debugWindow.PromptSubmitted += async (_, prompt) =>
        {
            _audioPlayback.Stop();
            if (_isBusy)
            {
                await InterruptCurrentRunAsync("New typed command interrupted current run.");
                await WaitUntilReadyForInputAsync();
            }

            PromptBox.Text = prompt;
            await AskCurrentPromptAsync();
        };
    }

    private void ToolbarWindow_Loaded(object sender, RoutedEventArgs e)
    {
        var workArea = SystemParameters.WorkArea;
        Left = Math.Max(workArea.Left, workArea.Right - Width - 16);
        Top = workArea.Top + 16;

        _alwaysOnListening.StateChanged += AlwaysOnListening_StateChanged;
        _alwaysOnListening.SpeechSegmentCompleted += AlwaysOnListening_SpeechSegmentCompleted;

        try
        {
            _pushToTalk = new PushToTalkHook();
            _pushToTalk.Pressed += PushToTalk_Pressed;
            _pushToTalk.Released += PushToTalk_Released;
            _pushToTalk.ToggleAlwaysOnRequested += PushToTalk_ToggleAlwaysOnRequested;
            UpdateListeningUi();
            Log("Push-to-talk ready: hold F8. Toggle always-on with F9.");
        }
        catch (Exception ex)
        {
            SetMicState("F8 unavailable");
            Log($"Push-to-talk hook failed: {ex.Message}");
        }

        _ = EnsureServicesStartedOnLaunchAsync();
    }

    private async Task EnsureServicesStartedOnLaunchAsync()
    {
        try
        {
            await _router.GetHealthAsync();
            Log("Connected to running WinClicky services.");
            return;
        }
        catch
        {
            // Router not running yet; auto-start services below.
        }

        SetStatus("Starting...");
        Log("Local router offline — starting WinClicky services automatically...");
        try
        {
            var root = ResolveRepositoryRoot();
            var startScript = Path.Combine(root, "scripts", "windows", "start-all.ps1");
            if (!File.Exists(startScript))
            {
                SetStatus("No scripts");
                Log($"Could not find {startScript}.");
                return;
            }

            var startInfo = new ProcessStartInfo
            {
                FileName = "powershell.exe",
                Arguments = $"-NoProfile -ExecutionPolicy Bypass -File \"{startScript}\"",
                WorkingDirectory = root,
                UseShellExecute = false,
                CreateNoWindow = true,
                RedirectStandardOutput = true,
                RedirectStandardError = true,
            };

            using var process = Process.Start(startInfo);
            if (process is not null)
            {
                var stdoutTask = process.StandardOutput.ReadToEndAsync();
                var stderrTask = process.StandardError.ReadToEndAsync();
                await process.WaitForExitAsync();
                await Task.WhenAny(Task.WhenAll(stdoutTask, stderrTask), Task.Delay(500));
            }

            for (var attempt = 0; attempt < 20; attempt++)
            {
                await Task.Delay(750);
                try
                {
                    await _router.GetHealthAsync();
                    SetStatus("Ready");
                    Log("WinClicky services are online.");
                    return;
                }
                catch
                {
                }
            }

            SetStatus("Starting...");
            Log("Services launched; models may still be warming up. Check Log > Health.");
        }
        catch (Exception ex)
        {
            SetStatus("Start failed");
            Log($"Auto-start failed: {ex.Message}");
        }
    }

    private void ToolbarWindow_Closed(object? sender, EventArgs e)
    {
        _activeRequestCts?.Cancel();
        _alwaysOnSegmentCts?.Cancel();
        _ttsCts.Cancel();
        _ttsCts.Dispose();
        _pushToTalk?.Dispose();
        _alwaysOnListening.Dispose();
        _microphone.Dispose();
        _audioPlayback.Dispose();
        _debugWindow.CloseForShutdown();
    }

    private async void AskButton_Click(object sender, RoutedEventArgs e)
    {
        _audioPlayback.Stop();
        if (_isBusy)
        {
            await InterruptCurrentRunAsync("Ask interrupted current run.");
            await WaitUntilReadyForInputAsync();
        }

        await AskCurrentPromptAsync();
    }

    private async void ConfirmActionButton_Click(object sender, RoutedEventArgs e)
    {
        await RunPendingActionAsync();
    }

    private async void StopButton_Click(object sender, RoutedEventArgs e)
    {
        await InterruptCurrentRunAsync("Stop requested.");
        Log("Stop requested.");
    }

    private async void ListeningModeButton_Click(object sender, RoutedEventArgs e)
    {
        await ToggleAlwaysOnModeAsync();
    }

    private async void MuteButton_Click(object sender, RoutedEventArgs e)
    {
        await SetHardMutedAsync(!_hardMuted);
    }

    private async void EmergencyStopButton_Click(object sender, RoutedEventArgs e)
    {
        await EmergencyStopCoreAsync();
    }

    private void DebugButton_Click(object sender, RoutedEventArgs e)
    {
        if (!_debugWindow.IsVisible)
        {
            _debugWindow.Show();
        }

        _debugWindow.Activate();
    }

    private async void ExitButton_Click(object sender, RoutedEventArgs e)
    {
        ExitButton.IsEnabled = false;
        SetStatus("Stopping...");
        _audioPlayback.Stop();
        _activeRequestCts?.Cancel();
        _alwaysOnSegmentCts?.Cancel();
        StopAlwaysOnCapture();
        try
        {
            await StopServicesAsync();
        }
        catch (Exception ex)
        {
            Log($"Stop on exit failed: {ex.Message}");
        }

        Close();
    }

    private void ToolbarDrag_MouseLeftButtonDown(object sender, MouseButtonEventArgs e)
    {
        if (e.ButtonState == MouseButtonState.Pressed)
        {
            DragMove();
        }
    }

    private async Task ShowHealthAsync()
    {
        var health = await _router.GetHealthAsync();
        SetDebugOutput(Pretty(health));
    }

    private async Task RestartServicesCoreAsync()
    {
        _pendingActionPlan = null;
        _lastSpokenText = "";
        _lastCapture = null;
        _debugWindow.SetScreenshot(null);
        _debugWindow.ClearOutput();
        UpdateRunActionButton();

        Log("Restarting WinClicky services...");
        var output = await RestartServicesAsync();
        if (!string.IsNullOrWhiteSpace(output))
        {
            Log(output.Trim());
        }

        var health = await _router.GetHealthAsync();
        SetDebugOutput(Pretty(health));
        _servicesStopped = false;
        Log("Restart complete.");
    }

    private async Task EmergencyStopCoreAsync()
    {
        _servicesStopped = true;
        await InterruptCurrentRunAsync("Emergency stop requested.");
        StopAlwaysOnCapture();
        _pendingActionPlan = null;
        UpdateRunActionButton();

        SetBusy("Emergency stop");
        SetMicState("Services stopped");
        try
        {
            Log("Emergency stop requested; stopping WinClicky services...");
            var output = await StopServicesAsync();
            if (!string.IsNullOrWhiteSpace(output))
            {
                Log(output.Trim());
            }

            SetStatus("Services stopped. Use Debug > Restart to resume.");
            SetDebugOutput("WinClicky service ports are stopped. Use Restart to start services again.");
            Log("Emergency stop complete.");
        }
        catch (Exception ex)
        {
            Log($"Emergency stop failed: {ex.Message}");
            SetDebugOutput(ex.ToString());
        }
        finally
        {
            SetReady();
        }
    }

    private async Task LocateCoreAsync()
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

        SetDebugOutput(Pretty(result));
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
    }

    private async Task SpeakLastAsync()
    {
        if (string.IsNullOrWhiteSpace(_lastSpokenText))
        {
            Log("No assistant text to speak yet.");
            return;
        }

        await PlayTextToSpeechAsync(_lastSpokenText);
    }

    private async Task RunPendingActionAsync()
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

            var executionCapture = _lastCapture;
            if (ActionPlanNeedsScreenshotConversion(_pendingActionPlan) && executionCapture is null)
            {
                Log("Capturing screen for screenshot-coordinate action conversion.");
                executionCapture = await CaptureScreenAsync(hideWindow: true);
            }

            var result = await ExecuteActionPlanAsync(_pendingActionPlan, executionCapture);
            SetDebugOutput(Pretty(result));
            Log($"Run Action: {result.Status}, executed {result.ExecutedActions} step(s).");
            _agentContext.LastActionResult = $"{result.Status}, executed {result.ExecutedActions} step(s)";
            _pendingActionPlan = null;
            UpdateRunActionButton();
        });
    }

    private async Task PlayTextToSpeechAsync(string text, CancellationToken cancellationToken = default)
    {
        var wav = await _router.TextToSpeechAsync(new TtsRequest
        {
            Text = text,
            Voice = "af_sarah",
            Speed = 1.0,
            Lang = "en-us",
        }, cancellationToken);

        cancellationToken.ThrowIfCancellationRequested();
        _audioPlayback.Enqueue(wav);
        Log("Queued TTS audio.");
    }

    private void QueueTextToSpeech(string text)
    {
        _ = QueueTextToSpeechAsync(text);
    }

    private async Task QueueTextToSpeechAsync(string text)
    {
        var generation = _ttsGeneration;
        var cancellationToken = _ttsCts.Token;
        try
        {
            var wav = await _router.TextToSpeechAsync(new TtsRequest
            {
                Text = text,
                Voice = "af_sarah",
                Speed = 1.0,
                Lang = "en-us",
            }, cancellationToken);

            if (generation != _ttsGeneration || cancellationToken.IsCancellationRequested)
            {
                return;
            }

            _audioPlayback.Enqueue(wav);
            Log("Queued TTS audio.");
        }
        catch (OperationCanceledException)
        {
        }
        catch (Exception ex)
        {
            Log($"TTS failed: {ex.Message}");
        }
    }

    private void PushToTalk_Pressed(object? sender, EventArgs e)
    {
        Dispatcher.Invoke(async () =>
        {
            if (_microphone.IsRecording)
            {
                return;
            }

            if (_servicesStopped)
            {
                SetStatus("Services stopped. Use Debug > Restart to resume.");
                return;
            }

            _audioPlayback.Stop();
            if (_isBusy)
            {
                await InterruptCurrentRunAsync("Push-to-talk interrupted current run.");
                await WaitUntilReadyForInputAsync();
            }

            try
            {
                StopAlwaysOnCapture();
                _microphone.Start();
                SetMicState("Listening");
                SetStatus("Recording...");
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
                SetMicState("Transcribing");
                var wavBytes = await _microphone.StopAsync();
                if (wavBytes.Length == 0)
                {
                    Log("No audio was captured.");
                    return;
                }

                var started = Stopwatch.StartNew();
                var transcriptTask = _router.TranscribeAsync(wavBytes);
                var transcript = await transcriptTask;
                if (string.IsNullOrWhiteSpace(transcript))
                {
                    Log("Whisper returned an empty transcript.");
                    return;
                }

                _agentContext.LastTranscript = transcript;
                PromptBox.Text = transcript;
                Log($"Transcript: {transcript}");
                Log($"Transcribe ready in {started.Elapsed.TotalSeconds:0.0}s.");

                await AskPromptAsync(transcript, requestCts: null);
            });
            if (_listeningMode == ListeningMode.AlwaysOn && !_hardMuted && !_servicesStopped)
            {
                StartAlwaysOnCapture();
            }
            else
            {
                UpdateListeningUi();
            }
        });
    }

    private void PushToTalk_ToggleAlwaysOnRequested(object? sender, EventArgs e)
    {
        Dispatcher.Invoke(async () => await ToggleAlwaysOnModeAsync());
    }

    private void AlwaysOnListening_StateChanged(object? sender, string state)
    {
        Dispatcher.Invoke(() =>
        {
            if (_listeningMode == ListeningMode.AlwaysOn && !_hardMuted && !_servicesStopped)
            {
                SetMicState(state);
            }
        });
    }

    private void AlwaysOnListening_SpeechSegmentCompleted(object? sender, byte[] wavBytes)
    {
        Dispatcher.Invoke(async () => await HandleAlwaysOnSegmentAsync(wavBytes));
    }

    private Task AskCurrentPromptAsync()
    {
        return RunUiTask("Ask", AskCurrentPromptCoreAsync);
    }

    private async Task AskCurrentPromptCoreAsync()
    {
        var prompt = PromptBox.Text.Trim();
        await AskPromptAsync(prompt, requestCts: null);
    }

    private async Task AskPromptAsync(string prompt, CancellationTokenSource? requestCts)
    {
        prompt = prompt.Trim();
        if (string.IsNullOrWhiteSpace(prompt))
        {
            Log("Enter a prompt first.");
            return;
        }

        var ownsCts = requestCts is null;
        requestCts ??= new CancellationTokenSource();
        _activeRequestCts = requestCts;
        try
        {
            var (capture, route) = await CaptureScreenForPromptIfNeededAsync(prompt, requestCts.Token);
            _agentContext.LastScreenshot = capture is null
                ? "none"
                : $"{capture.ScreenName} {capture.Width}x{capture.Height}";
            var request = new ChatRequest
            {
                UserPrompt = prompt,
                UseLocate = true,
                Stream = false,
                ConversationHistory = [.. _conversationHistory.TakeLast(6)],
                AgentContext = _agentContext,
                AgentAutoExecuteActions = ApproveActionsCheckBox.IsChecked != true,
                AgentMaxSteps = 5,
                Screens = capture is null ? [] : [ToScreenPayload(capture)],
                Route = route,
            };

            ChatResponse response;
            var speechQueued = false;
            try
            {
                (response, speechQueued) = await RunAgentStreamAsync(request, requestCts.Token);
            }
            catch (OperationCanceledException)
            {
                Log("Agent request canceled.");
                SetStatus("Canceled.");
                return;
            }
            catch (Exception ex)
            {
                Log($"Agent stream unavailable; falling back to /chat: {ex.Message}");
                response = await _router.ChatAsync(request, requestCts.Token);
            }

            await HandleChatResponseAsync(prompt, response, capture, skipTts: speechQueued);
        }
        finally
        {
            if (_activeRequestCts == requestCts)
            {
                _activeRequestCts = null;
            }
            if (ownsCts)
            {
                requestCts.Dispose();
            }
        }
    }

    private async Task<(ScreenCaptureResult? Capture, SmallModelRouteResponse? Route)> CaptureScreenForPromptIfNeededAsync(string prompt, CancellationToken cancellationToken)
    {
        if (CanSkipScreenForObviousNoScreenCommand(prompt))
        {
            Log("Skipped screen capture: deterministic no-screen command.");
            return (null, null);
        }

        SmallModelRouteResponse? route = null;
        try
        {
            route = await _router.ClassifyRouteAsync(new SmallModelRouteRequest
            {
                UserPrompt = prompt,
                ScreenAvailable = false,
            }, cancellationToken);
        }
        catch (Exception ex)
        {
            Log($"Pre-capture route failed; capturing screen to preserve fallback behavior: {ex.Message}");
            SetStatus("Capturing screen.");
            return (await CaptureScreenAsync(hideWindow: true), null);
        }

        if (route.NeedsScreen || route.NeedsLocate || route.NeedsVision)
        {
            Log($"Capturing screen: route needs screen for {route.Intent}.");
            SetStatus("Capturing screen.");
            return (await CaptureScreenAsync(hideWindow: true), route);
        }

        Log($"Skipped screen capture: route={route.Intent}, needsScreen={route.NeedsScreen}.");
        return (null, route);
    }

    private static bool CanSkipScreenForObviousNoScreenCommand(string prompt)
    {
        var text = prompt.Trim();
        if (string.IsNullOrWhiteSpace(text))
        {
            return false;
        }

        if (Regex.IsMatch(text, @"^\s*(?:press|hit)\s+[a-z0-9+_\- ]+\s*$", RegexOptions.IgnoreCase)
            || Regex.IsMatch(text, @"^\s*hotkey\s+[a-z0-9+_\- ]+\s*$", RegexOptions.IgnoreCase)
            || Regex.IsMatch(text, @"^\s*(?:close|quit|exit)\s+(?:the\s+)?(?:(?:current|active|this|open)\s+)?tab(?:\s+(?:that(?:'s| is)?\s+)?(?:open|up|active|current|right\s+now))?\s*$", RegexOptions.IgnoreCase)
            || Regex.IsMatch(text, @"^\s*(?:backspace|delete|delete\s+(?:last\s+)?character|erase\s+(?:last\s+)?character|delete\s+(?:the\s+)?(?:text|field|input|box|search|search\s+box|search\s+field|address\s+bar|url\s+bar)|clear\s+(?:the\s+)?(?:text|field|input|box|search|search\s+box|search\s+field|address\s+bar|url\s+bar)|erase\s+(?:the\s+)?(?:text|field|input|box|search|search\s+box|search\s+field|address\s+bar|url\s+bar))\s*$", RegexOptions.IgnoreCase)
            || Regex.IsMatch(text, @"^\s*scroll\s+(?:up|down)\s*$", RegexOptions.IgnoreCase)
            || Regex.IsMatch(text, @"^\s*(?:go\s+to|open|navigate\s+to)\s+(?:https?://)?(?:www\.)?[a-z0-9.-]+\.[a-z]{2,}(?:/[\w\-./?%&=#]*)?\s*$", RegexOptions.IgnoreCase)
            || Regex.IsMatch(text, @"^\s*(?:open|launch|start)\s+(?:the\s+)?[a-z][a-z0-9 ._-]{1,40}\s*$", RegexOptions.IgnoreCase)
            || Regex.IsMatch(text, @"^\s*(?:close|quit|exit)\s+(?:the\s+)?[a-z][a-z0-9 ._-]{1,40}\s*$", RegexOptions.IgnoreCase)
            || Regex.IsMatch(text, @"^\s*(?:search|google|web\s+search)\b.+", RegexOptions.IgnoreCase)
            || Regex.IsMatch(text, @"^\s*(?:check|look\s+up|lookup|find)\b.+\bweather\b", RegexOptions.IgnoreCase)
            || Regex.IsMatch(text, @"^\s*.+\bweather\s*$", RegexOptions.IgnoreCase)
            || Regex.IsMatch(text, @"^\s*(?:wait|pause)(?:\s+(?:for\s+)?)?(?:(?:\d+(?:\.\d+)?)\s*(?:ms|milliseconds?|s|sec|secs|seconds?))?\s*$", RegexOptions.IgnoreCase))
        {
            return true;
        }

        var looksLikeTyping = Regex.IsMatch(text, @"^\s*(?:type|write|enter)\s+[""']?.+?[""']?(?:\s+(?:and|then)\s+(?:press|hit)\s+enter)?\s*$", RegexOptions.IgnoreCase);
        var hasExplicitTypingTarget = Regex.IsMatch(text, @"\b(?:in|into|on)\s+(?:the\s+)?(?:field|box|search|address|url|text|input|bar|control)\b", RegexOptions.IgnoreCase);
        return looksLikeTyping && !hasExplicitTypingTarget;
    }

    private static ScreenPayload ToScreenPayload(ScreenCaptureResult capture)
    {
        return new ScreenPayload
        {
            Label = $"cursor screen {capture.ScreenName}",
            MimeType = "image/jpeg",
            Base64 = capture.Base64,
            IsCursorScreen = true,
            ScreenNumber = 1,
            ScreenshotWidthPixels = capture.Width,
            ScreenshotHeightPixels = capture.Height,
        };
    }

    private async Task<(ChatResponse Response, bool SpeechQueued)> RunAgentStreamAsync(
        ChatRequest request,
        CancellationToken cancellationToken)
    {
        ChatResponse? finalResponse = null;
        var speechQueued = false;
        await foreach (var agentEvent in _router.RunAgentAsync(request, cancellationToken))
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
                        SetStatus(agentEvent.Message);
                        Log($"Agent: {agentEvent.Message}");
                    }
                    break;
                case "small_model_result":
                case "classified_intent":
                    if (!string.IsNullOrWhiteSpace(agentEvent.Message))
                    {
                        SetStatus(agentEvent.Message);
                        Log($"Route: {agentEvent.Message}");
                    }
                    break;
                case "observation_ready":
                    UpdateWorkingWindowContext(agentEvent);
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
                    if (!string.IsNullOrWhiteSpace(agentEvent.Message) && !IsRoutineSilentResponse(agentEvent.Message))
                    {
                        QueueTextToSpeech(agentEvent.Message);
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

    private void UpdateWorkingWindowContext(AgentEvent agentEvent)
    {
        if (agentEvent.Data.ValueKind != JsonValueKind.Object ||
            !agentEvent.Data.TryGetProperty("desktopContext", out var desktopContext) ||
            desktopContext.ValueKind != JsonValueKind.Object ||
            !desktopContext.TryGetProperty("active_window", out var activeWindow) ||
            activeWindow.ValueKind != JsonValueKind.Object)
        {
            return;
        }

        var name = TryGetJsonString(activeWindow, "name");
        var className = TryGetJsonString(activeWindow, "class_name");
        var automationId = TryGetJsonString(activeWindow, "automation_id");
        if (IsNonWorkingWindow(name, className, automationId) ||
            !activeWindow.TryGetProperty("bounds", out var bounds) ||
            bounds.ValueKind != JsonValueKind.Array ||
            bounds.GetArrayLength() < 4)
        {
            return;
        }

        var left = bounds[0].GetDouble();
        var top = bounds[1].GetDouble();
        var right = bounds[2].GetDouble();
        var bottom = bounds[3].GetDouble();
        if (right <= left || bottom <= top)
        {
            return;
        }

        _agentContext.LastWorkingWindowLeft = left;
        _agentContext.LastWorkingWindowTop = top;
        _agentContext.LastWorkingWindowRight = right;
        _agentContext.LastWorkingWindowBottom = bottom;
    }

    private static string TryGetJsonString(JsonElement element, string propertyName)
    {
        return element.TryGetProperty(propertyName, out var value) && value.ValueKind == JsonValueKind.String
            ? value.GetString() ?? ""
            : "";
    }

    private static bool IsNonWorkingWindow(string name, string className, string automationId)
    {
        var text = $"{name} {className} {automationId}".ToLowerInvariant();
        return text.Contains("winclicky")
            || text.Contains("toolbar")
            || text.Contains("debug")
            || text.Contains("shell_traywnd")
            || text.Contains("start menu")
            || text.Contains("windows input experience")
            || text.Contains("searchhost");
    }

    private async Task HandleChatResponseAsync(string prompt, ChatResponse response, ScreenCaptureResult? capture, bool skipTts)
    {
        _lastSpokenText = response.SpokenText;
        _pendingActionPlan = response.ActionPlan is { Actions.Count: > 0 } ? response.ActionPlan : null;
        UpdateRunActionButton();
        SetDebugOutput(Pretty(response));
        if (response.Point is not null && capture is not null)
        {
            PointOverlayWindow.ShowPoint(capture, response.Point.X, response.Point.Y, response.Point.Label ?? "target");
            RememberLastClickPoint(capture.Bounds.Left + response.Point.X, capture.Bounds.Top + response.Point.Y);
            Log($"Chat point: {response.Point.X:0},{response.Point.Y:0}");
        }
        else if (response.Point is not null)
        {
            RememberLastClickPoint(response.Point.X, response.Point.Y);
            Log("Chat returned a point, but no capture is available for overlay.");
        }

        Log($"Assistant: {response.SpokenText}");
        SetStatus(response.SpokenText);
        if (_pendingActionPlan is not null)
        {
            Log($"Pending action: {_pendingActionPlan.Summary}");
            if (ApproveActionsCheckBox.IsChecked == true || _pendingActionPlan.RequiresConfirmation)
            {
                Log(_pendingActionPlan.RequiresConfirmation
                    ? "This action requires confirmation; press Run to execute."
                    : "Confirm mode is enabled; press Run to execute.");
            }
            else
            {
                var executionCapture = capture;
                if (ActionPlanNeedsScreenshotConversion(_pendingActionPlan) && executionCapture is null)
                {
                    Log("Capturing screen for screenshot-coordinate action conversion.");
                    executionCapture = await CaptureScreenAsync(hideWindow: true);
                }

                var result = await ExecuteActionPlanAsync(_pendingActionPlan, executionCapture);
                Log($"Auto action: {result.Status}, executed {result.ExecutedActions} step(s).");
                _agentContext.LastActionResult = $"{result.Status}, executed {result.ExecutedActions} step(s)";
                _pendingActionPlan = null;
                UpdateRunActionButton();
            }
        }

        if (!skipTts && !string.IsNullOrWhiteSpace(_lastSpokenText) && !IsRoutineSilentResponse(_lastSpokenText))
        {
            QueueTextToSpeech(_lastSpokenText);
        }

        RecordConversationTurn(prompt: prompt, assistant: response.SpokenText);
    }

    private static bool IsRoutineSilentResponse(string spokenText)
    {
        var normalized = spokenText.Trim().TrimEnd('.').ToLowerInvariant();
        return normalized is "done" or "action complete" or "i'll scroll down" or "i'll scroll up";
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
        var visibility = hideWindow ? await HideAppWindowsForDesktopAsync() : default;
        try
        {
            _lastCapture = _captureService.CaptureCursorScreen();
            _debugWindow.SetScreenshot(LoadBitmap(_lastCapture.JpegBytes));
            Log($"Captured {_lastCapture.Width}x{_lastCapture.Height} from {_lastCapture.ScreenName}.");
            return _lastCapture;
        }
        finally
        {
            if (hideWindow)
            {
                RestoreAppWindows(visibility, activateToolbar: true);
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
        if (_isBusy)
        {
            return;
        }

        if (_servicesStopped && name != "Restart Services")
        {
            SetStatus("Services stopped. Use Debug > Restart to resume.");
            Log($"{name} skipped because services are stopped.");
            return;
        }

        SetBusy(name);
        try
        {
            await action();
        }
        catch (OperationCanceledException)
        {
            Log($"{name} canceled.");
            SetStatus("Canceled.");
        }
        catch (Exception ex)
        {
            Log($"{name} failed: {ex.Message}");
            SetDebugOutput(ex.ToString());
        }
        finally
        {
            SetReady();
        }
    }

    private void SetBusy(string action)
    {
        _isBusy = true;
        SetStatus($"{action}...");
        AskButton.IsEnabled = false;
        ListeningModeButton.IsEnabled = false;
        MuteButton.IsEnabled = true;
        ConfirmActionButton.IsEnabled = false;
        ApproveActionsCheckBox.IsEnabled = false;
        EmergencyStopButton.IsEnabled = true;
        StopButton.IsEnabled = true;
        _debugWindow.SetBusy(isBusy: true, hasPendingAction: _pendingActionPlan is { Actions.Count: > 0 });
    }

    private void SetReady()
    {
        _isBusy = false;
        SetStatus(_servicesStopped ? "Services stopped. Use Debug > Restart to resume." : "Ready");
        UpdateListeningUi();
        AskButton.IsEnabled = !_servicesStopped;
        ListeningModeButton.IsEnabled = !_servicesStopped;
        MuteButton.IsEnabled = !_servicesStopped;
        ApproveActionsCheckBox.IsEnabled = !_servicesStopped;
        EmergencyStopButton.IsEnabled = true;
        StopButton.IsEnabled = true;
        UpdateRunActionButton();
        _debugWindow.SetBusy(isBusy: false, hasPendingAction: _pendingActionPlan is { Actions.Count: > 0 });
        _debugWindow.SetServicesStopped(_servicesStopped, _pendingActionPlan is { Actions.Count: > 0 });
    }

    private void UpdateRunActionButton()
    {
        var hasPendingAction = !_servicesStopped && !_isBusy && _pendingActionPlan is { Actions.Count: > 0 };
        ConfirmActionButton.Visibility = hasPendingAction ? Visibility.Visible : Visibility.Collapsed;
        ConfirmActionButton.IsEnabled = hasPendingAction;
        _debugWindow.SetRunActionEnabled(hasPendingAction);
    }

    private void SetStatus(string status)
    {
        StatusText.Text = CompactStatus(status);
        StatusText.ToolTip = status;
        _debugWindow.SetStatus(status);
        UpdateStatusDot(status, isMicState: false);
    }

    private void SetMicState(string state)
    {
        MicStateText.Text = CompactMicState(state);
        MicStateText.ToolTip = state;
        UpdateStatusDot(state, isMicState: true);
    }

    private void UpdateStatusDot(string text, bool isMicState)
    {
        var lower = text.ToLowerInvariant();
        string hex;
        if (lower.Contains("record") || lower.Contains("rec"))
        {
            hex = "#EF4444";
        }
        else if (lower.Contains("muted") || lower.Contains("stopped") || lower.Contains("failed") || lower.Contains("error"))
        {
            hex = "#F59E0B";
        }
        else if (lower.Contains("awake") || lower.Contains("listening"))
        {
            hex = "#10B981";
        }
        else if (lower.Contains("running") || lower.Contains("thinking") || lower.Contains("transcrib") || lower.Contains("restarting") || lower.Contains("checking"))
        {
            hex = "#38BDF8";
        }
        else if (!isMicState && _hardMuted)
        {
            hex = "#F59E0B";
        }
        else
        {
            hex = "#64748B";
        }

        StatusDot.Fill = (System.Windows.Media.Brush)new System.Windows.Media.BrushConverter().ConvertFromString(hex)!;
    }

    private void SetDebugOutput(string output)
    {
        _debugWindow.SetOutput(output);
    }

    private async Task ToggleAlwaysOnModeAsync()
    {
        if (_servicesStopped)
        {
            SetStatus("Services stopped. Use Debug > Restart to resume.");
            return;
        }

        if (_listeningMode == ListeningMode.PushToTalk)
        {
            _listeningMode = ListeningMode.AlwaysOn;
            Log("Always-on STT enabled.");
            if (!_hardMuted)
            {
                StartAlwaysOnCapture();
            }
        }
        else
        {
            _listeningMode = ListeningMode.PushToTalk;
            _wakeWindowUntil = DateTimeOffset.MinValue;
            StopAlwaysOnCapture();
            Log("Always-on STT disabled.");
        }

        await Task.CompletedTask;
        UpdateListeningUi();
    }

    private async Task SetHardMutedAsync(bool muted)
    {
        _hardMuted = muted;
        if (_hardMuted)
        {
            await InterruptCurrentRunAsync("Hard mute enabled.");
            StopAlwaysOnCapture();
            Log("Hard mute enabled.");
        }
        else
        {
            Log("Hard mute disabled.");
            if (_listeningMode == ListeningMode.AlwaysOn && !_servicesStopped)
            {
                StartAlwaysOnCapture();
            }
        }

        UpdateListeningUi();
    }

    private async Task InterruptCurrentRunAsync(string reason)
    {
        _activeRequestCts?.Cancel();
        _alwaysOnSegmentCts?.Cancel();
        _queuedAlwaysOnSegment = null;
        CancelQueuedSpeech();
        _audioPlayback.Stop();
        _pendingActionPlan = null;
        UpdateRunActionButton();

        if (_microphone.IsRecording)
        {
            try
            {
                _ = await _microphone.StopAsync();
            }
            catch (Exception ex)
            {
                Log($"Stop recording failed: {ex.Message}");
            }
        }

        _alwaysOnListening.CancelCurrentSegment();

        SetStatus("Canceled.");
        UpdateListeningUi();
        Log(reason);
    }

    private void CancelQueuedSpeech()
    {
        _ttsGeneration++;
        _ttsCts.Cancel();
        _ttsCts = new CancellationTokenSource();
    }

    private async Task HandleAlwaysOnSegmentAsync(byte[] wavBytes)
    {
        if (_servicesStopped || _hardMuted || _listeningMode != ListeningMode.AlwaysOn || wavBytes.Length == 0)
        {
            return;
        }

        if (_alwaysOnSegmentCts is not null)
        {
            _queuedAlwaysOnSegment = wavBytes;
            return;
        }

        var ttsActiveAtCapture = _audioPlayback.IsRecentlyActive(TimeSpan.FromMilliseconds(750));
        using var segmentCts = new CancellationTokenSource();
        _alwaysOnSegmentCts = segmentCts;
        try
        {
            SetMicState("Transcribing");
            var transcript = await _router.TranscribeAsync(wavBytes, segmentCts.Token);
            if (string.IsNullOrWhiteSpace(transcript))
            {
                UpdateListeningUi();
                return;
            }

            _agentContext.LastTranscript = transcript;
            PromptBox.Text = transcript;
            Log($"Always-on transcript: {transcript}");

            var clickyInterruptCommand = ExtractClickyInterruptCommand(transcript);
            if (clickyInterruptCommand is not null)
            {
                if (_alwaysOnSegmentCts == segmentCts)
                {
                    _alwaysOnSegmentCts = null;
                }

                await InterruptCurrentRunAsync("Hey Clicky interrupt requested.");
                if (!string.IsNullOrWhiteSpace(clickyInterruptCommand))
                {
                    await WaitUntilReadyForInputAsync();
                    SetStatus("Command heard.");
                    await AskPromptAsync(clickyInterruptCommand, requestCts: null);
                    return;
                }

                if (_listeningMode == ListeningMode.AlwaysOn && !_servicesStopped && !_hardMuted)
                {
                    SetStatus("Listening.");
                    SetMicState("Always-on");
                }

                return;
            }

            var classification = await _router.ClassifyAlwaysOnAsync(new AlwaysOnClassifyRequest
            {
                Transcript = transcript,
                AgentRunning = _isBusy || _activeRequestCts is not null,
                WakeWindowActive = IsWakeWindowActive(),
                ActiveTaskSummary = _agentContext.ActiveTaskSummary,
                RecentAssistantResponse = _audioPlayback.IsRecentlyActive(TimeSpan.FromSeconds(4))
                    ? _lastSpokenText
                    : "",
            }, segmentCts.Token);

            var hasExplicitWake = transcript.TrimStart().StartsWith("winclicky", StringComparison.OrdinalIgnoreCase)
                || transcript.TrimStart().StartsWith("win clicky", StringComparison.OrdinalIgnoreCase);
            if (ttsActiveAtCapture
                && classification.Intent is not ("cancel" or "wake")
                && !hasExplicitWake)
            {
                Log($"Ignored possible TTS echo during playback: {transcript}");
                UpdateListeningUi();
                return;
            }

            if (classification.Intent is "cancel" or "wake" or "command" or "continuation")
            {
                _audioPlayback.Stop();
            }

            // Release the transcribe/classify slot before executing the command so rapid follow-ups
            // or voice cancels are never silently dropped while an action is running.
            if (_alwaysOnSegmentCts == segmentCts)
            {
                _alwaysOnSegmentCts = null;
            }

            await HandleAlwaysOnClassificationAsync(transcript, classification, segmentCts.Token);
        }
        catch (OperationCanceledException)
        {
            Log("Always-on segment canceled.");
        }
        catch (Exception ex)
        {
            Log($"Always-on STT failed: {ex.Message}");
        }
        finally
        {
            if (_alwaysOnSegmentCts == segmentCts)
            {
                _alwaysOnSegmentCts = null;
            }

            if (_queuedAlwaysOnSegment is { Length: > 0 } queued
                && _alwaysOnSegmentCts is null
                && _listeningMode == ListeningMode.AlwaysOn
                && !_hardMuted
                && !_servicesStopped)
            {
                _queuedAlwaysOnSegment = null;
                _ = Dispatcher.InvokeAsync(async () => await HandleAlwaysOnSegmentAsync(queued));
            }
            else if (!_isBusy && _activeRequestCts is null)
            {
                UpdateListeningUi();
            }
        }
    }

    private async Task HandleAlwaysOnClassificationAsync(
        string transcript,
        AlwaysOnClassifyResponse classification,
        CancellationToken cancellationToken)
    {
        var intent = classification.Intent.Trim().ToLowerInvariant();
        var command = string.IsNullOrWhiteSpace(classification.CleanedCommand)
            ? transcript.Trim()
            : classification.CleanedCommand.Trim();

        Log($"Always-on classification: {intent} ({classification.Confidence:0.00}) {command}");

        switch (intent)
        {
            case "ignore":
                SetStatus(string.IsNullOrWhiteSpace(classification.StatusText) ? "Listening." : classification.StatusText);
                return;
            case "wake":
                _wakeWindowUntil = DateTimeOffset.Now.AddSeconds(8);
                SetStatus("Awake.");
                SetMicState("Awake");
                return;
            case "cancel":
                await InterruptCurrentRunAsync("Voice cancel requested.");
                return;
            case "command":
            case "continuation":
                if (_isBusy || _activeRequestCts is not null)
                {
                    await WaitUntilReadyForInputAsync();
                }

                cancellationToken.ThrowIfCancellationRequested();
                SetStatus(string.IsNullOrWhiteSpace(classification.StatusText) ? "Command heard." : classification.StatusText);
                await AskPromptAsync(command, requestCts: null);
                _wakeWindowUntil = DateTimeOffset.MinValue;
                return;
            default:
                Log($"Unknown always-on intent: {classification.Intent}");
                return;
        }
    }

    private bool IsWakeWindowActive() => DateTimeOffset.Now <= _wakeWindowUntil;

    private static string? ExtractClickyInterruptCommand(string transcript)
    {
        var normalized = Regex.Replace(transcript.ToLowerInvariant(), @"[^a-z0-9]+", " ").Trim();
        normalized = Regex.Replace(normalized, @"\s+", " ");
        if (!Regex.IsMatch(normalized, @"^(?:hey|hi|okay|ok)\s+click(?:y|ie)?\b"))
        {
            return null;
        }

        var command = Regex.Replace(
            transcript,
            @"^\s*(?:hey|hi|okay|ok)\s+click(?:y|ie)?\b[\s,.:;-]*",
            "",
            RegexOptions.IgnoreCase).Trim();
        return command;
    }

    private async Task WaitUntilReadyForInputAsync()
    {
        for (var attempt = 0; attempt < 35 && (_isBusy || _activeRequestCts is not null); attempt++)
        {
            await Task.Delay(100);
        }
    }

    private void StartAlwaysOnCapture()
    {
        if (!_alwaysOnListening.IsRunning && !_microphone.IsRecording)
        {
            try
            {
                _alwaysOnListening.Start();
            }
            catch (Exception ex)
            {
                Log($"Always-on listen failed: {ex.Message}");
            }
        }
    }

    private void StopAlwaysOnCapture()
    {
        if (_alwaysOnListening.IsRunning)
        {
            _alwaysOnListening.Stop();
        }
    }

    private void UpdateListeningUi()
    {
        ListeningModeButton.Content = _listeningMode == ListeningMode.AlwaysOn ? "AO" : "PTT";
        MuteButton.Content = _hardMuted ? "Unm" : "M";
        ListeningModeButton.Style = (Style)FindResource(_listeningMode == ListeningMode.AlwaysOn ? "ActiveToolButtonStyle" : "ToolButtonStyle");
        MuteButton.Style = (Style)FindResource(_hardMuted ? "DangerButtonStyle" : "ToolButtonStyle");
        ListeningModeButton.ToolTip = _listeningMode == ListeningMode.AlwaysOn
            ? "Switch to push-to-talk mode"
            : "Toggle always-on listening (F9)";
        MuteButton.ToolTip = _hardMuted ? "Unmute microphone" : "Hard mute microphone";

        if (_servicesStopped)
        {
            SetMicState("Services stopped");
        }
        else if (_hardMuted)
        {
            SetMicState("Muted");
        }
        else if (_microphone.IsRecording)
        {
            SetMicState("Listening");
        }
        else if (_listeningMode == ListeningMode.AlwaysOn)
        {
            SetMicState(IsWakeWindowActive() ? "Awake" : "Always-on");
        }
        else
        {
            SetMicState("F8 ready");
        }
    }

    private static string CompactMicState(string state)
    {
        var normalized = state.Trim().ToLowerInvariant();
        return normalized switch
        {
            "f8 ready" => "F8",
            "f8 unavailable" => "No F8",
            "always-on" => "AO",
            "hearing speech" => "Hear",
            "transcribing" => "STT",
            "listening" => "Mic",
            "awake" => "Awake",
            "muted" => "Muted",
            "stopped" => "Stop",
            "services stopped" => "Off",
            _ => state.Length <= 8 ? state : state[..8],
        };
    }

    private static string CompactStatus(string status)
    {
        var normalized = status.Trim().ToLowerInvariant();
        if (string.IsNullOrWhiteSpace(status))
        {
            return "";
        }

        if (normalized == "ready")
        {
            return "Ready";
        }

        if (normalized.Contains("services stopped"))
        {
            return "Offline";
        }

        if (normalized.Contains("recording"))
        {
            return "Rec";
        }

        if (normalized.Contains("transcrib"))
        {
            return "STT";
        }

        if (normalized.Contains("cancel"))
        {
            return "Cancel";
        }

        if (normalized.Contains("classif"))
        {
            return "Route";
        }

        if (normalized.Contains("captur"))
        {
            return "Shot";
        }

        if (normalized.Contains("finding") || normalized.Contains("checking") || normalized.Contains("running"))
        {
            return "Run";
        }

        if (normalized.Contains("awake"))
        {
            return "Awake";
        }

        if (normalized.Contains("command"))
        {
            return "Cmd";
        }

        return status.Length <= 10 ? status : "Busy";
    }

    private static bool ActionPlanNeedsScreenshotConversion(ActionPlan plan)
    {
        return string.Equals(plan.CoordinateSpace, "screenshot", StringComparison.OrdinalIgnoreCase)
            && plan.Actions.Any(action =>
                action.X.HasValue
                || action.Y.HasValue
                || action.StartX.HasValue
                || action.StartY.HasValue
                || action.EndX.HasValue
                || action.EndY.HasValue);
    }

    private static ActionPlan ConvertActionPlanToScreenCoordinates(ActionPlan plan, ScreenCaptureResult? capture)
    {
        if (!string.Equals(plan.CoordinateSpace, "screenshot", StringComparison.OrdinalIgnoreCase))
        {
            return plan;
        }

        if (capture is null)
        {
            if (ActionPlanNeedsScreenshotConversion(plan))
            {
                throw new InvalidOperationException("A screenshot-coordinate action needs a capture before execution.");
            }

            return new ActionPlan
            {
                Summary = plan.Summary,
                RequiresConfirmation = plan.RequiresConfirmation,
                CoordinateSpace = "screen",
                Refusal = plan.Refusal,
                Source = plan.Source,
                Actions = [.. plan.Actions],
            };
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

    private async Task<RunActionResponse> ExecuteActionPlanAsync(ActionPlan plan, ScreenCaptureResult? capture)
    {
        var screenPlan = ConvertActionPlanToScreenCoordinates(plan, capture);
        var visibility = await HideAppWindowsForDesktopAsync();
        try
        {
            var result = await _router.RunActionAsync(screenPlan);
            if (result.Status.Equals("ok", StringComparison.OrdinalIgnoreCase))
            {
                RememberClickFromActionPlan(screenPlan);
            }

            return result;
        }
        finally
        {
            RestoreAppWindows(visibility, activateToolbar: false);
        }
    }

    private void RememberClickFromActionPlan(ActionPlan plan)
    {
        foreach (var action in plan.Actions)
        {
            if ((action.Type == "click" || action.Type == "double_click") &&
                action.X.HasValue &&
                action.Y.HasValue)
            {
                RememberLastClickPoint(action.X.Value, action.Y.Value);
            }
        }
    }

    private void RememberLastClickPoint(double x, double y)
    {
        _agentContext.LastClickX = x;
        _agentContext.LastClickY = y;
    }

    private async Task<(bool ToolbarVisible, bool DebugVisible)> HideAppWindowsForDesktopAsync()
    {
        var toolbarVisible = IsVisible;
        var debugVisible = _debugWindow.IsVisible;

        if (toolbarVisible)
        {
            Hide();
        }

        if (debugVisible)
        {
            _debugWindow.Hide();
        }

        await WaitForDesktopToPresentAsync();
        return (toolbarVisible, debugVisible);
    }

    private void RestoreAppWindows((bool ToolbarVisible, bool DebugVisible) visibility, bool activateToolbar)
    {
        if (visibility.DebugVisible)
        {
            _debugWindow.ShowActivated = activateToolbar;
            _debugWindow.Show();
        }

        if (visibility.ToolbarVisible)
        {
            if (activateToolbar)
            {
                RestoreToForeground();
            }
            else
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

    private static async Task<string> StopServicesAsync()
    {
        var root = ResolveRepositoryRoot();
        var stopScript = Path.Combine(root, "scripts", "windows", "stop-all.ps1");
        var command = $"& '{stopScript}'";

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
            ?? throw new InvalidOperationException("Failed to start PowerShell stop process.");
        var stdoutTask = process.StandardOutput.ReadToEndAsync();
        var stderrTask = process.StandardError.ReadToEndAsync();
        await process.WaitForExitAsync();

        await Task.WhenAny(Task.WhenAll(stdoutTask, stderrTask), Task.Delay(500));
        var stdout = stdoutTask.IsCompletedSuccessfully ? stdoutTask.Result : string.Empty;
        var stderr = stderrTask.IsCompletedSuccessfully ? stderrTask.Result : string.Empty;
        if (process.ExitCode != 0)
        {
            throw new InvalidOperationException($"Stop script failed with exit code {process.ExitCode}: {stderr}");
        }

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
        Topmost = true;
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
        _debugWindow.AppendLog(message);
    }

    private string Pretty<T>(T value) => JsonSerializer.Serialize(value, _jsonOptions);

    private static partial class NativeMethods
    {
        [DllImport("dwmapi.dll")]
        internal static extern int DwmFlush();
    }
}
