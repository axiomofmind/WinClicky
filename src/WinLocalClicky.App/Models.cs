using System.Text.Json;
using System.Text.Json.Serialization;
using System.Windows;

namespace WinLocalClicky.App;

public sealed class PointResult
{
    [JsonPropertyName("x")]
    public double X { get; set; }

    [JsonPropertyName("y")]
    public double Y { get; set; }

    [JsonPropertyName("label")]
    public string? Label { get; set; }
}

public sealed class BoxResult
{
    [JsonPropertyName("x1")]
    public double X1 { get; set; }

    [JsonPropertyName("y1")]
    public double Y1 { get; set; }

    [JsonPropertyName("x2")]
    public double X2 { get; set; }

    [JsonPropertyName("y2")]
    public double Y2 { get; set; }

    [JsonPropertyName("label")]
    public string? Label { get; set; }
}

public sealed class LocateRequest
{
    [JsonPropertyName("target")]
    public string Target { get; set; } = "";

    [JsonPropertyName("image_base64")]
    public string ImageBase64 { get; set; } = "";

    [JsonPropertyName("mode")]
    public string Mode { get; set; } = "gui_point";

    [JsonPropertyName("mime_type")]
    public string MimeType { get; set; } = "image/jpeg";
}

public sealed class LocateResponse
{
    [JsonPropertyName("target")]
    public string Target { get; set; } = "";

    [JsonPropertyName("mode")]
    public string Mode { get; set; } = "";

    [JsonPropertyName("points")]
    public List<PointResult> Points { get; set; } = [];

    [JsonPropertyName("boxes")]
    public List<BoxResult> Boxes { get; set; } = [];

    [JsonPropertyName("raw_answer")]
    public string RawAnswer { get; set; } = "";

    [JsonPropertyName("elapsed_seconds")]
    public double? ElapsedSeconds { get; set; }
}

public sealed class TtsRequest
{
    [JsonPropertyName("text")]
    public string Text { get; set; } = "";

    [JsonPropertyName("voice")]
    public string? Voice { get; set; }

    [JsonPropertyName("speed")]
    public double? Speed { get; set; }

    [JsonPropertyName("lang")]
    public string Lang { get; set; } = "en-us";
}

public sealed class TranscribeResponse
{
    [JsonPropertyName("text")]
    public string Text { get; set; } = "";
}

public sealed class AlwaysOnClassifyRequest
{
    [JsonPropertyName("transcript")]
    public string Transcript { get; set; } = "";

    [JsonPropertyName("agentRunning")]
    public bool AgentRunning { get; set; }

    [JsonPropertyName("wakeWindowActive")]
    public bool WakeWindowActive { get; set; }

    [JsonPropertyName("activeTaskSummary")]
    public string ActiveTaskSummary { get; set; } = "";

    [JsonPropertyName("recentAssistantResponse")]
    public string RecentAssistantResponse { get; set; } = "";
}

public sealed class AlwaysOnClassifyResponse
{
    [JsonPropertyName("intent")]
    public string Intent { get; set; } = "ignore";

    [JsonPropertyName("cleanedCommand")]
    public string CleanedCommand { get; set; } = "";

    [JsonPropertyName("confidence")]
    public double Confidence { get; set; }

    [JsonPropertyName("statusText")]
    public string StatusText { get; set; } = "";

    [JsonPropertyName("rawModelText")]
    public string RawModelText { get; set; } = "";
}

public sealed class SmallModelRouteRequest
{
    [JsonPropertyName("userPrompt")]
    public string UserPrompt { get; set; } = "";

    [JsonPropertyName("screenAvailable")]
    public bool ScreenAvailable { get; set; }

    [JsonPropertyName("activeWindow")]
    public string ActiveWindow { get; set; } = "";
}

public sealed class SmallModelRouteResponse
{
    [JsonPropertyName("intent")]
    public string Intent { get; set; } = "clarification_needed";

    [JsonPropertyName("cleanedUserRequest")]
    public string CleanedUserRequest { get; set; } = "";

    [JsonPropertyName("needsScreen")]
    public bool NeedsScreen { get; set; }

    [JsonPropertyName("needsLocate")]
    public bool NeedsLocate { get; set; }

    [JsonPropertyName("needsUia")]
    public bool NeedsUia { get; set; }

    [JsonPropertyName("needsVision")]
    public bool NeedsVision { get; set; }

    [JsonPropertyName("target")]
    public string Target { get; set; } = "";

    [JsonPropertyName("typedText")]
    public string TypedText { get; set; } = "";

    [JsonPropertyName("key")]
    public string Key { get; set; } = "";

    [JsonPropertyName("confidence")]
    public double Confidence { get; set; }

    [JsonPropertyName("statusText")]
    public string StatusText { get; set; } = "";

    [JsonPropertyName("rawModelText")]
    public string RawModelText { get; set; } = "";
}

public sealed class ScreenPayload
{
    [JsonPropertyName("label")]
    public string Label { get; set; } = "";

    [JsonPropertyName("mimeType")]
    public string MimeType { get; set; } = "image/jpeg";

    [JsonPropertyName("base64")]
    public string Base64 { get; set; } = "";

    [JsonPropertyName("isCursorScreen")]
    public bool IsCursorScreen { get; set; }

    [JsonPropertyName("screenNumber")]
    public int ScreenNumber { get; set; } = 1;

    [JsonPropertyName("screenshotWidthPixels")]
    public int ScreenshotWidthPixels { get; set; }

    [JsonPropertyName("screenshotHeightPixels")]
    public int ScreenshotHeightPixels { get; set; }
}

public sealed class ConversationTurn
{
    [JsonPropertyName("user")]
    public string User { get; set; } = "";

    [JsonPropertyName("assistant")]
    public string Assistant { get; set; } = "";
}

public sealed class ChatRequest
{
    [JsonPropertyName("userPrompt")]
    public string UserPrompt { get; set; } = "";

    [JsonPropertyName("useLocate")]
    public bool UseLocate { get; set; } = true;

    [JsonPropertyName("stream")]
    public bool Stream { get; set; }

    [JsonPropertyName("screens")]
    public List<ScreenPayload> Screens { get; set; } = [];

    [JsonPropertyName("conversationHistory")]
    public List<ConversationTurn> ConversationHistory { get; set; } = [];

    [JsonPropertyName("agentContext")]
    public AgentContext AgentContext { get; set; } = new();

    [JsonPropertyName("agentAutoExecuteActions")]
    public bool AgentAutoExecuteActions { get; set; }

    [JsonPropertyName("agentMaxSteps")]
    public int AgentMaxSteps { get; set; } = 5;

    [JsonPropertyName("route")]
    public SmallModelRouteResponse? Route { get; set; }
}

public sealed class ChatResponse
{
    [JsonPropertyName("text")]
    public string Text { get; set; } = "";

    [JsonPropertyName("spoken_text")]
    public string SpokenText { get; set; } = "";

    [JsonPropertyName("point")]
    public PointResult? Point { get; set; }

    [JsonPropertyName("locate")]
    public LocateResponse? Locate { get; set; }

    [JsonPropertyName("vision")]
    public VisionResponse? Vision { get; set; }

    [JsonPropertyName("actionPlan")]
    public ActionPlan? ActionPlan { get; set; }

    [JsonPropertyName("raw_model_text")]
    public string RawModelText { get; set; } = "";
}

public sealed class AgentEvent
{
    [JsonPropertyName("type")]
    public string Type { get; set; } = "";

    [JsonPropertyName("sessionId")]
    public string SessionId { get; set; } = "";

    [JsonPropertyName("message")]
    public string Message { get; set; } = "";

    [JsonPropertyName("data")]
    public JsonElement Data { get; set; }
}

public sealed class VisionResponse
{
    [JsonPropertyName("summary")]
    public string Summary { get; set; } = "";

    [JsonPropertyName("model")]
    public string Model { get; set; } = "";

    [JsonPropertyName("elapsed_seconds")]
    public double? ElapsedSeconds { get; set; }
}

public sealed class ActionStep
{
    [JsonPropertyName("type")]
    public string Type { get; set; } = "";

    [JsonPropertyName("x")]
    public double? X { get; set; }

    [JsonPropertyName("y")]
    public double? Y { get; set; }

    [JsonPropertyName("startX")]
    public double? StartX { get; set; }

    [JsonPropertyName("startY")]
    public double? StartY { get; set; }

    [JsonPropertyName("endX")]
    public double? EndX { get; set; }

    [JsonPropertyName("endY")]
    public double? EndY { get; set; }

    [JsonPropertyName("deltaX")]
    public double? DeltaX { get; set; }

    [JsonPropertyName("deltaY")]
    public double? DeltaY { get; set; }

    [JsonPropertyName("button")]
    public string Button { get; set; } = "left";

    [JsonPropertyName("text")]
    public string? Text { get; set; }

    [JsonPropertyName("key")]
    public string? Key { get; set; }

    [JsonPropertyName("keys")]
    public List<string> Keys { get; set; } = [];

    [JsonPropertyName("amount")]
    public int? Amount { get; set; }

    [JsonPropertyName("durationMs")]
    public int? DurationMs { get; set; }

    [JsonPropertyName("label")]
    public string? Label { get; set; }
}

public sealed class ActionPlan
{
    [JsonPropertyName("summary")]
    public string Summary { get; set; } = "";

    [JsonPropertyName("actions")]
    public List<ActionStep> Actions { get; set; } = [];

    [JsonPropertyName("requiresConfirmation")]
    public bool RequiresConfirmation { get; set; } = true;

    [JsonPropertyName("coordinateSpace")]
    public string CoordinateSpace { get; set; } = "screenshot";

    [JsonPropertyName("refusal")]
    public string? Refusal { get; set; }

    [JsonPropertyName("source")]
    public string Source { get; set; } = "";
}

public sealed class RunActionRequest
{
    [JsonPropertyName("plan")]
    public ActionPlan Plan { get; set; } = new();
}

public sealed class RunActionResponse
{
    [JsonPropertyName("status")]
    public string Status { get; set; } = "";

    [JsonPropertyName("message")]
    public string Message { get; set; } = "";

    [JsonPropertyName("executedActions")]
    public int ExecutedActions { get; set; }
}

public sealed record ScreenCaptureResult(
    byte[] JpegBytes,
    string Base64,
    string ScreenName,
    int Width,
    int Height,
    Rect Bounds);
