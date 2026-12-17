<#
Installs MuseTalk lip-sync on this PC, start to finish, and makes a launcher for its server.
Safe to run again: anything already done is skipped, so after a failure just fix the
cause and run it again.

Easiest: double-click INSTALL.bat (drag your avatar video onto it to set that up too).
Or from PowerShell:
  powershell -ExecutionPolicy Bypass -File install.ps1 -Avatar "C:\path\avatar.mp4"

Options:
  -Avatar <video>        the avatar video to prepare (asked for if left out; Enter skips)
  -AvatarId <name>       a name for that avatar (default: myavatar)
  -MuseTalkDir <folder>  where MuseTalk goes (default: <your user folder>\lipsync\MuseTalk)
  -Port <number>         the server's port (default: 8790)
  -RedoAvatar            prepare the avatar again (after changing its video)
  -SkipTest              skip the test render at the end
#>
param(
    [string]$Avatar = "",
    [string]$AvatarId = "myavatar",
    [string]$MuseTalkDir = "$env:USERPROFILE\lipsync\MuseTalk",
    [int]$Port = 8790,
    [switch]$SkipTest,
    [switch]$RedoAvatar
)

$ErrorActionPreference = "Continue"      # native tools write progress to stderr; exit codes are checked instead
$MuseTalkCommit = "2536eaf"
$Kit = $PSScriptRoot
$MT = $MuseTalkDir
$PY = Join-Path $MT ".venv\Scripts\python.exe"
$Total = 8
$Log = Join-Path $Kit "install.log"
try { Start-Transcript -Path $Log -Force | Out-Null } catch {}

function Step([int]$n, [string]$text) { Write-Host ""; Write-Host "[$n/$Total] $text" -ForegroundColor Cyan }
function Ok([string]$text) { Write-Host "  OK  $text" -ForegroundColor Green }
function Info([string]$text) { Write-Host "      $text" }
function Warn([string]$text) { Write-Host "  !!  $text" -ForegroundColor Yellow }
function Fail([string]$text) {
    Write-Host ""
    Write-Host "STOPPED: $text" -ForegroundColor Red
    Write-Host "Fix that, then run INSTALL.bat again (finished steps are skipped)."
    Write-Host "If you are stuck, send the file install.log (in this folder) to whoever is helping you."
    try { Stop-Transcript | Out-Null } catch {}
    exit 1
}
function Run([string]$exe, [string[]]$argList, [string]$what) {
    & $exe @argList
    if ($LASTEXITCODE -ne 0) { Fail "$what failed (exit code $LASTEXITCODE)." }
}

Write-Host "MuseTalk lip-sync installer" -ForegroundColor White
Info "Kit folder: $Kit"
Info "MuseTalk:   $MT"
foreach ($f in "musetalk_setup.py", "musetalk_prepare.py", "musetalk_server.py") {
    if (-not (Test-Path (Join-Path $Kit $f))) { Fail "$f is missing from $Kit. Keep all the kit's files together." }
}

# ---------------------------------------------------------------------------
Step 1 "Checking this PC"
if (-not (Get-Command nvidia-smi -ErrorAction SilentlyContinue)) {
    Fail "No NVIDIA driver found. This needs an NVIDIA graphics card. Install the latest driver from nvidia.com/drivers."
}
$gpu = (& nvidia-smi --query-gpu=name,driver_version --format=csv,noheader | Select-Object -First 1)
if (-not $gpu) { Fail "nvidia-smi didn't report a graphics card." }
$gpuName, $driver = $gpu.Split(",") | ForEach-Object { $_.Trim() }
$driverMajor = [int]($driver.Split(".")[0])
if ($driverMajor -lt 570) { Fail "Your NVIDIA driver ($driver) is too old: version 570 or newer is needed. Update it from nvidia.com/drivers." }
Ok "Graphics card: $gpuName, driver $driver"

if (-not (Get-Command py -ErrorAction SilentlyContinue)) {
    Fail "Python is not installed. Install Python 3.12 from python.org/downloads (tick 'py launcher' in the installer)."
}
$pyVer = (& py -3.12 -c "import sys; print(sys.version.split()[0])" 2>$null)
if ($LASTEXITCODE -ne 0 -or -not $pyVer) {
    Fail "Python 3.12 not found (other versions don't work). Install Python 3.12 from python.org/downloads, tick 'py launcher'."
}
Ok "Python $pyVer"

if (-not (Get-Command git -ErrorAction SilentlyContinue)) { Fail "Git is not installed. Install it from git-scm.com, then run this again." }
Ok "Git"

New-Item -ItemType Directory -Force (Split-Path $MT -Parent) | Out-Null
$drive = (Split-Path $MT -Qualifier).TrimEnd(":")
$freeGB = [math]::Round((Get-PSDrive $drive).Free / 1GB, 1)
if (-not (Test-Path $PY) -and $freeGB -lt 12) { Fail "Only $freeGB GB free on drive ${drive}: -- about 12 GB is needed. Free some space or use -MuseTalkDir on another drive." }
Ok "$freeGB GB free on drive ${drive}:"

# ---------------------------------------------------------------------------
Step 2 "MuseTalk code"
if (Test-Path (Join-Path $MT "scripts\realtime_inference.py")) {
    Ok "already there"
} else {
    Run git @("clone", "https://github.com/TMElyralab/MuseTalk.git", $MT) "Downloading MuseTalk"
    Run git @("-C", $MT, "checkout", "-q", $MuseTalkCommit) "Checking out MuseTalk $MuseTalkCommit"
    Ok "downloaded ($MuseTalkCommit)"
}

# ---------------------------------------------------------------------------
Step 3 "MuseTalk's own Python environment"
if (Test-Path $PY) {
    & $PY -c "import sys" 2>$null
    if ($LASTEXITCODE -ne 0) {
        Fail "$MT\.venv exists but won't start (copied from another PC?). Delete that .venv folder and run again."
    }
    Ok "already there"
} else {
    Run py @("-3.12", "-m", "venv", (Join-Path $MT ".venv")) "Creating the environment"
    Run $PY @("-m", "pip", "install", "--upgrade", "pip", "-q") "Updating pip"
    Ok "created"
}

# ---------------------------------------------------------------------------
Step 4 "PyTorch for the graphics card (about 3 GB the first time; this takes a while)"
Run $PY @("-m", "pip", "install", "-q", "torch==2.11.0", "torchvision==0.26.0", "torchaudio==2.11.0",
          "--index-url", "https://download.pytorch.org/whl/cu128") "Installing PyTorch"
$cuda = (& $PY -I -c "import torch; print(torch.cuda.is_available(), '|', torch.cuda.get_device_name(0) if torch.cuda.is_available() else '')" 2>$null)
if (-not ($cuda -like "True*")) { Fail "PyTorch can't use the graphics card ($cuda). Update the NVIDIA driver to 570 or newer and restart the PC." }
Ok "PyTorch sees $($cuda.Split('|')[1].Trim())"

# ---------------------------------------------------------------------------
Step 5 "MuseTalk's libraries"
Run $PY @("-m", "pip", "install", "-q", "diffusers==0.30.2", "accelerate==0.28.0", "transformers==4.39.2",
          "huggingface_hub==0.36.2", "librosa", "soundfile", "opencv-python", "einops", "omegaconf",
          "ffmpeg-python", "moviepy", "imageio[ffmpeg]", "mmengine==0.10.7", "mmcv-lite==2.1.0",
          "json_tricks", "munkres", "scipy", "matplotlib", "pycocotools", "pyyaml") "Installing libraries"
# mmpose/mmdet's own dependencies need a C++ compiler and aren't used by MuseTalk's inference
Run $PY @("-m", "pip", "install", "-q", "mmpose==1.1.0", "mmdet==3.2.0", "--no-deps") "Installing mmpose/mmdet"
Run $PY @("-I", (Join-Path $Kit "musetalk_setup.py"), "shim") "Adding the xtcocotools stand-in"
Ok "installed"

# ---------------------------------------------------------------------------
Step 6 "AI models (about 4 GB the first time; this takes a while)"
Run $PY @("-I", (Join-Path $Kit "musetalk_setup.py"), "models", "--musetalk", $MT) "Downloading the models"
Ok "all models present"

# ---------------------------------------------------------------------------
Step 7 "Preparing your avatar"
if (-not $Avatar) {
    $ans = ""
    try { $ans = Read-Host "Path to your avatar video (drag the file here, then press Enter; or just press Enter to skip)" } catch {}
    $Avatar = $ans.Trim().Trim('"')
}
$haveAvatar = (Test-Path (Join-Path $MT "results\v15\avatars\$AvatarId\latents.pt")) -and -not $RedoAvatar
if ($Avatar -and -not (Test-Path $Avatar)) { Fail "Can't find the avatar video: $Avatar" }
if ($Avatar -and -not $haveAvatar) {
    Info "(about a minute; the face detector downloads its weights on first use)"
    $prep = @("-I", (Join-Path $Kit "musetalk_prepare.py"), "--musetalk", $MT, "--source", $Avatar, "--avatar-id", $AvatarId)
    if ($RedoAvatar) { $prep += "--redo-avatar" }
    Run $PY $prep "Preparing the avatar"
    Ok "avatar '$AvatarId' prepared"
} elseif ($haveAvatar) {
    Ok "avatar '$AvatarId' already prepared"
} else {
    Warn "No avatar yet. Later, run this in PowerShell to add one:"
    Info "& '$PY' -I '$Kit\musetalk_prepare.py' --musetalk '$MT' --source 'C:\path\avatar.mp4' --avatar-id $AvatarId"
}

# ---------------------------------------------------------------------------
Step 8 "Test render and launcher"
$ready = Test-Path (Join-Path $MT "results\v15\avatars\$AvatarId\latents.pt")
$launcher = Join-Path $Kit "start_server.bat"
$lines = @(
    "@echo off",
    "rem Starts the MuseTalk lip-sync server for avatar '$AvatarId' on port $Port. Keep this window open.",
    "rem Wait for the line 'serving on http://127.0.0.1:$Port'. Close the window to stop it.",
    "`"$PY`" -I `"$Kit\musetalk_server.py`" --musetalk `"$MT`" --avatar-id $AvatarId --port $Port",
    "pause"
)
Set-Content -Path $launcher -Value $lines -Encoding ASCII
Ok "launcher written: $launcher"

if ($SkipTest -or -not $ready) {
    Info "test render skipped"
} else {
    $wav = Join-Path $Kit "test_speech.wav"
    try {
        Add-Type -AssemblyName System.Speech
        $s = New-Object System.Speech.Synthesis.SpeechSynthesizer
        $s.SetOutputToWaveFile($wav)
        $s.Speak("Hello. This is a test of the lip sync. If you can see the mouth moving, everything works.")
        $s.Dispose()
    } catch { Warn "Couldn't make test speech with Windows' built-in voice: $($_.Exception.Message)" }
    if (Test-Path $wav) {
        $out = Join-Path $Kit "test_result.mp4"
        # (the render prints harmless warnings on stderr; turn them into plain text so they don't look like errors)
        $bench = & $PY -I (Join-Path $Kit "musetalk_server.py") --musetalk $MT --avatar-id $AvatarId --bench $wav --bench-out $out 2>&1 | ForEach-Object { "$_" }
        if ($LASTEXITCODE -ne 0) {
            Fail "The test render failed. Run it by hand to see why:`n  & '$PY' -I '$Kit\musetalk_server.py' --musetalk '$MT' --avatar-id $AvatarId --bench '$wav'"
        }
        $line = $bench | Where-Object { $_ -match "per second of speech" } | Select-Object -Last 1
        Ok ($line -replace "\s*\{.*$", "" -replace " -> .*$", "")
        if ($line -match "= ([0-9.]+) s per second") {
            if ([double]$Matches[1] -gt 1.0) { Warn "Slower than real time. Is another program using the graphics card?" }
        }
        Info "Open this video and check the lips move: $out"
    }
}

Write-Host ""
Write-Host "Done." -ForegroundColor Green
Write-Host "  To start the lip-sync server:  double-click start_server.bat (wait for 'serving on ...')."
Write-Host "  To use it from your app:       see README.md (two requests: /health and /render)."
try { Stop-Transcript | Out-Null } catch {}
