param([Parameter(Mandatory = $true)][string]$Plan, [int]$CloseAfter = 5)
# 更新程式：由翻譯服務在使用者按下「更新」後啟動。
# 等舊版服務結束 → 備份程式檔 → 換上已驗證的新版 → 用啟動器啟動新版 → 確認版本；
# 任何一步失敗就還原備份並重新啟動舊版。data（書庫、設定）與 runtime（執行環境）不動。
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
try { $Host.UI.RawUI.WindowTitle = 'PDF 雙語翻譯工具（更新中）' } catch {}

$p = Get-Content -LiteralPath $Plan -Raw -Encoding UTF8 | ConvertFrom-Json
$root = $p.root
$runtime = (Join-Path $root 'runtime') + '\'
$appDir = Join-Path $root 'app'
$staging = $p.staging
$backup = $p.backup
$serverFile = Join-Path $p.data_dir 'server.json'
[IO.Directory]::CreateDirectory((Split-Path -Parent $p.log)) | Out-Null

function Write-Log([string]$Text, [string]$Color = 'Gray') {
    Write-Host "  $Text" -ForegroundColor $Color
    $line = '{0} {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Text
    try { [IO.File]::AppendAllText($p.log, $line + "`r`n", [Text.UTF8Encoding]::new($false)) } catch {}
}

function Write-Outcome([bool]$Ok, [string]$Message) {
    $json = [ordered]@{ ok = $Ok; from = $p.from; to = $p.to; message = $Message; at = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds() } | ConvertTo-Json -Compress
    [IO.File]::WriteAllText($p.outcome, $json, [Text.UTF8Encoding]::new($false))
}

function Get-OwnProcesses {
    @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
        $_.ExecutablePath -and $_.ExecutablePath.StartsWith($runtime, [StringComparison]::OrdinalIgnoreCase)
    })
}

function Request-Shutdown {
    try {
        $info = Get-Content -LiteralPath $serverFile -Raw -Encoding UTF8 | ConvertFrom-Json
        $client = New-Object Net.WebClient
        $client.Proxy = $null
        $client.Headers.Add('Content-Type', 'application/json')
        $client.Headers.Add('Origin', $info.url.TrimEnd('/'))
        $client.UploadString($info.url + 'api/shutdown', 'POST', '{}') | Out-Null
    } catch {}
}

function Stop-OwnProcesses([int]$Seconds) {
    $watch = [Diagnostics.Stopwatch]::StartNew()
    while ((Get-OwnProcesses).Count -gt 0 -and $watch.Elapsed.TotalSeconds -lt $Seconds) { Start-Sleep -Milliseconds 500 }
    $left = Get-OwnProcesses
    foreach ($proc in $left) {
        $saved = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try { & taskkill.exe /PID $proc.ProcessId /T /F 2>&1 | Out-Null } finally { $ErrorActionPreference = $saved }
    }
    if ($left.Count) { Start-Sleep -Milliseconds 800 }
    if ((Get-OwnProcesses).Count -gt 0) { throw '舊版程式關不掉，請重新開機後再更新。' }
}

# Antivirus scanners briefly lock freshly written files; retry moves for a while.
function Move-Retry([string]$From, [string]$To) {
    for ($i = 0; ; $i++) {
        try { Move-Item -LiteralPath $From -Destination $To -Force; return }
        catch { if ($i -ge 15) { throw } ; Start-Sleep -Seconds 1 }
    }
}

function Restore-Backup {
    Write-Log '還原舊版程式檔' 'Yellow'
    if (Test-Path -LiteralPath (Join-Path $backup 'app')) {
        if (Test-Path -LiteralPath $appDir) { Remove-Item -LiteralPath $appDir -Recurse -Force }
        Move-Retry (Join-Path $backup 'app') $appDir
    }
    foreach ($name in $p.root_files) {
        $saved = Join-Path $backup $name
        $live = Join-Path $root $name
        if (Test-Path -LiteralPath $saved) {
            if (Test-Path -LiteralPath $live) { Remove-Item -LiteralPath $live -Force }
            Move-Retry $saved $live
        }
        elseif ($script:added -contains $name -and (Test-Path -LiteralPath $live)) { Remove-Item -LiteralPath $live -Force }
    }
}

function Get-Health {
    try {
        $info = Get-Content -LiteralPath $serverFile -Raw -Encoding UTF8 | ConvertFrom-Json
        $client = New-Object Net.WebClient
        $client.Proxy = $null
        $client.Encoding = [Text.Encoding]::UTF8
        $health = $client.DownloadString($info.url + 'api/health') | ConvertFrom-Json
        return @{ url = $info.url; version = $health.version }
    } catch { return $null }
}

function Start-Translator([string]$Label) {
    Write-Log "啟動$Label（畫面會顯示啟動器的檢查步驟）"
    Write-Host ''
    # Out-Host keeps the launcher's output on screen instead of in this function's return value.
    & powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File (Join-Path $appDir 'setup.ps1') -NoBrowser -CloseAfter 0 | Out-Host
    $code = $LASTEXITCODE
    Write-Host ''
    if ($code) { return $null }
    return Get-Health
}

function Open-Page([string]$Url) {
    # The tab that started the update reconnects by itself at the same address.
    if ($Url -and $Url -ne $p.url) {
        try { Start-Process $Url } catch {}
    }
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
Write-Host "    PDF 雙語翻譯工具：$($p.from) → $($p.to)" -ForegroundColor White
Write-Host '    書庫、設定、金鑰和執行環境都會保留' -ForegroundColor Gray
Write-Host '  ================================================' -ForegroundColor DarkCyan
Write-Host ''
Write-Log "開始更新 $($p.from) → $($p.to)，程式位置 $root"

$script:added = @()
$swapped = $false
try {
    if (!(Test-Path -LiteralPath (Join-Path $staging 'app\server.py'))) { throw '找不到已下載的新版檔案。' }

    Write-Log '等待舊版服務結束'
    Stop-OwnProcesses 60
    if (Test-Path -LiteralPath $serverFile) { Remove-Item -LiteralPath $serverFile -Force -ErrorAction SilentlyContinue }

    Write-Log '備份目前的程式檔'
    if (Test-Path -LiteralPath $backup) { Remove-Item -LiteralPath $backup -Recurse -Force }
    [IO.Directory]::CreateDirectory($backup) | Out-Null
    $swapped = $true
    Move-Retry $appDir (Join-Path $backup 'app')
    foreach ($name in $p.root_files) {
        $live = Join-Path $root $name
        if (Test-Path -LiteralPath $live) { Move-Retry $live (Join-Path $backup $name) }
    }

    Write-Log '換上新版程式檔'
    Move-Retry (Join-Path $staging 'app') $appDir
    foreach ($name in $p.root_files) {
        $new = Join-Path $staging $name
        if (Test-Path -LiteralPath $new) {
            Copy-Item -LiteralPath $new -Destination (Join-Path $root $name) -Force
            if (!(Test-Path -LiteralPath (Join-Path $backup $name))) { $script:added += $name }
        }
    }
    Get-ChildItem -LiteralPath $root -File -Force -ErrorAction SilentlyContinue | Unblock-File -ErrorAction SilentlyContinue

    $health = Start-Translator "新版 $($p.to)"
    if (!$health -or $health.version -ne $p.to) {
        throw $(if ($health) { "新版回報的版本是 $($health.version)，不是 $($p.to)。" } else { '新版沒有正常啟動。' })
    }
    Write-Outcome $true ''
    Write-Log "更新完成，目前版本 $($p.to)" 'Green'
    Remove-Item -LiteralPath $staging -Recurse -Force -ErrorAction SilentlyContinue
    Open-Page $health.url
    Write-Host ''
    Write-Host '  舊版程式檔備份在 runtime\update\backup，下次更新時會換成新的備份。' -ForegroundColor DarkGray
    Close-Countdown '更新完成'
    exit 0
} catch {
    $reason = $_.Exception.Message.TrimEnd('。')
    Write-Log "更新失敗：$reason" 'Red'
    $message = "更新到 $($p.to) 沒有成功（$reason），已還原 $($p.from)。"
    try {
        if ($swapped) {
            Request-Shutdown
            Stop-OwnProcesses 20
            Restore-Backup
        }
        Write-Outcome $false $message
        $health = Start-Translator "原本的版本 $($p.from)"
        if ($health) {
            Write-Log "已還原並重新啟動 $($health.version)" 'Yellow'
            Open-Page $health.url
            Close-Countdown '已還原舊版'
            exit 1
        }
        Write-Log '舊版沒有自動啟動，請手動執行「啟動翻譯工具」。' 'Red'
    } catch {
        Write-Log "還原時發生錯誤：$($_.Exception.Message)" 'Red'
        Write-Log "舊版程式檔在 $backup，可以把裡面的 app 資料夾搬回 $root。" 'Red'
    }
    Write-Host ''
    Write-Host '  按任意鍵關閉視窗，把這個畫面截圖給提供工具的人。' -ForegroundColor Yellow
    try { [void][Console]::ReadKey($true) } catch {}
    exit 2
}
