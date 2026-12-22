# Portfolio reference only: original staging inputs are intentionally omitted. Do not run as an installer.
# User-operated deployment step. Reads the existing installation and writes the new private root.
$ErrorActionPreference = 'Stop'
$p = Import-PowerShellDataFile "$PSScriptRoot/paths.psd1"
if (Test-Path -LiteralPath $p.PrivateRoot) { throw 'Provision requires a new private root. Keep any existing runtime data in place.' }
& "$PSScriptRoot/Prepare.ps1"
$root = Split-Path $PSScriptRoot
$package = Join-Path $p.WebUIVenv 'Lib/site-packages/open_webui'
$reviewed = "$root/staging/02-security/open-webui-0.14.0"
foreach ($relative in @('utils/tools.py','tools/builtin.py')) {
    if ((Get-FileHash -LiteralPath "$package/$relative").Hash -ne (Get-FileHash -LiteralPath "$reviewed/$relative").Hash) {
        throw "Installed WebUI security source differs from the reviewed baseline: $relative"
    }
}
$frontend = "$package/frontend"
$entry = [IO.File]::ReadAllText("$frontend/index.html")
$overlay = [IO.File]::ReadAllText("$root/build/runtime/index.html")
$hook = [regex]::Match($overlay,'<script defer src="/haven-video-loop\.js\?v=1"></script>').Value
if (-not $hook -or [regex]::Matches($entry,'</head>').Count -ne 1) { throw 'Frontend entry point does not match the overlay contract' }
if (-not $entry.Contains($hook)) {
    if ($entry.Contains('/haven-video-loop.js')) { throw 'Review the existing video hook before deployment' }
    $entry = $entry.Replace('</head>',($hook+[Environment]::NewLine+'</head>'))
}

$private = $p.PrivateRoot
foreach ($dir in @('webui','Input','Output','manual-cache','comfy-user','comfy-temp','frontend')) {
    [IO.Directory]::CreateDirectory("$private/$dir") | Out-Null
}
Get-ChildItem -LiteralPath $frontend -Force | Copy-Item -Destination "$private/frontend" -Recurse
[IO.File]::WriteAllText("$private/frontend/index.html",$entry)
Copy-Item -LiteralPath "$root/build/runtime/haven-video-loop.js" -Destination "$private/frontend/haven-video-loop.js" -Force
Write-Host "Provisioned $private. Review the generated launchers before running one."
