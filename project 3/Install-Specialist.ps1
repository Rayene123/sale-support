# Register the Chrome native messaging host for the current Windows user.
param([ValidatePattern('^[a-zA-Z0-9][a-zA-Z0-9_./:-]*$')][string]$ResponseModel)
$ErrorActionPreference = 'Stop'
$project = $PSScriptRoot
$runtime = Join-Path $project '..\..\output\project3-rewrite-runtime'
$projectPython = Join-Path $project '.venv\Scripts\python.exe'
$existingPython = Join-Path $runtime 'venv\Scripts\python.exe'
$extra = $null

function Test-SpecialistRuntime([string]$Python, [string]$ExtraPath) {
    if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) { return $false }
    try {
        & $Python -c 'import sys; sys.path.extend(sys.argv[1:]); import langgraph.checkpoint.sqlite, bs4, pydantic' $ExtraPath 2>$null
        return $LASTEXITCODE -eq 0
    } catch {
        return $false
    }
}

if (Test-SpecialistRuntime $projectPython '') {
    $python = $projectPython
} elseif (Test-SpecialistRuntime $existingPython (Join-Path $runtime 'sqlite-upstream')) {
    $python = $existingPython
    $extra = (Resolve-Path -LiteralPath (Join-Path $runtime 'sqlite-upstream')).Path
} else {
    if (-not (Test-Path -LiteralPath $projectPython -PathType Leaf)) {
        python -m venv (Join-Path $project '.venv')
        if ($LASTEXITCODE -ne 0) { throw 'Could not create the Specialist Python environment.' }
    }
    & $projectPython -m pip install -r (Join-Path $project 'requirements.txt')
    if ($LASTEXITCODE -ne 0) { throw 'Could not install the LangGraph service dependencies.' }
    $python = $projectPython
}

$python = (Resolve-Path -LiteralPath $python).Path
$data = Join-Path $project '.specialist'
New-Item -ItemType Directory -Path $data -Force | Out-Null
$encoding = New-Object System.Text.UTF8Encoding($false)
# Give each installation its own files. Chrome can hold a previous host open
# until the extension reloads, and its registration must survive a failed probe.
$installPath = Join-Path $data ('specialist-host-' + [guid]::NewGuid().ToString('N'))
$exe = $installPath + '.exe'
$manifest = $installPath + '.json'
[IO.File]::WriteAllLines(($installPath + '.runtime.txt'), [string[]]@($python, $extra, $ResponseModel), $encoding)

# Windows ships the .NET Framework compiler. Compile a small executable so
# Chrome can start it directly, including browsers that skip cmd.exe.
$csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path -LiteralPath $csc)) {
    $csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework\v4.0.30319\csc.exe'
}
if (-not (Test-Path -LiteralPath $csc)) { throw 'Windows .NET Framework compiler could not be found.' }
& $csc /nologo /target:exe ('/out:' + $exe) (Join-Path $project 'specialist-host.cs')
if ($LASTEXITCODE -ne 0) { throw 'Could not build the Chrome host.' }

$probe = @"
import json, struct, subprocess, sys
message = b'{"method":"GET","path":"/v1/health","body":{}}'
reply = subprocess.run(
    [sys.argv[1]], input=struct.pack("<I", len(message)) + message,
    capture_output=True, check=True, timeout=20,
).stdout
result = json.loads(reply[4:])
if result.get("status") != 200 or not result.get("value", {}).get("ready"):
    raise SystemExit(result.get("value", {}).get("error", "Invalid response from the backend."))
"@
$probe | & $python - $exe
if ($LASTEXITCODE -ne 0) { throw 'The native backend failed its startup check. See .specialist/native-host.log.' }
Write-Host 'Local backend startup check passed.'

$hostName = 'com.specialist.langgraph'
$definition = @{
    name = $hostName
    description = 'The Specialist LangGraph backend'
    path = $exe
    type = 'stdio'
    allowed_origins = @('chrome-extension://dokmblpnaaemhmjpoeghookcbcgpcgdm/')
}
[IO.File]::WriteAllText($manifest, ($definition | ConvertTo-Json -Compress), $encoding)
& reg.exe add "HKCU\Software\Google\Chrome\NativeMessagingHosts\$hostName" /ve /t REG_SZ /d $manifest /f
if ($LASTEXITCODE -ne 0) { throw 'Windows denied Chrome host registration. Run this from your signed-in Windows PowerShell.' }
Write-Host 'Chrome host registered. Reload The Specialist 0.14.1-phase5 in chrome://extensions and click Connect.'
