# FreeCallRecorder installer for Windows. Idempotent -- safe to re-run.
#
# Run it through install.cmd (double-click it, or `install.cmd` in a terminal): that wrapper
# starts Windows PowerShell with -ExecutionPolicy Bypass, so the default Restricted policy
# does not block it.
#
#   install.cmd                   everything, then starts the tray app
#   install.cmd -CI               the same, with the tiny whisper model, and no tray launch
#   install.cmd -CI -LaunchTray   ... and start the tray anyway
#
# Mirrors install.sh section by section. Windows needs no audio routing: WASAPI loopback
# records the default output directly, so there is nothing like a virtual audio device to
# install and nothing that asks for an admin password (except, on a PC that lacks it, the
# Microsoft Visual C++ runtime that whisper.cpp is built against).
#
# Windows PowerShell 5.1 syntax only (it is what every Windows 10/11 has). This file is
# ASCII on purpose: 5.1 reads a BOM-less script in the ANSI code page.

[CmdletBinding()]
param(
    [switch]$CI,
    [switch]$LaunchTray
)

$ErrorActionPreference = 'Stop'
# Expand-Archive draws a progress bar per file under 5.1, which makes it many times slower
$ProgressPreference = 'SilentlyContinue'

$Repo     = Split-Path -Parent $PSScriptRoot
$AppDir   = Join-Path $env:LOCALAPPDATA 'FreeCallRecorder'
$Venv     = Join-Path $AppDir 'venv'
$VenvPy   = Join-Path $Venv 'Scripts\python.exe'
$VenvPyw  = Join-Path $Venv 'Scripts\pythonw.exe'
$FfDir    = Join-Path $AppDir 'ffmpeg'
$FfExe    = Join-Path $FfDir 'bin\ffmpeg.exe'
$WhDir    = Join-Path $AppDir 'whisper'
$WhExe    = Join-Path $WhDir 'whisper-cli.exe'
$Bin      = Join-Path $env:USERPROFILE 'bin'
$Cache    = Join-Path $env:USERPROFILE '.cache\whisper'
if ($env:CALLREC_DIR) { $Calls = $env:CALLREC_DIR } else { $Calls = Join-Path $env:USERPROFILE 'Calls' }
$Curl     = Join-Path $env:SystemRoot 'System32\curl.exe'
$Tmp      = Join-Path ([IO.Path]::GetTempPath()) ('freecallrecorder-' + [Guid]::NewGuid().ToString('N'))
# downloads live here, not in $Tmp, so an interrupted .part survives for the next run to resume
$Dl       = Join-Path $AppDir 'downloads'

# ponytail: whisper.cpp is pinned. b5907 is the newest build whose Windows binaries have
# --vad (the stable v1.9.6 release ships no binaries at all). It is a GitHub PRE-release, so
# its asset could in principle be replaced: the sha256 below is what we tested.
$WhisperTag    = 'b5907'
$WhisperUrl    = "https://github.com/ggml-org/whisper.cpp/releases/download/$WhisperTag/whisper-bin-x64.zip"
$WhisperSha256 = 'ecca07b277d943e9b9f4712856a144b857271a6b333104e511e1988e80db582b'
# 3.12.10 is the last 3.12 with a Windows installer (later 3.12 releases are source-only)
$PyVersion     = '3.12.10'
$PyUrl         = "https://www.python.org/ftp/python/$PyVersion/python-$PyVersion-amd64.exe"
$PySha256      = '67b5635e80ea51072b87941312d00ec8927c4db9ba18938f7ad2d27b328b95fb'
# BtbN's "latest" moves, so it cannot be pinned; it is checked against the checksums file
# published in the same release instead.
$FfBase        = 'https://github.com/BtbN/FFmpeg-Builds/releases/download/latest'
$FfZipName     = 'ffmpeg-master-latest-win64-gpl.zip'
$VcRedistUrl   = 'https://aka.ms/vs/17/release/vc_redist.x64.exe'
$HfWhisper     = 'https://huggingface.co/ggerganov/whisper.cpp/resolve/main'
$HfVad         = 'https://huggingface.co/ggml-org/whisper-vad/resolve/main'

# --------------------------------------------------------------------------- helpers

function Say([string]$Text) { [Console]::Out.WriteLine($Text) }

function Fail([string]$Text) {
    [Console]::Out.WriteLine("   ! $Text")
    exit 1
}

# ponytail: Windows PowerShell 5.1 turns every stderr line of a native program into an
# ErrorRecord as soon as stderr is redirected, and under ErrorActionPreference=Stop the first
# one (a curl progress bar, a pip warning) would abort the install. So a program whose output
# we need runs here with Continue; a program whose output the user should watch runs through
# Invoke-Show, outside PowerShell's streams. Either way success is the exit code ($script:Rc).
function Invoke-Capture {
    param([string]$Exe, [string[]]$ArgList = @())
    $ErrorActionPreference = 'Continue'
    $script:Rc = 9009
    $lines = @()
    try {
        $lines = @(& $Exe @ArgList 2>&1 | ForEach-Object { "$_" })
        $script:Rc = $LASTEXITCODE
    } catch {
        $lines = @("$_")
    }
    return $lines
}

# A command line for CreateProcess, quoted by the MSVC runtime's rules (5.1's own quoting of
# native arguments drops embedded quotes, and Start-Process does not quote at all).
function ConvertTo-ArgString {
    param([string[]]$ArgList = @())
    $parts = foreach ($a in $ArgList) {
        if ($a -eq '' -or $a -match '[\s"]') {
            $e = $a -replace '(\\*)"', '$1$1\"'
            $e = $e -replace '(\\+)$', '$1$1'
            '"' + $e + '"'
        } else {
            $a
        }
    }
    return (@($parts) -join ' ')
}

# Run a native program whose output the user should see, and put its exit code in $script:Rc.
# On a console: the program writes to it directly (live progress bars, nothing wrapped into
# ErrorRecords). Redirected (install.cmd > log, as in CI): its lines are passed through, so
# the log shows why pip or curl failed.
function Invoke-Show {
    param([string]$Exe, [string[]]$ArgList = @())
    $script:Rc = 9009
    if ([Console]::IsOutputRedirected) {
        foreach ($l in @(Invoke-Capture $Exe $ArgList)) { Say $l }
        return
    }
    try {
        $psi = New-Object System.Diagnostics.ProcessStartInfo
        $psi.FileName = $Exe
        $psi.Arguments = ConvertTo-ArgString $ArgList
        $psi.UseShellExecute = $false
        $p = [System.Diagnostics.Process]::Start($psi)
        $p.WaitForExit()
        $script:Rc = $p.ExitCode
    } catch {
        Say "   could not run ${Exe}: $_"
    }
}

# Start-Process (ShellExecute, so an installer that needs admin gets its UAC prompt) and wait.
# Touching .Handle first is what makes ExitCode reliable under 5.1.
function Invoke-Elevatable {
    param([string]$Exe, [string[]]$ArgList)
    $p = Start-Process -FilePath $Exe -ArgumentList (ConvertTo-ArgString $ArgList) -PassThru
    $null = $p.Handle
    $p.WaitForExit()
    return $p.ExitCode
}

function New-Dir([string]$Path) { [void][IO.Directory]::CreateDirectory($Path) }

function Get-Download {
    param([string]$Url, [string]$Dest)
    # ponytail: download to <name>.part and rename only when curl reports it complete, so an
    # interrupted download is never taken for a finished model on the next run (PARITY E17).
    # -C - resumes the .part an interrupted run left behind.
    $part = "$Dest.part"
    if ($CI) { $progress = '--silent' } else { $progress = '--progress-bar' }
    $common = @('-L', '--fail', '--retry', '3', '--retry-delay', '2', $progress, '--show-error')
    Invoke-Show $Curl ($common + @('-C', '-', '-o', $part, $Url))
    # 33: server cannot resume; 36: bad resume offset; 22: HTTP error (416 on a stale .part)
    if ($script:Rc -eq 33 -or $script:Rc -eq 36 -or $script:Rc -eq 22) {
        Remove-Item -LiteralPath $part -Force -ErrorAction SilentlyContinue
        Invoke-Show $Curl ($common + @('-o', $part, $Url))
    }
    if ($script:Rc -ne 0) {
        Fail "download failed (curl exit $script:Rc): $Url -- re-run the installer to resume it"
    }
    Move-Item -LiteralPath $part -Destination $Dest -Force
}

function Assert-Sha256 {
    param([string]$Path, [string]$Want, [string]$What)
    $got = (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($got -ne $Want.ToLowerInvariant()) {
        Remove-Item -LiteralPath $Path -Force
        Fail "$What checksum mismatch: got $got, expected $Want. Nothing was installed from it."
    }
}

function Copy-IfChanged {
    param([string]$Src, [string]$Dst)
    if (Test-Path -LiteralPath $Dst) {
        $a = (Get-FileHash -LiteralPath $Src -Algorithm SHA256).Hash
        $b = (Get-FileHash -LiteralPath $Dst -Algorithm SHA256).Hash
        if ($a -eq $b) { return $false }
    }
    Copy-Item -LiteralPath $Src -Destination $Dst -Force
    return $true
}

function Write-IfChanged {
    param([string]$Path, [string]$Text)
    if (Test-Path -LiteralPath $Path) {
        if ([IO.File]::ReadAllText($Path) -ceq $Text) { return $false }
    }
    [IO.File]::WriteAllText($Path, $Text, (New-Object System.Text.UTF8Encoding($false)))
    return $true
}

function Expand-Zip {
    param([string]$Zip, [string]$Dest)
    if (Test-Path -LiteralPath $Dest) { Remove-Item -LiteralPath $Dest -Recurse -Force }
    Expand-Archive -LiteralPath $Zip -DestinationPath $Dest -Force
}

# "C:\...\python.exe" for a usable interpreter (CPython 3.9-3.13, 64-bit, not the Store
# build), else $null.
function Test-Python {
    param([string]$Exe, [string[]]$Pre = @())
    # No quotes or shell characters in the probe: 5.1 mangles embedded quotes in native args.
    # The path comes back as hex of its UTF-8 bytes: printed as text it would go through the
    # ANSI code page one way and the OEM code page the other, and a non-ASCII user name in it
    # would come back unrecognisable.
    $probe = 'import sys,struct;print(sys.version_info[0],sys.version_info[1],struct.calcsize(chr(80))*8,sys.executable.encode().hex())'
    $out = @(Invoke-Capture $Exe ($Pre + @('-c', $probe)))
    if ($script:Rc -ne 0) { return $null }
    foreach ($line in $out) {
        $f = @($line.Trim() -split ' ', 4)
        if ($f.Count -ne 4 -or $f[0] -ne '3' -or $f[2] -ne '64') { continue }
        $minor = 0
        if (-not [int]::TryParse($f[1], [ref]$minor)) { continue }
        if ($minor -lt 9 -or $minor -gt 13) { continue }
        $hex = $f[3]
        if ($hex -notmatch '^([0-9a-f]{2})+$') { continue }
        $bytes = New-Object byte[] ([int]($hex.Length / 2))
        for ($i = 0; $i -lt $bytes.Length; $i++) { $bytes[$i] = [Convert]::ToByte($hex.Substring(2 * $i, 2), 16) }
        $exePath = [Text.Encoding]::UTF8.GetString($bytes)
        # ponytail: the Microsoft Store Python redirects writes under %LOCALAPPDATA% into its
        # private package folder -- the state dir and the venv would land where nothing else
        # looks. Never build on it.
        if ($exePath -match '\\WindowsApps\\') { continue }
        if (Test-Path -LiteralPath $exePath) { return $exePath }
    }
    return $null
}

function Find-Python {
    $py = Get-Command -Name 'py.exe' -CommandType Application -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($py) {
        foreach ($v in @('3.12', '3.13', '3.11', '3.10', '3.9')) {
            $found = Test-Python $py.Path @("-$v")
            if ($found) { return $found }
        }
    }
    $onPath = @(Get-Command -Name 'python.exe' -CommandType Application -All -ErrorAction SilentlyContinue)
    foreach ($c in $onPath) {
        $found = Test-Python $c.Path
        if ($found) { return $found }
    }
    foreach ($v in @('312', '313', '311', '310', '39')) {
        foreach ($root in @((Join-Path $env:LOCALAPPDATA 'Programs\Python'), $env:ProgramFiles)) {
            $exe = Join-Path $root "Python$v\python.exe"
            if (Test-Path -LiteralPath $exe) {
                $found = Test-Python $exe
                if ($found) { return $found }
            }
        }
    }
    return $null
}

function Get-Winget {
    $wg = Get-Command -Name 'winget.exe' -CommandType Application -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($wg) { return $wg.Path }
    return $null
}

function Install-Python {
    $wg = Get-Winget
    if ($wg) {
        Say "   installing Python 3.12 with winget (just for you, no admin)"
        Invoke-Show $wg @('install', '--id', 'Python.Python.3.12', '-e', '--scope', 'user',
            '--silent', '--accept-package-agreements', '--accept-source-agreements')
        $found = Find-Python
        if ($found) { return $found }
        Say "   winget did not leave a usable Python (exit $script:Rc); trying python.org"
    }
    $exe = Join-Path $Dl "python-$PyVersion-amd64.exe"
    Say "   downloading Python $PyVersion from python.org"
    Get-Download $PyUrl $exe
    Assert-Sha256 $exe $PySha256 "Python $PyVersion installer"
    Say "   installing Python $PyVersion (just for you, no admin)"
    $rc = Invoke-Elevatable $exe @('/quiet', 'InstallAllUsers=0', 'PrependPath=0', 'Include_test=0',
        'Include_launcher=0')
    if ($rc -ne 0) { Fail "the Python installer failed (exit $rc)" }
    Remove-Item -LiteralPath $exe -Force
    return Find-Python
}

function Test-VcRuntime {
    $sys = Join-Path $env:SystemRoot 'System32'
    foreach ($dll in @('msvcp140.dll', 'vcruntime140.dll', 'vcruntime140_1.dll', 'vcomp140.dll')) {
        if (-not (Test-Path -LiteralPath (Join-Path $sys $dll))) { return $false }
    }
    return $true
}

function Install-VcRuntime {
    $wg = Get-Winget
    if ($wg) {
        Say "   installing the Microsoft Visual C++ runtime with winget (Windows asks for permission)"
        Invoke-Show $wg @('install', '--id', 'Microsoft.VCRedist.2015+.x64', '-e', '--silent',
            '--accept-package-agreements', '--accept-source-agreements')
        if (Test-VcRuntime) { return }
    }
    $exe = Join-Path $Dl 'vc_redist.x64.exe'
    Say "   downloading the Microsoft Visual C++ runtime"
    Get-Download $VcRedistUrl $exe
    # aka.ms always serves the newest build, so there is no hash to pin; insist on a valid
    # Microsoft signature instead.
    $sig = Get-AuthenticodeSignature -FilePath $exe
    if ($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Subject -notmatch 'O=Microsoft Corporation') {
        Fail "vc_redist.x64.exe is not validly signed by Microsoft ($($sig.Status)); not running it"
    }
    Say "   installing the Microsoft Visual C++ runtime (Windows asks for permission)"
    $rc = Invoke-Elevatable $exe @('/install', '/quiet', '/norestart')
    # 1638: a newer version is already there; 3010: installed, reboot later
    if (@(0, 1638, 3010) -notcontains $rc) {
        Fail "the Visual C++ runtime installer failed (exit $rc)"
    }
    Remove-Item -LiteralPath $exe -Force
}

function Add-UserPath {
    param([string]$Dir)
    # Read and write the RAW user Path: [Environment]::SetEnvironmentVariable would store it
    # as REG_SZ and freeze every %VAR% entry already in it.
    $key = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('Environment')
    try {
        $raw = [string]$key.GetValue('Path', '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
        $want = $Dir.TrimEnd('\')
        foreach ($p in $raw.Split(';')) {
            if ($p -and ([Environment]::ExpandEnvironmentVariables($p).TrimEnd('\') -ieq $want)) {
                return $false
            }
        }
        if ($raw) { $new = "$Dir;$raw" } else { $new = $Dir }
        $key.SetValue('Path', $new, [Microsoft.Win32.RegistryValueKind]::ExpandString)
    } finally {
        $key.Close()
    }
    # tell Explorer, so terminals opened from now on get the new PATH without a sign-out
    try {
        $sig = '[DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern IntPtr SendMessageTimeout(IntPtr hWnd, uint Msg, UIntPtr wParam, string lParam, uint fuFlags, uint uTimeout, out UIntPtr lpdwResult);'
        $t = Add-Type -MemberDefinition $sig -Name 'EnvBroadcast' -Namespace 'FreeCallRecorder' -PassThru
        $r = [UIntPtr]::Zero
        [void]$t::SendMessageTimeout([IntPtr]0xffff, 0x1A, [UIntPtr]::Zero, 'Environment', 2, 5000, [ref]$r)
    } catch {
        Say "   (sign out and back in if a new terminal does not find callrec)"
    }
    return $true
}

function Set-UserEnv {
    param([string]$Name, [string]$Value)
    $key = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('Environment')
    try {
        if ([string]$key.GetValue($Name, '') -ceq $Value) { return $false }
        $key.SetValue($Name, $Value, [Microsoft.Win32.RegistryValueKind]::String)
    } finally {
        $key.Close()
    }
    return $true
}

function Get-TrayProcesses {
    $all = @(Get-CimInstance -ClassName Win32_Process -ErrorAction SilentlyContinue `
        -Filter "Name = 'pythonw.exe' OR Name = 'python.exe'")
    # only OUR tray (the one installed in ~\bin), never some other project's tray.py
    $ours = Join-Path $Bin 'tray.py'
    return @($all | Where-Object {
        $_.CommandLine -and ($_.CommandLine.IndexOf($ours, [StringComparison]::OrdinalIgnoreCase) -ge 0)
    })
}

function Stop-Tray {
    $procs = @(Get-TrayProcesses)
    if ($procs.Count -eq 0) { return }
    # Safe: the recording is done by recorder.py, not by the tray process (install.sh says the
    # same of the menu bar app). Without this, the copy below would leave the old code running.
    foreach ($p in $procs) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }
    for ($i = 0; $i -lt 12; $i++) {
        if (@(Get-TrayProcesses).Count -eq 0) { break }
        Start-Sleep -Milliseconds 500
    }
    Say "   stopped the running tray app"
}

function Set-Shortcut {
    param([string]$Lnk, [string]$Target, [string]$Arguments, [string]$WorkDir)
    New-Dir (Split-Path -Parent $Lnk)
    $shell = New-Object -ComObject WScript.Shell
    if (Test-Path -LiteralPath $Lnk) {
        $old = $shell.CreateShortcut($Lnk)
        if (($old.TargetPath -ieq $Target) -and ($old.Arguments -ceq $Arguments)) { return 'same' }
    }
    $s = $shell.CreateShortcut($Lnk)
    $s.TargetPath = $Target
    $s.Arguments = $Arguments
    $s.WorkingDirectory = $WorkDir
    $s.Description = 'FreeCallRecorder: record calls, transcribed on this PC'
    $s.Save()
    return 'created'
}

# --------------------------------------------------------------------------- checks

$arch = $env:PROCESSOR_ARCHITECTURE
if ($env:PROCESSOR_ARCHITEW6432) { $arch = $env:PROCESSOR_ARCHITEW6432 }
try {
    # the machine's real architecture, even when this PowerShell runs emulated
    $native = (Get-ItemProperty -Path 'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Environment' `
        -Name 'PROCESSOR_ARCHITECTURE').PROCESSOR_ARCHITECTURE
    if ($native) { $arch = $native }
} catch { }
if ($arch -eq 'ARM64') {
    Fail ("Windows on ARM is not supported yet: the audio capture library (PyAudioWPatch) has " +
          "no ARM64 build. FreeCallRecorder needs an x64 PC for now.")
}
if ($arch -ne 'AMD64') { Fail "FreeCallRecorder needs 64-bit Windows (this PC reports $arch)." }
if (-not (Test-Path -LiteralPath $Curl)) {
    Fail "curl.exe not found in System32 -- Windows 10 1803 or later is needed."
}
if (-not (Test-Path -LiteralPath (Join-Path $PSScriptRoot 'tray.py'))) {
    Fail "windows\tray.py is missing -- this checkout is incomplete."
}

New-Dir $AppDir
New-Dir $Dl
New-Dir $Tmp
try {

# --------------------------------------------------------------------------- python

Say "==> python"
$venvOk = $false
if (Test-Path -LiteralPath $VenvPy) {
    $null = Invoke-Capture $VenvPy @('-c', 'import sys')
    $venvOk = ($script:Rc -eq 0)
}
if ($venvOk) {
    Say "   venv exists"
} else {
    $base = Find-Python
    if (-not $base) { $base = Install-Python }
    if (-not $base) { Fail "no 64-bit Python 3.9-3.13 found or installed" }
    Say "   creating venv from $base"
    if (Test-Path -LiteralPath $Venv) { Remove-Item -LiteralPath $Venv -Recurse -Force }
    Invoke-Show $base @('-m', 'venv', $Venv)
    if ($script:Rc -ne 0) { Fail "python -m venv failed (exit $script:Rc)" }
}
$Req = Join-Path $PSScriptRoot 'requirements.txt'
$ReqStamp = Join-Path $Venv 'callrec-requirements.txt'
$reqSame = $false
if (Test-Path -LiteralPath $ReqStamp) {
    $reqSame = ((Get-FileHash -LiteralPath $ReqStamp).Hash -eq (Get-FileHash -LiteralPath $Req).Hash)
}
if ($reqSame) {
    Say "   python packages up to date"
} else {
    Say "   installing python packages (windows\requirements.txt)"
    Invoke-Show $VenvPy @('-m', 'pip', 'install', '--disable-pip-version-check', '--no-input', '-r', $Req)
    if ($script:Rc -ne 0) { Fail "pip install failed (exit $script:Rc)" }
    Copy-Item -LiteralPath $Req -Destination $ReqStamp -Force
}

# --------------------------------------------------------------------------- dependencies

Say "==> dependencies"
# whisper.cpp's Windows build links the Visual C++ runtime (and its OpenMP part) dynamically
if (Test-VcRuntime) {
    Say "   Visual C++ runtime exists"
} else {
    Install-VcRuntime
    if (-not (Test-VcRuntime)) { Fail "the Visual C++ runtime is still missing after installing it" }
}

if (Test-Path -LiteralPath $FfExe) {
    Say "   ffmpeg exists"
} else {
    Say "   downloading ffmpeg ($FfZipName)"
    $zip = Join-Path $Dl $FfZipName
    $sums = Join-Path $Dl 'ffmpeg-checksums.sha256'
    # the checksums file changes with every "latest" build: never resume an old one
    Remove-Item -LiteralPath "$sums.part" -Force -ErrorAction SilentlyContinue
    Get-Download "$FfBase/$FfZipName" $zip
    Get-Download "$FfBase/checksums.sha256" $sums
    $want = $null
    foreach ($line in [IO.File]::ReadAllLines($sums)) {
        if ($line -match '^([0-9a-fA-F]{64})\s+\*?(\S+)\s*$' -and $Matches[2] -eq $FfZipName) {
            $want = $Matches[1]
        }
    }
    if (-not $want) { Fail "no checksum for $FfZipName in $FfBase/checksums.sha256" }
    Assert-Sha256 $zip $want 'ffmpeg'
    $x = Join-Path $Tmp 'ffmpeg-x'
    Expand-Zip $zip $x
    $found = Get-ChildItem -LiteralPath $x -Recurse -Filter 'ffmpeg.exe' | Select-Object -First 1
    if (-not $found) { Fail "ffmpeg.exe not found in $FfZipName" }
    New-Dir (Join-Path $FfDir 'bin')
    Get-ChildItem -LiteralPath $found.DirectoryName -File | Copy-Item -Destination (Join-Path $FfDir 'bin') -Force
    Remove-Item -LiteralPath $zip, $sums -Force
    Say "   ffmpeg -> $FfDir\bin"
}

$WhStamp = Join-Path $WhDir 'VERSION'
$haveTag = ''
if (Test-Path -LiteralPath $WhStamp) { $haveTag = ([IO.File]::ReadAllText($WhStamp)).Trim() }
if ((Test-Path -LiteralPath $WhExe) -and ($haveTag -eq $WhisperTag)) {
    Say "   whisper-cli exists ($WhisperTag)"
} else {
    Say "   downloading whisper.cpp $WhisperTag (whisper-bin-x64.zip)"
    $zip = Join-Path $Dl 'whisper-bin-x64.zip'
    Get-Download $WhisperUrl $zip
    Assert-Sha256 $zip $WhisperSha256 "whisper.cpp $WhisperTag"
    $x = Join-Path $Tmp 'whisper-x'
    Expand-Zip $zip $x
    $found = Get-ChildItem -LiteralPath $x -Recurse -Filter 'whisper-cli.exe' | Select-Object -First 1
    if (-not $found) { Fail "whisper-cli.exe not found in whisper-bin-x64.zip" }
    if (Test-Path -LiteralPath $WhDir) { Remove-Item -LiteralPath $WhDir -Recurse -Force }
    New-Dir $WhDir
    # every DLL stays next to whisper-cli.exe: Windows looks for them in the exe's folder
    Get-ChildItem -LiteralPath $found.DirectoryName -File | Copy-Item -Destination $WhDir -Force
    [void](Write-IfChanged $WhStamp "$WhisperTag`n")
    Remove-Item -LiteralPath $zip -Force
    Say "   whisper-cli -> $WhDir"
}
# ponytail: VAD is not optional (see install.sh): without it whisper stamps a far side that
# starts minutes in at 00:00:00 and the two-track merge is garbage. Refuse a build without it.
$help = (@(Invoke-Capture $WhExe @('--help')) -join "`n")
if ($help -notmatch '--vad') {
    Fail "whisper-cli --help does not list --vad (exit $script:Rc). Output: $help"
}

# --------------------------------------------------------------------------- whisper models

Say "==> whisper models"
New-Dir $Cache
# transcription model (~1.6GB, once). -CI: the tiny multilingual model (~75MB) instead.
if ($CI) { $ModelName = 'ggml-tiny.bin' } else { $ModelName = 'ggml-large-v3-turbo.bin' }
$Model = Join-Path $Cache $ModelName
if (Test-Path -LiteralPath $Model) {
    Say "   $ModelName exists"
} else {
    Say "   downloading $ModelName"
    Get-Download "$HfWhisper/$ModelName" $Model
}
# VAD model (~860KB). Not optional, for the reason above.
$VadName = 'ggml-silero-v5.1.2.bin'
$Vad = Join-Path $Cache $VadName
if (Test-Path -LiteralPath $Vad) {
    Say "   $VadName exists"
} else {
    Say "   downloading $VadName"
    Get-Download "$HfVad/$VadName" $Vad
}
if ($CI) {
    [void](Set-UserEnv 'CALLREC_MODEL' $Model)
    $env:CALLREC_MODEL = $Model
    Say "   CALLREC_MODEL = $Model (-CI)"
}

# --------------------------------------------------------------------------- cli

Say "==> cli"
# stop the tray first, or it keeps running the old code after the copy
Stop-Tray
New-Dir $Bin
$files = @()
$files += @(Get-ChildItem -LiteralPath (Join-Path $Repo 'bin') -Filter '*.py' -File)
$files += @(Get-Item -LiteralPath (Join-Path $Repo 'bin\callrec-strings.json'))
$files += @(Get-ChildItem -LiteralPath $PSScriptRoot -Filter '*.py' -File)
$changed = 0
foreach ($f in $files) {
    if (Copy-IfChanged $f.FullName (Join-Path $Bin $f.Name)) { $changed++ }
}
# Wrappers. callrec.cmd serves cmd and PowerShell (PATHEXT finds it); the extension-less sh
# script serves Git Bash -- the shell Claude Code runs on Windows -- the way npm ships a
# `foo` beside `foo.cmd`. Both run the venv python with -X utf8: the shared modules print
# arrows and dashes, which the cp1252 default of a Windows pipe cannot encode.
$cmdText = @'
@echo off
rem callrec for cmd and PowerShell -- written by install.ps1; re-run it to update.
"%LOCALAPPDATA%\FreeCallRecorder\venv\Scripts\python.exe" -X utf8 "%~dp0callrec_win.py" %*
exit /b %ERRORLEVEL%
'@
$cmdText = (($cmdText -replace "`r`n", "`n") -replace "`n", "`r`n") + "`r`n"
if (Write-IfChanged (Join-Path $Bin 'callrec.cmd') $cmdText) { $changed++ }
$shText = @'
#!/bin/sh
# callrec for Git Bash -- written by install.ps1; re-run it to update. Same program as
# callrec.cmd beside it: cmd and PowerShell pick that one, bash picks this one.
here=$(cd "$(dirname "$0")" && pwd)
exec "$(cygpath -u "$LOCALAPPDATA")/FreeCallRecorder/venv/Scripts/python.exe" -X utf8 \
  "$(cygpath -w "$here/callrec_win.py")" "$@"
'@
$shText = ($shText -replace "`r`n", "`n") + "`n"
if (Write-IfChanged (Join-Path $Bin 'callrec') $shText) { $changed++ }
if ($changed -gt 0) { Say "   installed $changed file(s) in $Bin" } else { Say "   $Bin is up to date" }
if (Add-UserPath $Bin) { Say "   added $Bin to your PATH (new terminals)" }
if (-not (($env:Path.Split(';') | ForEach-Object { $_.TrimEnd('\') }) -icontains $Bin.TrimEnd('\'))) {
    $env:Path = "$Bin;$env:Path"
}

# --------------------------------------------------------------------------- calls folder

Say "==> calls folder: $Calls"
New-Dir $Calls
# ponytail: the contract file is what makes a fresh Claude session able to read these
# transcripts without being told where anything is. Don't clobber local edits.
$ClaudeMd = Join-Path $Calls 'CLAUDE.md'
if (-not (Test-Path -LiteralPath $ClaudeMd)) {
    Copy-Item -LiteralPath (Join-Path $Repo 'templates\Calls-CLAUDE.md') -Destination $ClaudeMd
} else {
    Say "   CLAUDE.md exists, leaving it alone"
}
$out = @(Invoke-Capture $VenvPy @('-X', 'utf8', (Join-Path $Bin 'callrec_win.py'), 'index'))
if ($script:Rc -ne 0) {
    foreach ($l in $out) { Say "   $l" }
    Fail "callrec index failed (exit $script:Rc)"
}

# --------------------------------------------------------------------------- claude skill

Say "==> claude skill"
$SkillDir = Join-Path $env:USERPROFILE '.claude\skills\calls'
New-Dir $SkillDir
if (Copy-IfChanged (Join-Path $Repo 'skills\calls\SKILL.md') (Join-Path $SkillDir 'SKILL.md')) {
    Say "   installed $SkillDir\SKILL.md"
} else {
    Say "   SKILL.md is up to date"
}

# --------------------------------------------------------------------------- tray app

Say "==> tray app"
# pythonw: no console window behind the tray icon
$TrayArgs = '"' + (Join-Path $Bin 'tray.py') + '"'
$StartMenu = Join-Path ([Environment]::GetFolderPath('Programs')) 'FreeCallRecorder.lnk'
try {
    if ((Set-Shortcut $StartMenu $VenvPyw $TrayArgs $Bin) -eq 'same') {
        Say "   already in the Start menu"
    } else {
        Say "   added to the Start menu"
    }
} catch {
    Say "   could not add a Start menu shortcut ($_); start the tray with: $VenvPyw $TrayArgs"
}
# Start it now: a fresh install should show the icon, and an upgrade just stopped the old one.
if ((-not $CI) -or $LaunchTray) {
    Start-Process -FilePath $VenvPyw -ArgumentList $TrayArgs -WorkingDirectory $Bin
    Say "   started the tray app"
}

# ponytail: a recorder you have to remember to launch is a recorder you forget to launch,
# and you only notice on the call you most wanted kept. Opt out with CALLREC_NO_LOGIN_ITEM=1.
if ($env:CALLREC_NO_LOGIN_ITEM -ne '1') {
    $StartupLnk = Join-Path ([Environment]::GetFolderPath('Startup')) 'FreeCallRecorder.lnk'
    try {
        if ((Set-Shortcut $StartupLnk $VenvPyw $TrayArgs $Bin) -eq 'same') {
            Say "   already in Startup"
        } else {
            Say "   added to Startup (starts with Windows)"
        }
    } catch {
        Say "   could not add a startup shortcut ($_). Add one by hand: Win+R, shell:startup,"
        Say "   then a shortcut to: $VenvPyw $TrayArgs"
    }
}

} finally {
    Remove-Item -LiteralPath $Tmp -Recurse -Force -ErrorAction SilentlyContinue
}

$closing = @'

Done.

  Start menu > FreeCallRecorder          # tray icon: click, name the call, record
  callrec start <name>  / callrec stop   # same thing from the terminal
  callrec start -r <name>                # in-person meeting, mic only
  callrec status                         # recording? which output is recorded?
  callrec fix-audio                      # recover after a crash

Open a new terminal for the callrec command: PATH changes reach new windows only.
Windows 11 hides new tray icons behind the ^ arrow. Drag the dot onto the taskbar, or turn it
on in Settings > Personalization > Taskbar > Other system tray icons (it may be listed as Python).
Recording needs Settings > Privacy & security > Microphone > "Let desktop apps access your
microphone" turned on.
Ask Claude "what did we decide on my last call?" -- it reads %USERPROFILE%\Calls\INDEX.md.
'@
Say ($closing -replace "`r`n", "`n")
exit 0
