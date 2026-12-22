# Portfolio reference only: original staging inputs are intentionally omitted. Do not run as an installer.
# Requires PowerShell 7. Generates technical files only.
param([string]$PowerShellExecutable, [switch]$WithoutNativeVideoDiagnostics)

$ErrorActionPreference = 'Stop'
. "$PSScriptRoot/VideoDiagnostics.ps1"
$root = Split-Path $PSScriptRoot
$p = Import-PowerShellDataFile "$PSScriptRoot/paths.psd1"
$shellExe = if ($PSBoundParameters.ContainsKey('PowerShellExecutable')) { $PowerShellExecutable } else { $p.PowerShell }
if ($shellExe -notmatch '^[A-Za-z]:\\[A-Za-z0-9_ .()\\-]+\.exe\z') {
    throw 'Set PowerShell to an absolute Windows executable path. Spaces and parentheses are supported.'
}
$private = [IO.Path]::GetFullPath($p.PrivateRoot).TrimEnd('\')
foreach ($path in @($root,$private,$p.Comfy,$p.Swap,$p.Models,$p.FastModels,$p.WebUIVenv,$p.Caddy,$p.Zonos)) {
    if ($path -notmatch '^[A-Za-z]:\\[A-Za-z0-9_.\\-]+$') { throw "Expected a simple absolute Windows path: $path" }
}
if ($private -eq $root -or $private.StartsWith("$root\", 'OrdinalIgnoreCase') -or $root.StartsWith("$private\", 'OrdinalIgnoreCase')) { throw 'Use a separate private root.' }
foreach ($address in @($p.MobileHost,$p.MobileClient)) {
    if ($address -notmatch '^\d{1,3}(\.\d{1,3}){3}$') { throw "Expected an IPv4 address: $address" }
    [void][ipaddress]::Parse($address)
}
if ($p.CaddyStorage -notmatch '^[A-Za-z]:\\[A-Za-z0-9_ .()\\-]+\z') {
    throw 'CaddyStorage must be an absolute Windows directory path.'
}
$comfyCode = $p.ComfyCode
if ($comfyCode) {
    if ($comfyCode -notmatch '^[A-Za-z]:\\[A-Za-z0-9_.\\-]+$' -or
        -not [IO.Path]::GetFullPath($comfyCode).StartsWith("$private\", 'OrdinalIgnoreCase')) {
        throw 'ComfyCode must be a simple absolute path under PrivateRoot.'
    }
} elseif ($p.NativeProgress) {
    throw 'NativeProgress requires a provisioned private ComfyCode tree.'
}
foreach ($extra in $p.ComfyExtraModelConfigs) {
    if ($extra -notmatch '^[A-Za-z]:\\[A-Za-z0-9_.\\-]+\.ya?ml$') { throw "Invalid extra model config path: $extra" }
}
$out = "$root\build"
$s = "$root\staging"
$wf = "$out\comfy\api_workflows"
$helpers = "$out\helpers"
$kv = "$out\kv"
$runtime = "$out\runtime"
foreach ($dir in $wf,$helpers,$kv,$runtime,"$out\exports","$out\launch") {
    [IO.Directory]::CreateDirectory($dir) | Out-Null
}
function ReadSource($file) { [IO.File]::ReadAllText($file) }
function Save($file,$value) { [IO.File]::WriteAllText($file,$value) }
function MapMedia([string]$value) {
    $value.Replace('C:\HavenExample\ComfyUI_windows_portable\ComfyUI\user\default',"$out\comfy").Replace('C:\HavenExample\OpenWebUI\Haven\data',$helpers).Replace('C:\HavenExample\Storage\Input',"$private\Input").Replace('C:\HavenExample\Storage\Output',"$private\Output").Replace('C:\HavenExample\Storage\Models\ComfyUI',$p.Models).Replace('C:\HavenExample\FastModels',$p.FastModels).Replace('C:\HavenExample\ComfyUI_windows_portable',$p.Comfy)
}
Copy-Item "$s/07-comfyui/workflows/*.json" $wf
Copy-Item "$s/05-integrations/shared-helpers/lora_registry.json","$s/08-runtime/haven_progress_settings.json" $helpers
foreach ($file in Get-ChildItem "$s/05-integrations/shared-helpers/*.py") {
    $v = MapMedia (ReadSource $file.FullName)
    $v = $v.Replace('JOBS = DATA / "haven_progress_jobs"',('JOBS = Path(r"{0}\haven_progress_jobs")' -f $private))
    if ($file.Name -eq 'haven_progress.py' -and -not $p.NativeProgress) {
        # Keep telemetry and the single managed POST without opting into the old writer.
        $observer = '(?m)^ +tasks\.append\(asyncio\.create_task\(_events\([^\r\n]+\r?\n'
        if ([regex]::Matches($v,$observer).Count -ne 1 -or -not $v.Contains('headers = {"X-Haven-Progress": token}')) { throw 'Progress helper contract changed' }
        $v = [regex]::Replace($v,$observer,'').Replace('headers = {"X-Haven-Progress": token}','headers = None')
    }
    Save "$helpers/$($file.Name)" $v
}
foreach ($file in Get-ChildItem "$s/06-workspace/*/*.json") {
    if ($file.Name.StartsWith('skills-')) { Copy-Item $file.FullName "$out/exports"; continue }
    $records = Get-Content -LiteralPath $file.FullName -Raw | ConvertFrom-Json -AsHashtable
    foreach ($item in $records) {
        $item.content = MapMedia $item.content
        if ($item.id -eq 'haven_video_input_test' -and -not $WithoutNativeVideoDiagnostics) {
            $item.content = Add-NativeVideoDiagnostics $item.content
        }
        if ($item.id -eq 'haven_h3_image_generation') {
            # Keep the default graph and REST prompt marker path independent of the server registry.
            $namedPayload = '(?m)(^[ \t]+payload = \{\r?\n[ \t]+"workflow": )"haven-h3-txt2img"(,\r?\n[ \t]+"params": \{"prompt": prompt\},)'
            if ([regex]::Matches($item.content,$namedPayload).Count -ne 1) {
                throw 'H3 text-to-image default payload no longer matches the reviewed export.'
            }
            $item.content = [regex]::Replace($item.content,$namedPayload,'$1json.loads(self._workflow.read_text(encoding="utf-8-sig"))$2')
            $item.content = $item.content.Replace(
                '# Keep the old named execution path for ordinary unmodified requests.',
                '# Submit the saved graph inline and let REST apply its prompt marker.'
            )
        }
    }
    Save "$out/exports/$($file.Name)" (ConvertTo-Json -InputObject $records -Depth 100)
}
Copy-Item "$s/08-runtime/index.html","$s/08-runtime/haven-video-loop.js" $runtime
$proxy = ReadSource "$s/08-runtime/Caddyfile"
$storage = '    storage file_system "{0}"' -f $p.CaddyStorage.Replace('\','/')
$proxy = $proxy.Replace('    admin off',("    admin off"+[Environment]::NewLine+$storage))
Save "$runtime/Caddyfile" ($proxy.Replace('192.0.2.10','__HOST__').Replace('192.0.2.20',$p.MobileClient).Replace('__HOST__',$p.MobileHost))
Save "$runtime/routes.py" ((ReadSource "$s/08-runtime/routes.py").Replace('C:\HavenExample\OpenWebUI\Haven\data\haven_progress_jobs',"$private\haven_progress_jobs"))
$config = ReadSource "$s/01-config/llama-swap/config.yaml"
foreach ($pair in @(@('C:/HavenExample/Storage/Input',"$private/Input"),@('C:/HavenExample/Storage/Output',"$private/Output"),@('C:/HavenExample/Haven/Experiments/KV-Persistence/Cache',"$private/manual-cache"),@('C:/HavenExample/Storage/Models/ComfyUI',$p.Models),@('C:/HavenExample/ComfyUI_windows_portable',$p.Comfy))) {
    $config = $config.Replace($pair[0],$pair[1].Replace('\','/'))
}
$comfyOutput = "--output-directory "+("$private/Output".Replace('\','/'))
if (-not $config.Contains($comfyOutput)) { throw 'ComfyUI output mapping did not match the staged config' }
$config = $config.Replace($comfyOutput,(@($comfyOutput, "      --user-directory $private/comfy-user", "      --temp-directory $private/comfy-temp") -join [Environment]::NewLine).Replace('\','/'))
if ($comfyCode) {
    $originalMain = ('-s {0}/ComfyUI/main.py' -f $p.Comfy.Replace('\','/'))
    if (-not $config.Contains($originalMain)) { throw 'ComfyUI command no longer matches the staged launcher.' }
    $config = $config.Replace($originalMain,("-s $runtime/comfy-entry.py $comfyCode").Replace('\','/'))
    Copy-Item -LiteralPath "$PSScriptRoot/comfy-entry.py" -Destination "$runtime/comfy-entry.py"
}
if ($p.ComfyExtraModelConfigs) {
    $arguments = ($p.ComfyExtraModelConfigs -join ' ').Replace('\','/')
    $config = $config.Replace($comfyOutput,($comfyOutput+[Environment]::NewLine+"      --extra-model-paths-config $arguments"))
}
Save "$out/config.yaml" $config
$owner = ReadSource "$s/05-integrations/kv-persistence/ownership.py"
$owner = $owner.Replace("Path('C:/HavenExample/Haven')",("Path(r'{0}')" -f $out)).Replace("ROOT / 'llama-swap/llama-swap.exe'",("Path(r'{0}')" -f $p.Swap)).Replace("Path('C:/HavenExample/ComfyUI_windows_portable')",("Path(r'{0}')" -f $p.Comfy))
Save "$kv/ownership.py" $owner
$kvRunner = (ReadSource "$s/05-integrations/kv-persistence/haven_kv.py").Replace("ROOT / 'Experiments/KV-Persistence/PilotSessions'",("Path(r'{0}\PilotSessions')" -f $private))
$kvRunner = $kvRunner.Replace("['powershell.exe','-NoProfile'", ("[r'{0}','-NoProfile'" -f $shellExe))
Save "$kv/haven_kv.py" $kvRunner
Copy-Item "$s/05-integrations/kv-persistence/test_offline.py" $kv
foreach ($file in Get-ChildItem "$s/03-launch/*.bat") {
    $v = (ReadSource $file.FullName).Replace('C:\HavenExample\Haven\config.yaml',"$out\config.yaml").Replace('C:\HavenExample\Haven\llama-swap\llama-swap.exe',$p.Swap).Replace('C:\HavenExample\Haven\Haven_KV_Pilot\haven_kv.py',"$kv\haven_kv.py").Replace('C:\HavenExample\OpenWebUI\Launch_Haven_WebUI.bat',"$out\launch\Launch_Haven_WebUI.bat").Replace('C:\HavenExample\Caddy\Caddyfile',"$runtime\Caddyfile").Replace('C:\HavenExample\OpenWebUI\Haven-Staging-0.14.0-20261215-131036\data',"$private\webui").Replace('C:\HavenExample\OpenWebUI\Haven-Staging-0.14.0-20261215-131036',$private).Replace('C:\HavenExample\ComfyUI_windows_portable',$p.Comfy)
    $v = $v.Replace('C:\HavenExample\OpenWebUI\venv-0.14.0\Lib\site-packages\open_webui\frontend',"$private\frontend")
    $v = $v.Replace('C:\HavenExample\OpenWebUI\venv-0.14.0',$p.WebUIVenv).Replace('C:\HavenExample\Caddy',$p.Caddy).Replace('C:\HavenExample\Zonos3\servers\ggml',$p.Zonos).Replace('192.0.2.10',$p.MobileHost)
    # START already has a quoted window title. Quote its executable separately.
    $v = $v.Replace('powershell.exe -NoExit', ('"{0}" -NoLogo -NoProfile -NoExit' -f $shellExe))
    $v = $v.Replace('powershell.exe -NoProfile', ('"{0}" -NoLogo -NoProfile' -f $shellExe))
    Save "$out/launch/$($file.Name)" $v
}
