# Portfolio reference only: original staging inputs are intentionally omitted. Do not run as an installer.
# User-operated. PlanOnly reads file metadata and does not copy or start services.
param(
    [switch]$PlanOnly,
    [switch]$Repair,
    [string[]]$CustomNodes = @(
        'comfyui-easy-use','ComfyUI-EzeAi-Comfy-Agent','ComfyUI-GGUF',
        'comfyui-kjnodes','comfyui-videohelpersuite','comfyui_essentials',
        'ComfyUI_Rest_API','CreativeAI_C85_Speech','H3-Optimizations','rgthree-comfy'
    ),
    [string[]]$AdditionalCodeDirectories = @()
)

$ErrorActionPreference = 'Stop'
$p = Import-PowerShellDataFile "$PSScriptRoot/paths.psd1"
$root = Split-Path $PSScriptRoot
$source = [IO.Path]::GetFullPath("$($p.Comfy)\ComfyUI")
$private = [IO.Path]::GetFullPath($p.PrivateRoot).TrimEnd('\')
$target = if ($p.ComfyCode) { [IO.Path]::GetFullPath($p.ComfyCode) } else { "$private\comfy-code" }
if (-not $target.StartsWith("$private\",'OrdinalIgnoreCase') -or
    $target.StartsWith("$source\",'OrdinalIgnoreCase') -or
    $source.StartsWith("$target\",'OrdinalIgnoreCase') -or
    $target.StartsWith("$root\",'OrdinalIgnoreCase')) { throw 'Select a separate private ComfyUI code tree.' }

function Assert-OrdinaryPath([string]$path) {
    for ($parent = $path; $parent; $parent = Split-Path -Parent $parent) {
        $entry = Get-Item -LiteralPath $parent -Force -ErrorAction SilentlyContinue
        if ($entry -and ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw "Review link or junction before provisioning: $parent"
        }
    }
}
Assert-OrdinaryPath $source
Assert-OrdinaryPath $target
if ($Repair) {
    if (-not (Test-Path -LiteralPath "$target/main.py" -PathType Leaf)) {
        throw "Repair requires an existing private ComfyUI tree: $target"
    }
    Assert-OrdinaryPath "$target/main.py"
} elseif (Test-Path -LiteralPath $target) { throw "Destination already exists: $target" }
if (-not (Test-Path -LiteralPath "$source/main.py" -PathType Leaf)) { throw 'ComfyUI main.py is missing.' }
$restPackage = $p.ComfyRestPackage
if ($restPackage -notmatch '^[A-Za-z0-9_-]+(?:[\\/][A-Za-z0-9_-]+)*\z') {
    throw 'ComfyRestPackage must be a relative package directory under custom_nodes.'
}
$restPackage = $restPackage.Replace('/','\')
$restNode = ($restPackage -split '\\')[0]
if ($CustomNodes -notcontains $restNode) { throw "Include $restNode in the private tree." }
$writerRelative = "custom_nodes\$restPackage\routes.py"

$excluded = '^(?:\..*|__pycache__|node_modules|venv|python_embeded|models?|weights?|checkpoints?|loras?|input|output|uploads?|user|temp|tmp|cache|caches|logs?|datasets?|history|downloads?|secrets?|credentials?|backups?)$'
$excludedFile = '\.(?:pyc|pyo|safetensors|gguf|onnx|pth|pt|ckpt|pkl|pickle|bin|npy|npz|sqlite[^.]*|db[^.]*|log|pem|key|pfx|zip|7z|mp4|mkv|mov|avi|webm|wav|mp3|flac)(?:-(?:wal|shm|journal))?$'
$files = [Collections.Generic.List[IO.FileInfo]]::new()
function Add-CodeTree([string]$dir,[switch]$Core) {
    Assert-OrdinaryPath $dir
    foreach ($entry in Get-ChildItem -LiteralPath $dir -Force) {
        # The core has Python subpackages named models. The root model store
        # remains excluded, and the file filter still excludes weights.
        $coreModelPackage = $Core -and $entry.PSIsContainer -and $entry.Name -eq 'models'
        if (($entry.Name -match $excluded -and -not $coreModelPackage) -or $entry.Name -match $excludedFile) { continue }
        if ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "Review linked code or asset: $($entry.FullName)" }
        if ($entry.PSIsContainer) { Add-CodeTree $entry.FullName -Core:$Core }
        else { $files.Add($entry) }
    }
}

foreach ($name in $AdditionalCodeDirectories) {
    if ($name -notmatch '^[A-Za-z0-9_-]+$' -or $name -match $excluded -or $name -eq 'custom_nodes' -or
        -not (Test-Path -LiteralPath "$source/$name" -PathType Container)) { throw "Invalid additional code directory: $name" }
}
foreach ($entry in Get-ChildItem -LiteralPath $source -Force) {
    if ($entry.Name -match $excluded -or $entry.Name -match $excludedFile -or
        $entry.Name -eq 'custom_nodes' -or $entry.Name -match '^extra_model_paths\.ya?ml$') { continue }
    Assert-OrdinaryPath $entry.FullName
    if ($entry.PSIsContainer) { Add-CodeTree $entry.FullName -Core }
    else { $files.Add($entry) }
}
if ("$source\requirements.txt" -notin $files.FullName -or
    -not @($files | Where-Object { $_.FullName.StartsWith("$source\alembic_db\", 'OrdinalIgnoreCase') }).Count) {
    throw 'The core copy plan must include requirements.txt and the alembic_db migration tree.'
}

if ($Repair) {
    Assert-OrdinaryPath (Join-Path $target $writerRelative)
    if (-not (Test-Path -LiteralPath (Join-Path $target $writerRelative) -PathType Leaf)) {
        throw 'Repair requires the existing private REST writer.'
    }
    if ((Get-FileHash -LiteralPath "$source/main.py").Hash -ne (Get-FileHash -LiteralPath "$target/main.py").Hash) {
        throw 'Main entry points differ. Review the matching ComfyUI source before repair.'
    }
    $missing = @(
        foreach ($file in $files) {
            $destination = Join-Path $target ([IO.Path]::GetRelativePath($source,$file.FullName))
            Assert-OrdinaryPath $destination
            if (Test-Path -LiteralPath $destination -PathType Container) { throw "Directory conflicts with repair file: $destination" }
            if (-not (Test-Path -LiteralPath $destination -PathType Leaf)) { $file }
        }
    )
    $bytes = ($missing | Measure-Object Length -Sum).Sum
    [pscustomobject]@{ Destination = $target; MissingCoreFiles = $missing.Count; Bytes = $bytes; MiB = [math]::Round($bytes / 1MB, 1) }
    if ($PlanOnly) {
        $missing | ForEach-Object { [IO.Path]::GetRelativePath($source,$_.FullName) }
        return
    }
    foreach ($file in $missing) {
        $destination = Join-Path $target ([IO.Path]::GetRelativePath($source,$file.FullName))
        [void][IO.Directory]::CreateDirectory((Split-Path -Parent $destination))
        [IO.File]::Copy($file.FullName,$destination,$false)
    }
    return
}
foreach ($name in ($CustomNodes | Sort-Object -Unique)) {
    if ($name -notmatch '^[A-Za-z0-9_-]+$') { throw "Invalid custom-node package name: $name" }
    Add-CodeTree "$source/custom_nodes/$name"
}
$rest = Join-Path $source "custom_nodes\$restPackage"
foreach ($name in 'routes.py','executor.py') {
    Assert-OrdinaryPath "$rest/$name"
    if (-not (Test-Path -LiteralPath "$rest/$name" -PathType Leaf)) {
        throw "REST package file missing: $rest/$name"
    }
}
$plannedWriter = Join-Path $source $writerRelative
if ($plannedWriter -notin $files.FullName) { throw "REST writer is outside the copy plan: $plannedWriter" }
$originalExtra = "$source\extra_model_paths.yaml"
if ((Test-Path -LiteralPath $originalExtra -PathType Leaf) -and $originalExtra -notin $p.ComfyExtraModelConfigs) {
    Write-Warning "Review $originalExtra and preserve applicable model paths in ComfyExtraModelConfigs. The shared file is not copied."
}
foreach ($path in $p.ComfyExtraModelConfigs) {
    if (Select-String -LiteralPath $path -Pattern '\bcustom_nodes\b' -Quiet) {
        throw "Use a reviewed model-only YAML without custom_nodes entries: $path"
    }
}
$bytes = ($files | Measure-Object Length -Sum).Sum
[pscustomobject]@{ Destination = $target; Files = $files.Count; Bytes = $bytes; MiB = [math]::Round($bytes / 1MB, 1) }
if ($PlanOnly) { return }

$reviewed = "$root/staging/08-runtime/routes.py"
$python = "$($p.Comfy)\python_embeded\python.exe"
& $python -I -S "$PSScriptRoot/check-comfy-rest.py" $rest $reviewed
if ($LASTEXITCODE -ne 0) { throw 'REST compatibility check failed. No private code tree was created.' }
$writer = [IO.File]::ReadAllText($reviewed).Replace(
    'C:\HavenExample\OpenWebUI\Haven\data\haven_progress_jobs', "$private\haven_progress_jobs")
foreach ($file in $files) {
    $relative = [IO.Path]::GetRelativePath($source,$file.FullName)
    $destination = Join-Path $target $relative
    [void][IO.Directory]::CreateDirectory((Split-Path -Parent $destination))
    if ($relative -eq $writerRelative) {
        [IO.File]::WriteAllText($destination,$writer)
    } else {
        [IO.File]::Copy($file.FullName,$destination)
    }
}
Write-Host "Provisioned $target. Set ComfyCode to this directory before enabling NativeProgress."
