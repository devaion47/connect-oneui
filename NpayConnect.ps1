#Requires -Version 5.1
# Connect One UI setup launcher (Windows 10/11).
# Based on npay-connect by nabi-chan (https://github.com/nabi-chan/npay-connect), modified. GPL-3.0.
#
# One-line install (PowerShell):
#   irm https://github.com/devaion47/connect-oneui/releases/latest/download/NpayConnect.ps1 | iex
# NpayConnect.exe (app\windows\launcher.c) holds a copy of this file and runs it, so a double click does the same.
# In the unpacked release, choose 'Run with PowerShell' in File Explorer, or run
#   powershell -ExecutionPolicy Bypass -File NpayConnect.ps1
# This file is ASCII only, so it needs no BOM: Korean messages are stored as base64 (see K below).
#
# 0. If app\core.py is not next to this file (run through iex), install mode: download the code into NPAY_HOME
#    (default C:\connect-oneui), leave the marker .npay-installed and run the launcher there.
#    If it is already installed, asks whether to get the latest version. That keeps work\, out\ and .npay-installed and replaces the code. Stops if .git exists.
# 1. Download the Python 3.12 pinned in app\toolchain.lock into %TEMP%\connect-oneui\toolchain\python\ (SHA-256 checked).
#    The folder used once is remembered in work\temp-root. The start screen or NPAY_TEMP moves it.
# 2. Create work\mtk-venv with it and install requirements.txt (after asking).
# 3. Open the setup window (GUI) without a console (pythonw.exe) and exit. Its output goes to work\gui.log, work\gui.err.log.
#    If the window is already running, do not open another. From a terminal, python -m app.cli attaches to it.
#
# Environment: NPAY_HOME (install location, default C:\connect-oneui), NPAY_VENV (Python environment, default work\mtk-venv),
#   NPAY_LANG (ko|en), NPAY_YES=1 (answer yes to every question), NPAY_NO_GUI=1 (prepare Python only, no window)
# For tests: NPAY_ARCHIVE_URL (code zip URL, file:// allowed), NPAY_SKIP_SETUP=1 (stop before Python setup)

# A UTF-8 BOM before the first line (if an editor adds one) becomes part of the first command under irm | iex.
# Skip only that error and stop on all others. For the same reason there is no param block.
trap { if ("$($_.TargetObject)".StartsWith([string][char]0xFEFF)) { continue }; break }
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

$Korean = if ($env:NPAY_LANG) { $env:NPAY_LANG.StartsWith('ko') } else {
    [Globalization.CultureInfo]::CurrentUICulture.TwoLetterISOLanguageName -eq 'ko' }

# Korean text is stored as base64 so this file stays ASCII (no BOM needed for irm | iex or -File).
function K([string]$b) { [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($b)) }
function Say([string]$Ko, [string]$En) { if ($Korean) { Write-Host $Ko } else { Write-Host $En } }

function Fail([string]$Ko, [string]$En) {
    if ($Korean) { Write-Host $Ko -ForegroundColor Red } else { Write-Host $En -ForegroundColor Red }
    if ($Korean) { [void](Read-Host (K 'RW50ZXLrpbwg64iE66W066m0IOuLq+2YgOyalA==')) } else { [void](Read-Host 'Press Enter to close') }
    exit 1
}

function Ask([string]$Ko, [string]$En) {
    if ($env:NPAY_YES -eq '1') { return $true }
    $question = if ($Korean) { "$Ko [Y/n]" } else { "$En [Y/n]" }
    $answer = Read-Host $question
    return -not ($answer -match ('^(n|no|' + [char]0x315C + ')$'))
}

# ------------------------------------------------------------ 0. One-line install
function Stop-Install([string]$Ko, [string]$En) { throw [Exception]::new($(if ($Korean) { $Ko } else { $En })) }

# Copy the code into the install location and return the launcher path there. Throws on failure.
function Install-NpayConnect {
    $dir = if ($env:NPAY_HOME) { $env:NPAY_HOME } else { 'C:\connect-oneui' }
    $url = if ($env:NPAY_ARCHIVE_URL) { $env:NPAY_ARCHIVE_URL } else { 'https://github.com/devaion47/connect-oneui/releases/latest/download/connect-oneui.zip' }
    $keep = @('work', 'out', '.npay-installed')
    if (Test-Path -LiteralPath (Join-Path $dir '.git')) {
        Stop-Install ((K 'ezB97JeQIC5naXTsnbQg7J6I7Ja07IScIOuNruyWtOyTsOyngCDslYrslYTsmpQuIOq3uCDtj7TrjZTsnZggTnBheUNvbm5lY3QucHMx7J2EIOyLpO2Wie2VtCDso7zshLjsmpQu') -f $dir) "$dir has .git, so it will not be overwritten. Run NpayConnect.ps1 in that folder."
    }
    if ((Test-Path -LiteralPath $dir) -and (Get-ChildItem -LiteralPath $dir -Force | Select-Object -First 1) -and
        -not (Test-Path -LiteralPath (Join-Path $dir '.npay-installed')) -and -not (Test-Path -LiteralPath (Join-Path $dir 'app\core.py'))) {
        Stop-Install ((K 'ezB96rCAIOu5hOyWtCDsnojsp4Ag7JWK7JWE7JqULiBOUEFZX0hPTUXsnLzroZwg64uk66W4IOychOy5mOulvCDsoJXtlbQg7KO87IS47JqULg==') -f $dir) "$dir is not empty. Choose another location with NPAY_HOME."
    }
    $launcher = Join-Path $dir 'NpayConnect.ps1'
    if ((Test-Path -LiteralPath (Join-Path $dir '.npay-installed')) -and (Test-Path -LiteralPath $launcher) -and
        (Test-Path -LiteralPath (Join-Path $dir 'app\core.py')) -and
        -not (Ask ((K 'ezB97JeQIOydtOuvuCDshKTsuZjrj7wg7J6I7Ja07JqULiDstZzsi6Ag67KE7KCE7J2EIOuwm+ydhOq5jOyalD8gKOyVhOuLiOyalDog7J6I64qUIOqyg+ydhCDsl7TslrTsmpQp') -f $dir) "Already installed in $dir. Get the latest version? (no: open the installed one)")) { return $launcher }
    Say ((K 'Q29ubmVjdCBPbmUgVUnrpbwg67Cb7JWEIHswfeyXkCDshKTsuZjtlbTsmpQgKHsxfSku') -f $dir, $url) "Installing Connect One UI into $dir ($url)."
    if (-not (Ask (K '6rOE7IaN7ZWg6rmM7JqUPw==') 'Continue?')) { Stop-Install (K '7ISk7LmY66W8IOy3qOyGjO2WiOyWtOyalC4=') 'Installation cancelled.' }

    $tmp = Join-Path ([IO.Path]::GetTempPath()) "connect-oneui-install-$PID"
    try {
        if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Recurse -Force }
        [void][IO.Directory]::CreateDirectory($tmp)
        $zip = Join-Path $tmp 'code.zip'
        try { Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $zip -TimeoutSec 300 }
        catch { Stop-Install ((K '7L2U65Oc66W8IOuwm+yngCDrqrvtlojslrTsmpQ6IHswfQ==') -f $url) "Could not download the code: $url" }
        $src = Join-Path $tmp 'src'
        # Expand-Archive is a script module and is blocked by the default execution policy (Restricted), so use .NET.
        try { Add-Type -AssemblyName System.IO.Compression.FileSystem; [IO.Compression.ZipFile]::ExtractToDirectory($zip, $src) }
        catch { Stop-Install (K '67Cb7J2AIO2MjOydvOydhCDtkoDsp4Ag66q77ZaI7Ja07JqULg==') 'Could not unpack the download.' }
        $top = Get-ChildItem -LiteralPath $src -Directory | Where-Object {
            (Test-Path -LiteralPath (Join-Path $_.FullName 'app\core.py')) -and (Test-Path -LiteralPath (Join-Path $_.FullName 'NpayConnect.ps1')) } |
            Select-Object -First 1
        if (-not $top) { Stop-Install (K '67Cb7J2AIO2MjOydvOyXkCBDb25uZWN0IE9uZSBVSSDsvZTrk5zqsIAg7JeG7Ja07JqULg==') 'The download does not contain Connect One UI.' }

        [void][IO.Directory]::CreateDirectory($dir)
        $dir = (Resolve-Path -LiteralPath $dir).ProviderPath
        Get-ChildItem -LiteralPath $dir -Force | Where-Object { $keep -notcontains $_.Name } | Remove-Item -Recurse -Force
        Get-ChildItem -LiteralPath $top.FullName -Force | Where-Object { ($keep + '.git') -notcontains $_.Name } |
            ForEach-Object { Copy-Item -LiteralPath $_.FullName -Destination $dir -Recurse -Force }
        $now = (Get-Date).ToUniversalTime().ToString("yyyy-MM-dd'T'HH:mm:ss'Z'", [Globalization.CultureInfo]::InvariantCulture)
        [IO.File]::WriteAllText((Join-Path $dir '.npay-installed'), "installed_at=$now`nsource=$url`n")
    }
    finally {
        if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue }
    }
    return (Join-Path $dir 'NpayConnect.ps1')
}

# Under iex, $PSCommandPath is empty.
if (-not ($PSCommandPath -and (Test-Path -LiteralPath (Join-Path $PSScriptRoot 'app\core.py')))) {
    try { $installed = Install-NpayConnect }
    catch {
        Write-Host $_.Exception.Message -ForegroundColor Red
        if ($PSCommandPath) { exit 1 }
        return
    }
    # Run it in a new PowerShell: the execution policy does not block it, and its exit does not close this window.
    $shell = Join-Path $PSHOME $(if ($PSVersionTable.PSEdition -eq 'Core') { 'pwsh.exe' } else { 'powershell.exe' })
    $child = Start-Process -FilePath $shell -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$installed`"") `
        -NoNewWindow -PassThru
    [void]$child.Handle  # hold the handle so ExitCode can be read after it ends
    # -Wait would wait until the window it opens (pythonw) closes, so it is not used.
    $child.WaitForExit()
    if ($PSCommandPath) { exit $child.ExitCode }
    return
}

# Run a program with its output hidden and tell whether it succeeded. Windows PowerShell 5.1 turns every hidden
# stderr line into an error, and under 'Stop' the first line of a Python traceback would end this launcher.
function Test-Run([string]$Exe, [string[]]$Arguments) {
    $ErrorActionPreference = 'Continue'
    & $Exe $Arguments *> $null
    return ($LASTEXITCODE -eq 0)
}

$Root = $PSScriptRoot
# Code copied from a Mac on an exFAT disk has ._ companion files, which the window and the build would read as code.
foreach ($dir in 'app', 'sdk', 'templates', 'tests') {
    Get-ChildItem -LiteralPath (Join-Path $Root $dir) -Filter '._*' -File -Recurse -Force -ErrorAction SilentlyContinue | Remove-Item -Force
}
$Lock = Join-Path $Root 'app\toolchain.lock'
# Temp work folder, same rule as temp_root in app\toolchain.py: NPAY_TEMP, then the folder picked on the
# start screen (work\temp-root with "chosen" on line 2), then the remembered folder (if it still has files),
# then %TEMP%\connect-oneui. Tools go in its toolchain\.
$TempRoot = $env:NPAY_TEMP
$TempRootFile = Join-Path $Root 'work\temp-root'
$Chosen = $false
if (-not $TempRoot -and (Test-Path -LiteralPath $TempRootFile)) {
    $lines = @(Get-Content -LiteralPath $TempRootFile -TotalCount 2 -Encoding UTF8)
    $saved = if ($lines.Count -gt 0) { $lines[0].Trim() } else { '' }
    if ($saved -and $lines.Count -gt 1 -and $lines[1].Trim() -eq 'chosen') {
        $TempRoot = $saved
        $Chosen = $true
        [void][IO.Directory]::CreateDirectory($TempRoot)
    } elseif ($saved -and (Test-Path -LiteralPath $saved -PathType Container) -and (Get-ChildItem -LiteralPath $saved -Force | Select-Object -First 1)) { $TempRoot = $saved }
}
if (-not $TempRoot) { $TempRoot = Join-Path ([IO.Path]::GetTempPath()) 'connect-oneui' }
$Toolchain = Join-Path $TempRoot 'toolchain'
[void][IO.Directory]::CreateDirectory((Join-Path $Root 'work'))
[IO.File]::WriteAllText($TempRootFile, "$TempRoot`n" + $(if ($Chosen) { "chosen`n" } else { '' }))
$Venv = if ($env:NPAY_VENV) { $env:NPAY_VENV } else { Join-Path $Root 'work\mtk-venv' }
$Req = Join-Path $Root 'requirements.txt'

if ($env:NPAY_SKIP_SETUP -eq '1') {
    Say (K 'TlBBWV9TS0lQX1NFVFVQPTHsnbTrnbwgUHl0aG9uIOykgOu5hOulvCDqsbTrhIjrm7DslrTsmpQu') 'NPAY_SKIP_SETUP=1: skipping Python setup.'
    exit 0
}

# ------------------------------------------------------------ 1. Python
$arch = $env:PROCESSOR_ARCHITEW6432
if (-not $arch) { $arch = $env:PROCESSOR_ARCHITECTURE }
# Windows 11 on ARM64 runs x64 programs through emulation.
if ($arch -notin @('AMD64', 'ARM64')) { Fail ((K '7KeA7JuQ7ZWY7KeAIOyViuuKlCBXaW5kb3dzIOyVhO2CpO2FjeyymOyYiOyalDogezB9') -f $arch) "Unsupported Windows architecture: $arch" }
$entry = $null
foreach ($line in Get-Content -LiteralPath $Lock -Encoding UTF8) {
    $parts = $line.Trim() -split '\s+'
    if ($parts.Count -eq 5 -and $parts[0] -eq 'python' -and $parts[2] -eq 'windows-x64') { $entry = $parts; break }
}
if (-not $entry) { Fail (K 'dG9vbGNoYWluLmxvY2vsl5AgV2luZG93c+yaqSBQeXRob27snbQg7JeG7Ja07JqULg==') 'toolchain.lock has no Python for Windows.' }
$PyVersion = $entry[1]; $PyUrl = $entry[3]; $PySha = $entry[4].ToLowerInvariant()
$PyHome = Join-Path $Toolchain "python\$PyVersion"
$Py = Join-Path $PyHome 'python.exe'
$Marker = Join-Path $PyHome '.sha256'

$installed = (Test-Path -LiteralPath $Py) -and (Test-Path -LiteralPath $Marker) -and
    ((Get-Content -LiteralPath $Marker -Raw).Trim() -eq $PySha)
if (-not $installed) {
    if (-not (Ask ((K 'UHl0aG9uIHswfSjslb0gMzBNQinsnYQg7J6E7IucIO2PtOuNlOyXkCDshKTsuZjtlaDquYzsmpQ/') -f $PyVersion) "Install Python $PyVersion (about 30 MB) in the temp folder?")) {
        Fail (K 'UHl0aG9uIOyXhuydtOuKlCDsp4TtlontlaAg7IiYIOyXhuyWtOyalC4=') 'Cannot continue without Python.'
    }
    $downloads = Join-Path $Toolchain '.downloads'
    [void][IO.Directory]::CreateDirectory($downloads)
    $archive = Join-Path $downloads "python-$PyVersion.tar.gz"
    try { Invoke-WebRequest -UseBasicParsing -Uri $PyUrl -OutFile $archive -TimeoutSec 300 }
    catch { Fail ((K 'UHl0aG9u7J2EIOuwm+yngCDrqrvtlojslrTsmpQ6IHswfQ==') -f $PyUrl) "Could not download Python: $PyUrl" }
    $got = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($got -ne $PySha) {
        Remove-Item -LiteralPath $archive -Force
        Fail ((K 'UHl0aG9uIO2MjOydvOydmCBTSEEtMjU27J20IOuLrOudvOyalCAo6riw64yAIHswfSwg67Cb7J2AIO2MjOydvCB7MX0pLg==') -f $PySha, $got) "The Python download's SHA-256 does not match (expected $PySha, got $got)."
    }
    $tmp = Join-Path $Toolchain "python\.tmp-$PID"
    if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Recurse -Force }
    [void][IO.Directory]::CreateDirectory($tmp)
    # Unpack with tar.exe, included since Windows 10 1803.
    & "$env:SystemRoot\System32\tar.exe" -xzf $archive -C $tmp
    if ($LASTEXITCODE -ne 0) { Fail (K 'UHl0aG9u7J2EIO2SgOyngCDrqrvtlojslrTsmpQu') 'Could not unpack Python.' }
    Remove-Item -LiteralPath $archive -Force
    [IO.File]::WriteAllText((Join-Path $tmp 'python\.sha256'), "$PySha`n")
    if (Test-Path -LiteralPath $PyHome) { Remove-Item -LiteralPath $PyHome -Recurse -Force }
    Move-Item -LiteralPath (Join-Path $tmp 'python') -Destination $PyHome
    Remove-Item -LiteralPath $tmp -Recurse -Force
    if (-not (Test-Run $Py @('-V'))) { Fail (K '67Cb7J2AIFB5dGhvbuydtCDsi6TtlonrkJjsp4Ag7JWK7JWE7JqULg==') 'The downloaded Python does not run.' }
}

# ------------------------------------------------------------ 2. Python environment
$VenvPy = Join-Path $Venv 'Scripts\python.exe'
$VenvPyw = Join-Path $Venv 'Scripts\pythonw.exe'
# Windows PowerShell 5.1 drops double quotes inside external program arguments, so use single quotes only.
$check = @'
import importlib.metadata as m, sys
import mtkclient, serial, usb, lz4.frame, Cryptodome, jinja2, PySide6
sys.exit(sys.argv[1] not in m.distribution('mtkclient').read_text('direct_url.json'))
'@
$commit = ([regex]::Match((Get-Content -LiteralPath $Req -Raw), '[0-9a-f]{40}')).Value

function Test-Venv { return ((Test-Path -LiteralPath $VenvPy) -and (Test-Run $VenvPy @('-c', $check, $commit))) }

if (-not (Test-Venv)) {
    Say ((K 'UHl0aG9uIO2ZmOqyvSh7MH0p7JeQIHJlcXVpcmVtZW50cy50eHTsnZgg7Yyo7YKk7KeA6rCAIOyXhuyWtOyalC4=') -f $Venv) "The Python environment ($Venv) does not have the packages in requirements.txt."
    if (-not (Ask (K '7KeA6riIIOunjOuTpOqzoCDshKTsuZjtlaDquYzsmpQ/ICjslb0gMS4zR0Ip') 'Create it and install them now? (about 1.3 GB)')) {
        Fail (K 'UHl0aG9uIO2ZmOqyvSDsl4bsnbTripQg7LC97J2EIOyXtCDsiJgg7JeG7Ja07JqULg==') 'Cannot open the window without the Python environment.'
    }
    if (-not (Test-Path -LiteralPath $VenvPy)) {
        & $Py -m venv $Venv
        if ($LASTEXITCODE -ne 0) { Fail (K 'UHl0aG9uIO2ZmOqyveydhCDrp4zrk6Tsp4Ag66q77ZaI7Ja07JqULg==') 'Could not create the Python environment.' }
    }
    & $VenvPy -m pip install -r $Req
    if ($LASTEXITCODE -ne 0) { Fail (K 'cmVxdWlyZW1lbnRzLnR4dOulvCDshKTsuZjtlZjsp4Ag66q77ZaI7Ja07JqULg==') 'Could not install requirements.txt.' }
    if (-not (Test-Venv)) { Fail (K 'UHl0aG9uIO2ZmOqyveydhCDtmZXsnbjtlZjsp4Ag66q77ZaI7Ja07JqULg==') 'Could not verify the Python environment.' }
}
if ($env:NPAY_NO_GUI -eq '1') {
    Say (K 'UHl0aG9uIO2ZmOqyveydhCDspIDruYTtlojslrTsmpQuIOywveydgCDrnYTsmrDsp4Ag7JWK7JWE7JqUKE5QQVlfTk9fR1VJPTEpLg==') 'The Python environment is ready. Not opening the window (NPAY_NO_GUI=1).'
    exit 0
}

# ------------------------------------------------------------ 3. Window
Set-Location -LiteralPath $Root
$env:PYTHONPATH = $Root
$sessionCheck = @'
import sys
from app import session
sys.exit(0 if session.connect() else 1)
'@
if (Test-Run $VenvPy @('-c', $sessionCheck)) {
    Say ((K '7ISk7LmYIOuPhOyasOuvuCDssL3snbQg7J2066+4IOy8nOyguCDsnojslrTsmpQuIO2EsOuvuOuEkOyXkOyEnOuKlCB7MH0gLW0gYXBwLmNsaSBzdGF0dXMg66GcIOuzvCDsiJgg7J6I7Ja07JqULg==') -f $VenvPy) "The setup window is already running. From a terminal, use $VenvPy -m app.cli status."
    exit 0
}
$work = Join-Path $Root 'work'
[void][IO.Directory]::CreateDirectory($work)
$process = Start-Process -FilePath $VenvPyw -ArgumentList @('-m', 'app.gui') -WorkingDirectory $Root -WindowStyle Hidden -PassThru `
    -RedirectStandardOutput (Join-Path $work 'gui.log') -RedirectStandardError (Join-Path $work 'gui.err.log')
Say ((K '7ISk7LmYIOuPhOyasOuvuCDssL3snYQg652E7Jug7Ja07JqUIChwaWQgezB9LCDquLDroZ0gd29ya1xndWkubG9nKS4=') -f ($process.Id)) "Opened the setup window (pid $($process.Id), log work\gui.log)."
