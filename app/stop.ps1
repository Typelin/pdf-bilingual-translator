param([int]$CloseAfter = 3)
# 關閉器：請背景服務正常結束；沒有回應時，強制結束這個資料夾 runtime 內的程式。
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
try { $Host.UI.RawUI.WindowTitle = 'PDF 雙語翻譯工具（關閉）' } catch {}

$root = Split-Path -Parent $PSScriptRoot
$runtime = (Join-Path $root 'runtime') + '\'
$dataDir = if ($env:PDF_TRANSLATOR_DATA) { $env:PDF_TRANSLATOR_DATA } else { Join-Path $root 'data' }
$serverFile = Join-Path $dataDir 'server.json'

function Write-Info([string]$Label, [string]$Value, [string]$Color = 'Gray') {
    Write-Host ('      {0}' -f $Label).PadRight(16) -NoNewline -ForegroundColor DarkGray
    Write-Host $Value -ForegroundColor $Color
}
function Write-Ok([string]$Text) { Write-Host "      √ $Text" -ForegroundColor Green }

# Every process started from this folder's runtime (server, translation workers, uv).
function Get-OwnProcesses {
    @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
        $_.ExecutablePath -and $_.ExecutablePath.StartsWith($runtime, [StringComparison]::OrdinalIgnoreCase)
    })
}

function Close-Countdown([string]$Message) {
    Write-Host ''
    for ($i = $CloseAfter; $i -gt 0; $i--) {
        Write-Host ("`r  {0}，這個視窗 {1} 秒後自動關閉…" -f $Message, $i) -NoNewline -ForegroundColor DarkGray
        Start-Sleep -Seconds 1
    }
    Write-Host ''
}

Write-Host ''
Write-Host '  ================================================' -ForegroundColor DarkCyan
Write-Host '    PDF 雙語翻譯工具：關閉背景服務' -ForegroundColor White
Write-Host '  ================================================' -ForegroundColor DarkCyan
Write-Host ''

try {
    $info = $null
    if (Test-Path -LiteralPath $serverFile) {
        try { $info = Get-Content -LiteralPath $serverFile -Raw -Encoding UTF8 | ConvertFrom-Json } catch {}
    }
    $before = Get-OwnProcesses
    if (!$info -and $before.Count -eq 0) {
        Write-Ok '翻譯工具目前沒有在執行，不需要關閉'
        Close-Countdown '沒有需要關閉的程式'
        exit 0
    }

    if ($info) {
        Write-Info '服務網址' $info.url
        if ($info.lan) { Write-Info '手機連線' "$($info.lan)（一併關閉）" }
        Write-Host '      請服務結束（進行中的翻譯會中斷，下次可從已完成的頁面接續）' -ForegroundColor DarkGray
        try {
            $client = New-Object Net.WebClient
            $client.Proxy = $null
            $client.Headers.Add('Content-Type', 'application/json')
            $client.Headers.Add('Origin', $info.url.TrimEnd('/'))
            $client.UploadString($info.url + 'api/shutdown', 'POST', '{}') | Out-Null
        } catch {
            Write-Host '      服務沒有回應，改為直接結束程式' -ForegroundColor Yellow
        }
    }

    $watch = [Diagnostics.Stopwatch]::StartNew()
    Write-Host '      等待程式結束' -NoNewline -ForegroundColor DarkGray
    do {
        Start-Sleep -Milliseconds 500
        $left = Get-OwnProcesses
        if ([int]($watch.Elapsed.TotalSeconds * 2) % 2 -eq 0) { Write-Host '.' -NoNewline -ForegroundColor DarkGray }
    } while ($left.Count -gt 0 -and $watch.Elapsed.TotalSeconds -lt 15)
    Write-Host ''

    if ($left.Count -gt 0) {
        foreach ($p in $left) {
            $saved = $ErrorActionPreference
            $ErrorActionPreference = 'Continue'
            try { & taskkill.exe /PID $p.ProcessId /T /F 2>&1 | Out-Null } finally { $ErrorActionPreference = $saved }
        }
        Start-Sleep -Milliseconds 800
        $still = Get-OwnProcesses
        if ($still.Count -gt 0) {
            throw ("還有 {0} 個程式關不掉（PID {1}），請重新開機或用工作管理員結束" -f $still.Count, (($still | ForEach-Object { $_.ProcessId }) -join '、'))
        }
        Write-Ok ("已強制結束 {0} 個程式" -f $left.Count)
    } else {
        Write-Ok ("服務已關閉（{0:0.0} 秒）" -f $watch.Elapsed.TotalSeconds)
    }
    if (Test-Path -LiteralPath $serverFile) { Remove-Item -LiteralPath $serverFile -Force -ErrorAction SilentlyContinue }

    Write-Host ''
    Write-Host '  ------------------------------------------------' -ForegroundColor DarkCyan
    Write-Host '   要再使用，執行「啟動翻譯工具」即可。' -ForegroundColor Gray
    Write-Host '  ------------------------------------------------' -ForegroundColor DarkCyan
    Close-Countdown '已關閉'
    exit 0
} catch {
    Write-Host ''
    Write-Host "  無法關閉：$($_.Exception.Message)" -ForegroundColor Red
    Write-Host '  按任意鍵關閉視窗，把這個畫面截圖給提供工具的人。' -ForegroundColor Yellow
    exit 1
}
