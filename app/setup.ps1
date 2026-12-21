param([switch]$InstallOnly, [switch]$NoBrowser, [switch]$Foreground, [int]$CloseAfter = 3)
# 啟動器：檢查並安裝執行環境（全部放在程式資料夾內），在背景啟動服務，
# 就緒後用 Chrome 開啟網頁，倒數後關閉這個視窗。
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
try { $Host.UI.RawUI.WindowTitle = 'PDF 雙語翻譯工具' } catch {}

$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root
$runtime = Join-Path $root 'runtime'
$dataDir = if ($env:PDF_TRANSLATOR_DATA) { $env:PDF_TRANSLATOR_DATA } else { Join-Path $root 'data' }
$logDir = Join-Path $dataDir 'logs'
$env:UV_PYTHON_INSTALL_DIR = Join-Path $runtime 'python'
$env:UV_CACHE_DIR = Join-Path $runtime 'cache'
$env:UV_PYTHON_PREFERENCE = 'only-managed'
$env:UV_HTTP_TIMEOUT = '180'
$env:PYTHONUTF8 = '1'
$env:PYTHONNOUSERSITE = '1'
$env:PYTHONHOME = $null
$env:PYTHONPATH = $null
$uvDir = Join-Path $runtime 'uv'
$uv = Join-Path $uvDir 'uv.exe'
$venv = Join-Path $runtime 'venv'
$python = Join-Path $venv 'Scripts\python.exe'
$lock = Join-Path $PSScriptRoot 'requirements.txt'
$marker = Join-Path $venv '.requirements.sha256'
$serverFile = Join-Path $dataDir 'server.json'
$version = '0.12.23'
$sha = '75D05DE6762778C31EE183398DE7DD15093FAD0ED90B1F236D8205EA5EC00C90'
$clock = [Diagnostics.Stopwatch]::StartNew()

function Get-TranslatorHash([string]$Path) {
    $algo = [Security.Cryptography.SHA256]::Create()
    $stream = [IO.File]::OpenRead($Path)
    try { return [BitConverter]::ToString($algo.ComputeHash($stream)).Replace('-', '') }
    finally { $stream.Dispose(); $algo.Dispose() }
}

# Windows PowerShell 5.1 turns redirected stderr lines of native programs into
# terminating errors under ErrorActionPreference=Stop. Run quiet probes with
# Continue and rely on the exit code instead.
function Invoke-Quiet([scriptblock]$Block) {
    $saved = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try { & $Block 2>&1 | Out-Null } finally { $ErrorActionPreference = $saved }
}

function Write-Step([int]$N, [string]$Title) {
    Write-Host ''
    Write-Host ("[{0}/6] {1}" -f $N, $Title) -ForegroundColor Cyan
}
function Write-Info([string]$Label, [string]$Value, [string]$Color = 'Gray') {
    Write-Host ('      {0,-10}' -f $Label) -NoNewline -ForegroundColor DarkGray
    Write-Host $Value -ForegroundColor $Color
}
function Write-Ok([string]$Text) { Write-Host "      √ $Text" -ForegroundColor Green }
function Format-Seconds([Diagnostics.Stopwatch]$Watch) { '{0:0.0} 秒' -f $Watch.Elapsed.TotalSeconds }
function Format-Size([double]$Bytes) {
    if ($Bytes -ge 1GB) { return '{0:0.0} GB' -f ($Bytes / 1GB) }
    return '{0:0} MB' -f ($Bytes / 1MB)
}
function Get-FolderSize([string]$Path) {
    if (!(Test-Path -LiteralPath $Path)) { return 0 }
    $sum = (Get-ChildItem -LiteralPath $Path -Recurse -File -Force -ErrorAction SilentlyContinue | Measure-Object Length -Sum).Sum
    if ($sum) { return $sum } else { return 0 }
}

function Test-TranslatorPython {
    if (!(Test-Path -LiteralPath $python -PathType Leaf)) { return $false }
    Invoke-Quiet { & $python -I -c "import sys, pathlib; sys.exit(0 if sys.version_info[:2] == (3,12) and pathlib.Path(sys.base_prefix).is_relative_to(sys.argv[1]) else 1)" $env:UV_PYTHON_INSTALL_DIR }
    return ($LASTEXITCODE -eq 0)
}

# pyvenv.cfg stores the interpreter folder as an absolute path. After the whole
# program folder has been moved, point it at the same interpreter under the new
# runtime folder instead of rebuilding the environment (works offline).
function Repair-VenvHome {
    $cfg = Join-Path $venv 'pyvenv.cfg'
    if (!(Test-Path -LiteralPath $cfg)) { return $false }
    $lines = [IO.File]::ReadAllLines($cfg)
    for ($i = 0; $i -lt $lines.Count; $i++) {
        if ($lines[$i] -notmatch '^\s*home\s*=\s*(.+?)\s*$') { continue }
        $old = $Matches[1]
        if (Test-Path -LiteralPath (Join-Path $old 'python.exe')) { return $false }
        $leaf = Split-Path -Leaf $old
        $new = Join-Path $env:UV_PYTHON_INSTALL_DIR $leaf
        if (!(Test-Path -LiteralPath (Join-Path $new 'python.exe'))) {
            # uv stores cpython-3.12-* as a junction pointing to the old absolute path.
            # After moving the folder, fall back to the matching real directory inside runtime\python.
            $prefix = if ($leaf -match '^(cpython-\d+\.\d+)-') { $Matches[1] + '.' } else { 'cpython-3.12.' }
            $real = Get-ChildItem -LiteralPath $env:UV_PYTHON_INSTALL_DIR -Directory -ErrorAction SilentlyContinue | Where-Object {
                ($_.Name.StartsWith($prefix) -or $_.Name -eq $leaf) -and
                -not ($_.Attributes -band [IO.FileAttributes]::ReparsePoint) -and
                (Test-Path -LiteralPath (Join-Path $_.FullName 'python.exe') -PathType Leaf)
            } | Sort-Object Name -Descending | Select-Object -First 1
            if (!$real) { return $false }
            $new = $real.FullName
        }
        $lines[$i] = "home = $new"
        [IO.File]::WriteAllLines($cfg, $lines, [Text.UTF8Encoding]::new($false))
        # On Windows, uv 0.12+ venv Scripts\python.exe is a trampoline baking the
        # old absolute path. Refresh it offline with --allow-existing so site-packages stay intact.
        $newPy = Join-Path $new 'python.exe'
        if ((Test-Path -LiteralPath $uv -PathType Leaf) -and (Test-Path -LiteralPath $newPy -PathType Leaf) -and !(Test-TranslatorPython)) {
            Invoke-Quiet { & $uv venv --no-config --offline --python $newPy --allow-existing $venv }
        }
        return $true
    }
    return $false
}

function Find-Browser {
    $candidates = @(
        @{ Name = 'Google Chrome'; Paths = @(
            (Join-Path $env:ProgramFiles 'Google\Chrome\Application\chrome.exe'),
            (Join-Path ${env:ProgramFiles(x86)} 'Google\Chrome\Application\chrome.exe'),
            (Join-Path $env:LOCALAPPDATA 'Google\Chrome\Application\chrome.exe')); Exe = 'chrome.exe' },
        @{ Name = 'Microsoft Edge'; Paths = @(
            (Join-Path ${env:ProgramFiles(x86)} 'Microsoft\Edge\Application\msedge.exe'),
            (Join-Path $env:ProgramFiles 'Microsoft\Edge\Application\msedge.exe')); Exe = 'msedge.exe' }
    )
    foreach ($c in $candidates) {
        foreach ($p in $c.Paths) {
            if ($p -and (Test-Path -LiteralPath $p -PathType Leaf)) { return @{ Name = $c.Name; Path = $p } }
        }
        foreach ($hive in 'HKCU:', 'HKLM:') {
            $key = "$hive\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\$($c.Exe)"
            $p = (Get-ItemProperty -LiteralPath $key -ErrorAction SilentlyContinue).'(default)'
            if ($p -and (Test-Path -LiteralPath $p -PathType Leaf)) { return @{ Name = $c.Name; Path = $p } }
        }
    }
    return $null
}

function Open-Browser([string]$Url) {
    if ($NoBrowser) { return }
    $browser = Find-Browser
    if ($browser) {
        Start-Process -FilePath $browser.Path -ArgumentList $Url
        Write-Info '瀏覽器' "已用 $($browser.Name) 開啟"
    } else {
        Start-Process $Url
        Write-Info '瀏覽器' '找不到 Chrome，已用系統預設瀏覽器開啟'
    }
}

function Get-RunningUrl {
    if (!(Test-Path -LiteralPath $serverFile)) { return $null }
    try {
        $info = Get-Content -LiteralPath $serverFile -Raw -Encoding UTF8 | ConvertFrom-Json
        $client = New-Object Net.WebClient
        $client.Proxy = $null
        $client.Encoding = [Text.Encoding]::UTF8
        $health = $client.DownloadString($info.url + 'api/health') | ConvertFrom-Json
        if ($health.app -eq 'pdf-bilingual-translator' -and $health.instance -eq $info.instance) { return $info }
    } catch {}
    return $null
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
Write-Host '    PDF 雙語翻譯工具' -ForegroundColor White
Write-Host '    英文論文 → 繁體中文，保留原本的版面、圖表與公式' -ForegroundColor Gray
Write-Host '  ================================================' -ForegroundColor DarkCyan

try {
    # ---- already running? ------------------------------------------------------------
    if (!$InstallOnly) {
        $running = Get-RunningUrl
        if ($running) {
            Write-Host ''
            Write-Ok "翻譯工具已經在執行：$($running.url)"
            if ($running.lan) { Write-Info '手機連線' $running.lan 'White' }
            Open-Browser $running.url
            Close-Countdown '已開啟網頁'
            exit 0
        }
    }

    # Files extracted from a downloaded zip carry the internet zone mark; clear it
    # so later starts do not show the security prompt again.
    Get-ChildItem -LiteralPath $root -File -Force -ErrorAction SilentlyContinue | Unblock-File -ErrorAction SilentlyContinue
    Get-ChildItem -LiteralPath $PSScriptRoot -Recurse -File -Force -ErrorAction SilentlyContinue | Unblock-File -ErrorAction SilentlyContinue

    # ---- 1. environment ------------------------------------------------------------
    Write-Step 1 '檢查電腦環境'
    $os = [Environment]::OSVersion.Version
    Write-Info '程式位置' $root
    Write-Info '作業系統' ("Windows {0}.{1} 組建 {2}，{3}" -f $os.Major, $os.Minor, $os.Build, $(if ([Environment]::Is64BitOperatingSystem) { '64 位元' } else { '32 位元' }))
    if (![Environment]::Is64BitOperatingSystem) { throw '這個工具需要 64 位元的 Windows。' }
    $drive = [IO.DriveInfo]::new([IO.Path]::GetPathRoot($root))
    Write-Info '可用空間' ("{0} 磁碟剩 {1}" -f $drive.Name.TrimEnd('\'), (Format-Size $drive.AvailableFreeSpace))
    $firstRun = !(Test-Path -LiteralPath $marker)
    if ($firstRun -and $drive.AvailableFreeSpace -lt 3GB) { throw '首次安裝至少需要 3 GB 可用空間。' }
    Write-Info '資料位置' $dataDir
    if ($firstRun) {
        Write-Info '首次啟動' '需要下載約 1.5 GB 的執行環境，全部放在程式資料夾的 runtime 內，請保持網路連線。' 'Yellow'
    }

    # ---- 2. uv -----------------------------------------------------------------------
    Write-Step 2 '安裝工具 uv'
    if (Test-Path -LiteralPath $uv -PathType Leaf) {
        Write-Ok "已就緒（版本 $version）"
    } else {
        $watch = [Diagnostics.Stopwatch]::StartNew()
        Write-Info '下載' "uv $version（約 20 MB，來源 GitHub）"
        [IO.Directory]::CreateDirectory($uvDir) | Out-Null
        $zip = Join-Path $runtime 'uv.zip'
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        $url = "https://github.com/astral-sh/uv/releases/download/$version/uv-x86_64-pc-windows-msvc.zip"
        if (Get-Command curl.exe -ErrorAction SilentlyContinue) {
            & curl.exe --fail --silent --show-error --location --retry 3 --output $zip $url
            if ($LASTEXITCODE) { throw '下載失敗，請確認網路能連到 GitHub。' }
        } else {
            Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing
        }
        if ((Get-TranslatorHash $zip) -ne $sha) { throw 'uv 檔案驗證失敗（SHA-256 不符），已停止安裝。' }
        Write-Info '驗證' 'SHA-256 相符'
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        $archive = [IO.Compression.ZipFile]::OpenRead($zip)
        try { [IO.Compression.ZipFileExtensions]::ExtractToFile($archive.GetEntry('uv.exe'), $uv, $true) }
        finally { $archive.Dispose() }
        Remove-Item -LiteralPath $zip
        Write-Ok "完成（$(Format-Seconds $watch)）"
    }

    # ---- 3. python -------------------------------------------------------------------
    Write-Step 3 '獨立 Python 3.12 執行環境'
    if (Repair-VenvHome) { Write-Info '位置變更' '偵測到程式資料夾搬移過，已改用新位置的 Python' }
    $valid = Test-TranslatorPython
    if ($valid) {
        $pyVersion = (& $python -I -c "import platform; print(platform.python_version())").Trim()
        Write-Ok "已就緒（Python $pyVersion，不影響電腦上其他 Python）"
    } else {
        $watch = [Diagnostics.Stopwatch]::StartNew()
        Write-Info '安裝' '建立 Python 3.12 環境於 runtime（首次需下載約 30 MB）'
        & $uv venv --no-config --python 3.12 --clear $venv
        if ($LASTEXITCODE -or !(Test-TranslatorPython)) { throw '無法建立 Python 環境。' }
        Write-Ok "完成（$(Format-Seconds $watch)）"
    }

    # ---- 4. packages -----------------------------------------------------------------
    Write-Step 4 '翻譯引擎與相依套件'
    $fingerprint = Get-TranslatorHash $lock
    $install = !$valid -or !(Test-Path -LiteralPath $marker) -or ((Get-Content -LiteralPath $marker -Raw).Trim() -ne $fingerprint)
    if (!$install) {
        Invoke-Quiet { & $python -I -c "import importlib.util as u; assert all(u.find_spec(n) for n in 'pdf2zh_next babeldoc pymupdf fastapi uvicorn keyring multipart httpx requests uharfbuzz fontTools'.split())" }
        $install = $LASTEXITCODE -ne 0
    }
    $count = (Get-Content -LiteralPath $lock | Where-Object { $_ -match '^[A-Za-z0-9]' }).Count
    if (!$install) {
        Write-Ok "已就緒（$count 個套件，版本與清單一致）"
    } else {
        $watch = [Diagnostics.Stopwatch]::StartNew()
        Write-Info '安裝' "$count 個套件（PDF 引擎、版面辨識、網頁服務等），首次約需 3–10 分鐘，請勿關閉視窗"
        & $uv pip install --no-config --python $python -r $lock
        if ($LASTEXITCODE) { throw '套件安裝失敗，請檢查網路或磁碟空間後再試一次。' }
        & $python -I -c "import pdf2zh_next, babeldoc, pymupdf, fastapi, uvicorn, keyring, multipart, httpx, requests, uharfbuzz, fontTools"
        if ($LASTEXITCODE) { throw '套件檢查失敗。' }
        Set-Content -LiteralPath $marker -Value $fingerprint -Encoding Ascii
        Invoke-Quiet { & $uv cache clean --no-config }   # downloads only; the venv keeps its own copy
        Write-Ok "完成（$(Format-Seconds $watch)）"
        Write-Info '佔用空間' ("runtime 資料夾共 {0}" -f (Format-Size (Get-FolderSize $runtime)))
    }
    # ---- 5. prepare verified assets before starting the service -----------------------
    Write-Step 5 '版面模型、字型與文字編碼'
    $watch = [Diagnostics.Stopwatch]::StartNew()
    Write-Info '檢查' '只下載缺少或損壞的檔案，首次約需 350 MB 空間'
    & $python -I -X utf8 -u (Join-Path $PSScriptRoot 'prepare_assets.py')
    if ($LASTEXITCODE) { throw '版面模型與字型尚未備齊。請檢查網路及剩餘空間，再執行啟動檔，已驗證的檔案會保留。' }
    Write-Ok "翻譯資源已備齊（$(Format-Seconds $watch)）"
    if ($InstallOnly) { Write-Host ''; Write-Ok '執行環境及翻譯資源檢查完成。'; exit 0 }
    $env:PDF_TRANSLATOR_ASSETS_READY = '1'

    # ---- 6. server -------------------------------------------------------------------
    Write-Step 6 '啟動翻譯服務'
    if ($NoBrowser) { $env:PDF_TRANSLATOR_NO_BROWSER = '1' }
    $serverPy = Join-Path $PSScriptRoot 'server.py'
    if ($Foreground) {
        & $python -I -X utf8 $serverPy
        exit $LASTEXITCODE
    }
    [IO.Directory]::CreateDirectory($logDir) | Out-Null
    $consoleLog = Join-Path $logDir 'console.log'
    $env:PDF_TRANSLATOR_NO_BROWSER = '1'          # the launcher opens the browser itself
    $env:PDF_TRANSLATOR_CONSOLE_LOG = $consoleLog
    # The venv python.exe is a redirector that runs the real interpreter as a child,
    # so match the server by a per-launch token rather than by PID.
    $launchId = [guid]::NewGuid().ToString('N')
    $env:PDF_TRANSLATOR_LAUNCH_ID = $launchId
    if (Test-Path -LiteralPath $serverFile) { Remove-Item -LiteralPath $serverFile -Force }
    $startAt = (Get-Item -LiteralPath $consoleLog -ErrorAction SilentlyContinue).Length
    $watch = [Diagnostics.Stopwatch]::StartNew()
    $proc = Start-Process -FilePath $python -ArgumentList @('-I', '-X', 'utf8', "`"$serverPy`"") `
        -WorkingDirectory $root -WindowStyle Hidden -PassThru
    Write-Info '背景程序' '已在背景執行（沒有視窗，關閉方式見下方）'
    Write-Host '      等待服務就緒' -NoNewline -ForegroundColor DarkGray
    $url = $null
    $lanUrl = $null
    $lastTick = -1
    while ($watch.Elapsed.TotalSeconds -lt 180) {
        Start-Sleep -Milliseconds 500
        if ($proc.HasExited) { break }
        if (Test-Path -LiteralPath $serverFile) {
            try {
                $info = Get-Content -LiteralPath $serverFile -Raw -Encoding UTF8 | ConvertFrom-Json
                if ($info.launch -eq $launchId) { $url = $info.url; $lanUrl = $info.lan; break }
            } catch {}
        }
        $tick = [int][Math]::Floor($watch.Elapsed.TotalSeconds / 2)
        if ($tick -ne $lastTick) { $lastTick = $tick; Write-Host '.' -NoNewline -ForegroundColor DarkGray }
    }
    Write-Host ''
    if (!$url) {
        if (!$proc.HasExited) { Invoke-Quiet { & taskkill.exe /PID $proc.Id /T /F } }
        Write-Host '      服務沒有成功啟動，最後的紀錄：' -ForegroundColor Red
        if (Test-Path -LiteralPath $consoleLog) {
            $fs = [IO.File]::Open($consoleLog, 'Open', 'Read', 'ReadWrite')
            try {
                if ($startAt) { $fs.Seek($startAt, 'Begin') | Out-Null }
                $tail = ([IO.StreamReader]::new($fs, [Text.Encoding]::UTF8)).ReadToEnd() -split "`r?`n" | Select-Object -Last 15
            } finally { $fs.Dispose() }
            $tail | ForEach-Object { Write-Host "        $_" -ForegroundColor DarkGray }
        }
        throw "完整紀錄在 $logDir"
    }
    Write-Ok "已就緒（$(Format-Seconds $watch)）"
    Write-Info '網址' $url 'White'
    if ($lanUrl) { Write-Info '手機連線' "$lanUrl（同一個 Wi-Fi 的手機可連，需先配對）" 'White' }
    Open-Browser $url

    Write-Host ''
    Write-Host '  ------------------------------------------------' -ForegroundColor DarkCyan
    Write-Host '   服務會在背景繼續執行，關掉這個視窗不影響使用。' -ForegroundColor Gray
    Write-Host '   結束服務：執行「關閉翻譯工具」，或網頁「設定」→「關閉服務」' -ForegroundColor Gray
    Write-Host "   網頁關掉了：再執行一次「啟動翻譯工具」就會重新開啟" -ForegroundColor Gray
    Write-Host ("   總共花了 {0:0.0} 秒" -f $clock.Elapsed.TotalSeconds) -ForegroundColor DarkGray
    Write-Host '  ------------------------------------------------' -ForegroundColor DarkCyan
    Close-Countdown '啟動完成'
    exit 0
} catch {
    Write-Host ''
    Write-Host "  無法啟動：$($_.Exception.Message)" -ForegroundColor Red
    Write-Host '  按任意鍵關閉視窗，把這個畫面截圖給提供工具的人。' -ForegroundColor Yellow
    exit 1
}
