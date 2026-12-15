$ErrorActionPreference = "Stop"

$body = @{
    userPrompt = "click the Queue Prompt button"
    screenAvailable = $true
    activeWindow = "ComfyUI - Google Chrome"
} | ConvertTo-Json -Depth 5

Invoke-RestMethod `
    -Uri "http://127.0.0.1:8787/small-model/route" `
    -Method Post `
    -ContentType "application/json" `
    -Body $body |
    ConvertTo-Json -Depth 8
