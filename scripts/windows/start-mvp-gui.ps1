$ErrorActionPreference = "Stop"

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

$RouterUrl = "http://127.0.0.1:8787"
$Root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$Tmp = Join-Path $Root "local-router\tmp"
New-Item -ItemType Directory -Force -Path $Tmp | Out-Null

$script:LastCapture = $null
$script:LastSpokenText = ""
$script:ActivePointOverlay = $null

function Write-Log {
    param([string]$Message)
    $timestamp = Get-Date -Format "HH:mm:ss"
    $script:LogBox.AppendText("[$timestamp] $Message`r`n")
}

function Capture-CursorScreen {
    $cursor = [System.Windows.Forms.Cursor]::Position
    $screen = [System.Windows.Forms.Screen]::FromPoint($cursor)
    $bounds = $screen.Bounds
    $bitmap = New-Object System.Drawing.Bitmap($bounds.Width, $bounds.Height)
    $graphics = [System.Drawing.Graphics]::FromImage($bitmap)
    $graphics.CopyFromScreen($bounds.Left, $bounds.Top, 0, 0, $bounds.Size)
    $graphics.Dispose()

    $path = Join-Path $Tmp "mvp-screenshot.jpg"
    $bitmap.Save($path, [System.Drawing.Imaging.ImageFormat]::Jpeg)
    $bytes = [System.IO.File]::ReadAllBytes($path)
    $base64 = [Convert]::ToBase64String($bytes)

    if ($script:Preview.Image) {
        $script:Preview.Image.Dispose()
    }
    $previewStream = New-Object System.IO.MemoryStream(,$bytes)
    $script:Preview.Image = [System.Drawing.Image]::FromStream($previewStream)

    $script:LastCapture = [pscustomobject]@{
        Path = $path
        Base64 = $base64
        Bounds = $bounds
        Width = $bounds.Width
        Height = $bounds.Height
        ScreenName = $screen.DeviceName
    }

    Write-Log "Captured $($bounds.Width)x$($bounds.Height) from $($screen.DeviceName)."
}

function Show-PointOverlay {
    param(
        [double]$X,
        [double]$Y,
        [string]$Label
    )

    if (-not $script:LastCapture) {
        return
    }

    $bounds = $script:LastCapture.Bounds
    $screenX = [int]($bounds.Left + ($X / $script:LastCapture.Width) * $bounds.Width)
    $screenY = [int]($bounds.Top + ($Y / $script:LastCapture.Height) * $bounds.Height)

    if ($script:ActivePointOverlay -and -not $script:ActivePointOverlay.IsDisposed) {
        $script:ActivePointOverlay.Close()
        $script:ActivePointOverlay.Dispose()
        $script:ActivePointOverlay = $null
    }

    $overlay = New-Object System.Windows.Forms.Form
    $overlay.FormBorderStyle = [System.Windows.Forms.FormBorderStyle]::None
    $overlay.StartPosition = [System.Windows.Forms.FormStartPosition]::Manual
    $overlay.ShowInTaskbar = $false
    $overlay.TopMost = $true
    $overlay.BackColor = [System.Drawing.Color]::Magenta
    $overlay.TransparencyKey = [System.Drawing.Color]::Magenta
    $overlay.Width = 260
    $overlay.Height = 120
    $overlay.Left = $screenX - 50
    $overlay.Top = $screenY - 50

    $paintHandler = {
        param($sender, $eventArgs)
        $g = $eventArgs.Graphics
        $g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
        $pen = New-Object System.Drawing.Pen([System.Drawing.Color]::DeepSkyBlue, 5)
        $brush = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(210, 16, 24, 32))
        $textBrush = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::White)
        $font = New-Object System.Drawing.Font("Segoe UI", 10, [System.Drawing.FontStyle]::Bold)
        $g.DrawEllipse($pen, 38, 38, 24, 24)
        if ($Label) {
            $g.FillRectangle($brush, 70, 32, 175, 34)
            $g.DrawString($Label, $font, $textBrush, 78, 40)
        }
        $pen.Dispose()
        $brush.Dispose()
        $textBrush.Dispose()
        $font.Dispose()
    }.GetNewClosure()
    $overlay.Add_Paint($paintHandler)

    $timer = New-Object System.Windows.Forms.Timer
    $timer.Interval = 4500
    $tickHandler = {
        param($sender, $eventArgs)
        $sender.Stop()
        $sender.Dispose()
        if ($overlay -and -not $overlay.IsDisposed) {
            $overlay.Close()
            $overlay.Dispose()
        }
        if ($script:ActivePointOverlay -eq $overlay) {
            $script:ActivePointOverlay = $null
        }
    }.GetNewClosure()
    $timer.Add_Tick($tickHandler)
    $timer.Start()
    $script:ActivePointOverlay = $overlay
    $overlay.Show()
}

function Invoke-RouterJson {
    param(
        [string]$Path,
        [hashtable]$Body
    )
    $json = $Body | ConvertTo-Json -Depth 12
    Invoke-RestMethod -Uri "$RouterUrl$Path" -Method Post -ContentType "application/json" -Body $json
}

function Ensure-Capture {
    if (-not $script:LastCapture) {
        Capture-CursorScreen
    }
}

function Invoke-LocateOnly {
    Ensure-Capture
    $target = $script:PromptBox.Text.Trim()
    if (-not $target) {
        Write-Log "Enter a target first."
        return
    }

    Write-Log "Calling /locate for: $target"
    try {
        $result = Invoke-RouterJson -Path "/locate" -Body @{
            target = $target
            image_base64 = $script:LastCapture.Base64
            mode = "gui_point"
            mime_type = "image/jpeg"
        }
        $script:OutputBox.Text = ($result | ConvertTo-Json -Depth 8)
        if ($result.points -and $result.points.Count -gt 0) {
            $point = $result.points[0]
            Show-PointOverlay -X $point.x -Y $point.y -Label $target
            Write-Log "Locate point: $([int]$point.x),$([int]$point.y)"
        } else {
            Write-Log "Locate3b returned no point."
        }
    } catch {
        Write-Log "Locate failed: $($_.Exception.Message)"
    }
}

function Invoke-Chat {
    Ensure-Capture
    $prompt = $script:PromptBox.Text.Trim()
    if (-not $prompt) {
        Write-Log "Enter a prompt first."
        return
    }

    Write-Log "Calling /chat for: $prompt"
    try {
        $body = @{
            userPrompt = $prompt
            useLocate = $true
            stream = $false
            screens = @(
                @{
                    label = "cursor screen $($script:LastCapture.ScreenName)"
                    mimeType = "image/jpeg"
                    base64 = $script:LastCapture.Base64
                    isCursorScreen = $true
                    screenNumber = 1
                    screenshotWidthPixels = $script:LastCapture.Width
                    screenshotHeightPixels = $script:LastCapture.Height
                }
            )
        }
        $result = Invoke-RouterJson -Path "/chat" -Body $body
        $script:LastSpokenText = [string]$result.spoken_text
        $script:OutputBox.Text = ($result | ConvertTo-Json -Depth 10)
        if ($result.point) {
            $label = "target"
            if ($result.point.label) {
                $label = [string]$result.point.label
            }
            Show-PointOverlay -X $result.point.x -Y $result.point.y -Label $label
            Write-Log "Chat point: $([int]$result.point.x),$([int]$result.point.y)"
        }
        Write-Log "Assistant: $($result.spoken_text)"
    } catch {
        Write-Log "Chat failed: $($_.Exception.Message)"
    }
}

function Invoke-SpeakLast {
    if (-not $script:LastSpokenText) {
        Write-Log "No assistant text to speak yet."
        return
    }

    $output = Join-Path $Tmp "mvp-tts.wav"
    $body = @{
        text = $script:LastSpokenText
        voice = "af_sarah"
        speed = 1.0
        lang = "en-us"
    } | ConvertTo-Json

    try {
        Invoke-WebRequest -Uri "$RouterUrl/tts" -Method Post -ContentType "application/json" -Body $body -OutFile $output | Out-Null
        $player = New-Object System.Media.SoundPlayer($output)
        $player.Play()
        Write-Log "Playing TTS WAV."
    } catch {
        Write-Log "TTS failed: $($_.Exception.Message)"
    }
}

function Invoke-Health {
    try {
        $health = Invoke-RestMethod -Uri "$RouterUrl/health" -Method Get
        $script:OutputBox.Text = ($health | ConvertTo-Json -Depth 8)
        Write-Log "Health checked."
    } catch {
        Write-Log "Health failed: $($_.Exception.Message)"
    }
}

$form = New-Object System.Windows.Forms.Form
$form.Text = "WinClicky MVP"
$form.Width = 1180
$form.Height = 760
$form.StartPosition = [System.Windows.Forms.FormStartPosition]::CenterScreen

$script:PromptBox = New-Object System.Windows.Forms.TextBox
$script:PromptBox.Left = 12
$script:PromptBox.Top = 12
$script:PromptBox.Width = 760
$script:PromptBox.Height = 30
$script:PromptBox.Font = New-Object System.Drawing.Font("Segoe UI", 11)
$script:PromptBox.Text = "Find the Queue Prompt button"
$form.Controls.Add($script:PromptBox)

$captureButton = New-Object System.Windows.Forms.Button
$captureButton.Text = "Capture"
$captureButton.Left = 785
$captureButton.Top = 10
$captureButton.Width = 86
$captureButton.Add_Click({ Capture-CursorScreen })
$form.Controls.Add($captureButton)

$locateButton = New-Object System.Windows.Forms.Button
$locateButton.Text = "Locate"
$locateButton.Left = 878
$locateButton.Top = 10
$locateButton.Width = 86
$locateButton.Add_Click({ Invoke-LocateOnly })
$form.Controls.Add($locateButton)

$chatButton = New-Object System.Windows.Forms.Button
$chatButton.Text = "Ask"
$chatButton.Left = 971
$chatButton.Top = 10
$chatButton.Width = 86
$chatButton.Add_Click({ Invoke-Chat })
$form.Controls.Add($chatButton)

$speakButton = New-Object System.Windows.Forms.Button
$speakButton.Text = "Speak"
$speakButton.Left = 1064
$speakButton.Top = 10
$speakButton.Width = 86
$speakButton.Add_Click({ Invoke-SpeakLast })
$form.Controls.Add($speakButton)

$healthButton = New-Object System.Windows.Forms.Button
$healthButton.Text = "Health"
$healthButton.Left = 12
$healthButton.Top = 50
$healthButton.Width = 86
$healthButton.Add_Click({ Invoke-Health })
$form.Controls.Add($healthButton)

$script:Preview = New-Object System.Windows.Forms.PictureBox
$script:Preview.Left = 12
$script:Preview.Top = 88
$script:Preview.Width = 650
$script:Preview.Height = 520
$script:Preview.BorderStyle = [System.Windows.Forms.BorderStyle]::FixedSingle
$script:Preview.SizeMode = [System.Windows.Forms.PictureBoxSizeMode]::Zoom
$form.Controls.Add($script:Preview)

$script:OutputBox = New-Object System.Windows.Forms.TextBox
$script:OutputBox.Left = 675
$script:OutputBox.Top = 88
$script:OutputBox.Width = 475
$script:OutputBox.Height = 520
$script:OutputBox.Multiline = $true
$script:OutputBox.ScrollBars = [System.Windows.Forms.ScrollBars]::Both
$script:OutputBox.Font = New-Object System.Drawing.Font("Consolas", 9)
$form.Controls.Add($script:OutputBox)

$script:LogBox = New-Object System.Windows.Forms.TextBox
$script:LogBox.Left = 12
$script:LogBox.Top = 620
$script:LogBox.Width = 1138
$script:LogBox.Height = 85
$script:LogBox.Multiline = $true
$script:LogBox.ScrollBars = [System.Windows.Forms.ScrollBars]::Vertical
$script:LogBox.Font = New-Object System.Drawing.Font("Consolas", 9)
$form.Controls.Add($script:LogBox)

$form.Add_Shown({ Invoke-Health })
[void]$form.ShowDialog()
