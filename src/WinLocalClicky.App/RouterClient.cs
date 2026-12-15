using System.IO;
using System.Net.Http;
using System.Net.Http.Headers;
using System.Net.Http.Json;
using System.Runtime.CompilerServices;
using System.Text;
using System.Text.Json;

namespace WinLocalClicky.App;

public sealed class RouterClient
{
    private readonly HttpClient _http;
    private readonly JsonSerializerOptions _jsonOptions = new(JsonSerializerDefaults.Web);

    public RouterClient(string baseUrl)
    {
        _http = new HttpClient
        {
            BaseAddress = new Uri(baseUrl),
            Timeout = TimeSpan.FromMinutes(5),
        };
    }

    public async Task<JsonElement> GetHealthAsync()
    {
        using var response = await _http.GetAsync("/health");
        response.EnsureSuccessStatusCode();
        await using var stream = await response.Content.ReadAsStreamAsync();
        return await JsonSerializer.DeserializeAsync<JsonElement>(stream, _jsonOptions);
    }

    public async Task<LocateResponse> LocateAsync(LocateRequest request)
    {
        using var response = await _http.PostAsJsonAsync("/locate", request, _jsonOptions);
        response.EnsureSuccessStatusCode();
        return await response.Content.ReadFromJsonAsync<LocateResponse>(_jsonOptions)
            ?? throw new InvalidOperationException("Router returned an empty locate response.");
    }

    public async Task<ChatResponse> ChatAsync(ChatRequest request, CancellationToken cancellationToken = default)
    {
        using var response = await _http.PostAsJsonAsync("/chat", request, _jsonOptions, cancellationToken);
        response.EnsureSuccessStatusCode();
        return await response.Content.ReadFromJsonAsync<ChatResponse>(_jsonOptions, cancellationToken)
            ?? throw new InvalidOperationException("Router returned an empty chat response.");
    }

    public async IAsyncEnumerable<AgentEvent> RunAgentAsync(
        ChatRequest request,
        [EnumeratorCancellation] CancellationToken cancellationToken = default)
    {
        using var message = new HttpRequestMessage(HttpMethod.Post, "/agent/run")
        {
            Content = JsonContent.Create(request, options: _jsonOptions),
        };

        using var response = await _http.SendAsync(
            message,
            HttpCompletionOption.ResponseHeadersRead,
            cancellationToken);
        response.EnsureSuccessStatusCode();

        await using var stream = await response.Content.ReadAsStreamAsync(cancellationToken);
        using var reader = new StreamReader(stream);
        var data = new StringBuilder();

        while (!cancellationToken.IsCancellationRequested)
        {
            var line = await reader.ReadLineAsync(cancellationToken);
            if (line is null)
            {
                break;
            }

            if (line.Length == 0)
            {
                if (data.Length > 0)
                {
                    var payload = data.ToString();
                    data.Clear();
                    var agentEvent = JsonSerializer.Deserialize<AgentEvent>(payload, _jsonOptions);
                    if (agentEvent is not null)
                    {
                        yield return agentEvent;
                    }
                }
                continue;
            }

            if (line.StartsWith("data:", StringComparison.OrdinalIgnoreCase))
            {
                if (data.Length > 0)
                {
                    data.Append('\n');
                }
                data.Append(line["data:".Length..].TrimStart());
            }
        }
    }

    public async Task<byte[]> TextToSpeechAsync(TtsRequest request, CancellationToken cancellationToken = default)
    {
        using var response = await _http.PostAsJsonAsync("/tts", request, _jsonOptions, cancellationToken);
        response.EnsureSuccessStatusCode();
        return await response.Content.ReadAsByteArrayAsync(cancellationToken);
    }

    public async Task<RunActionResponse> RunActionAsync(ActionPlan plan, CancellationToken cancellationToken = default)
    {
        using var response = await _http.PostAsJsonAsync("/run-action", new RunActionRequest { Plan = plan }, _jsonOptions, cancellationToken);
        response.EnsureSuccessStatusCode();
        return await response.Content.ReadFromJsonAsync<RunActionResponse>(_jsonOptions, cancellationToken)
            ?? throw new InvalidOperationException("Router returned an empty run-action response.");
    }

    public async Task<string> TranscribeAsync(byte[] wavBytes, CancellationToken cancellationToken = default)
    {
        using var content = new MultipartFormDataContent();
        using var audio = new ByteArrayContent(wavBytes);
        audio.Headers.ContentType = new MediaTypeHeaderValue("audio/wav");
        content.Add(audio, "file", "speech.wav");
        content.Add(new StringContent("en"), "language");

        using var response = await _http.PostAsync("/transcribe", content, cancellationToken);
        response.EnsureSuccessStatusCode();
        var payload = await response.Content.ReadFromJsonAsync<TranscribeResponse>(_jsonOptions, cancellationToken);
        return payload?.Text?.Trim() ?? "";
    }

    public async Task<SmallModelRouteResponse> ClassifyRouteAsync(
        SmallModelRouteRequest request,
        CancellationToken cancellationToken = default)
    {
        using var response = await _http.PostAsJsonAsync("/small-model/route", request, _jsonOptions, cancellationToken);
        response.EnsureSuccessStatusCode();
        return await response.Content.ReadFromJsonAsync<SmallModelRouteResponse>(_jsonOptions, cancellationToken)
            ?? throw new InvalidOperationException("Router returned an empty route classification response.");
    }

    public async Task<AlwaysOnClassifyResponse> ClassifyAlwaysOnAsync(
        AlwaysOnClassifyRequest request,
        CancellationToken cancellationToken = default)
    {
        using var response = await _http.PostAsJsonAsync("/small-model/always-on", request, _jsonOptions, cancellationToken);
        response.EnsureSuccessStatusCode();
        return await response.Content.ReadFromJsonAsync<AlwaysOnClassifyResponse>(_jsonOptions, cancellationToken)
            ?? throw new InvalidOperationException("Router returned an empty always-on classification response.");
    }
}
