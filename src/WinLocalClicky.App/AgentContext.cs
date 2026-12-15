using System.Text.Json.Serialization;

namespace WinLocalClicky.App;

public sealed class AgentContext
{
    [JsonPropertyName("activeTaskSummary")]
    public string ActiveTaskSummary { get; set; } = "";

    [JsonPropertyName("lastTranscript")]
    public string LastTranscript { get; set; } = "";

    [JsonPropertyName("lastScreenshot")]
    public string LastScreenshot { get; set; } = "";

    [JsonPropertyName("lastActionResult")]
    public string LastActionResult { get; set; } = "";

    [JsonPropertyName("lastShellResult")]
    public string LastShellResult { get; set; } = "";

    [JsonPropertyName("lastClickX")]
    public double? LastClickX { get; set; }

    [JsonPropertyName("lastClickY")]
    public double? LastClickY { get; set; }

    [JsonPropertyName("lastWorkingWindowLeft")]
    public double? LastWorkingWindowLeft { get; set; }

    [JsonPropertyName("lastWorkingWindowTop")]
    public double? LastWorkingWindowTop { get; set; }

    [JsonPropertyName("lastWorkingWindowRight")]
    public double? LastWorkingWindowRight { get; set; }

    [JsonPropertyName("lastWorkingWindowBottom")]
    public double? LastWorkingWindowBottom { get; set; }
}
