param([string]$Tag = 'v2026.12.11', [string]$Output = '', [string]$ReleaseDirectory = '', [string]$RuntimePython = 'python', [string]$DependencyCache = '')
$ErrorActionPreference = 'Stop'
$taskRoot = Split-Path -Parent $PSScriptRoot
if ($Tag -notmatch '^v[0-9][0-9A-Za-z._-]*$') { throw 'Invalid release tag' }
$taskCommit = (& git -C $taskRoot rev-parse HEAD).Trim()
if ($LASTEXITCODE -ne 0) { throw 'Cannot resolve source commit' }
$taskDirty = & git -C $taskRoot status --porcelain --untracked-files=no
if ($LASTEXITCODE -ne 0 -or $taskDirty) { throw 'Commit tracked source changes before packaging' }
$taskOut = if ($Output) { [IO.Path]::GetFullPath($Output) } else { Join-Path $taskRoot 'build\packages' }
$taskBinaries = if ($ReleaseDirectory) { [IO.Path]::GetFullPath($ReleaseDirectory) } else { Join-Path $taskRoot 'build\Release' }
if (-not $DependencyCache) { $DependencyCache = Join-Path $taskRoot 'build\release-dependencies' }
$taskName = "network-studio-$Tag-windows-x64"
$taskStage = Join-Path $taskOut $taskName
$taskApps = Join-Path $taskStage 'build\Release'
$taskZip = Join-Path $taskOut ($taskName + '.zip')
foreach ($path in @($taskStage, $taskZip, (Join-Path $taskOut 'SHA256SUMS.txt'), (Join-Path $taskOut 'BUILD_INFO.json'))) {
    if (Test-Path -LiteralPath $path) { throw 'Choose a fresh package output directory' }
}
$executables = @('network_studio.exe','network_studio_cli.exe','network_studio_population.exe')
$stamp = Join-Path $taskBinaries 'studio_models\version.txt'
if (-not (Test-Path -LiteralPath $stamp) -or (Get-Content -Raw -LiteralPath $stamp).Trim() -ne $taskCommit) {
    throw 'Rebuild this commit before packaging: the model runtime stamp differs from HEAD.'
}
$taskBuildJson = & (Join-Path $taskBinaries 'network_studio_cli.exe') --package-build-info
if ($LASTEXITCODE -ne 0) { throw 'CLI build metadata failed' }
$taskBuild = ($taskBuildJson -join [Environment]::NewLine) | ConvertFrom-Json
New-Item -ItemType Directory -Path $taskApps -Force | Out-Null
foreach ($name in $executables) {
    Copy-Item -LiteralPath (Join-Path $taskBinaries $name) -Destination $taskApps
}

# Use the tracked distribution inputs. A developer checkout can also hold private runs, caches and drafts.
$paths = @('launch.cmd','examples','docs','neuroanimat/examples','neuroanimat/images','neuroanimat/README_RU.md',
           'neuroanimat/REPORT_RU.md','neuroanimat/run_demo.py','neuroanimat/verify_demo.py',
           'neuroanimat/migrate_activity_checkpoint.py','studio_models')
$assets = & git -c core.quotepath=false -C $taskRoot ls-files -- $paths
if ($LASTEXITCODE -ne 0 -or -not $assets) { throw 'Unable to list tracked release assets' }
$utf8 = New-Object Text.UTF8Encoding($false)
foreach ($relative in $assets) {
    if ($relative -in @('studio_models/.gitattributes','studio_models/install.cmake')) { continue }
    $isModel = $relative.StartsWith('studio_models/')
    $source = if ($isModel) { Join-Path $taskBinaries $relative } else { Join-Path $taskRoot $relative }
    $target = if ($isModel) { Join-Path $taskApps $relative } else { Join-Path $taskStage $relative }
    New-Item -ItemType Directory -Path (Split-Path -Parent $target) -Force | Out-Null
    if ($relative -in @('docs/INSTALL_RU.md','docs/USER_GUIDE_RU.md')) {
        $contents = [IO.File]::ReadAllText($source).Replace('](../studio_models/','](../build/Release/studio_models/')
        [IO.File]::WriteAllText($target, $contents, $utf8)
    } else {
        Copy-Item -LiteralPath $source -Destination $target
    }
}
Copy-Item -LiteralPath $stamp -Destination (Join-Path $taskApps 'studio_models\version.txt')
foreach ($name in @('THIRD_PARTY_NOTICES.txt','setup-gpu.cmd')) {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot $name) -Destination $taskStage
}
Copy-Item -LiteralPath (Join-Path $PSScriptRoot "$Tag.md") -Destination (Join-Path $taskStage 'docs\RELEASE_RU.md')
$readme = [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'WINDOWS_RU.md')).Replace('{{tag}}',$Tag)
[IO.File]::WriteAllText((Join-Path $taskStage 'README.md'), $readme, $utf8)

$runtimeJson = & $RuntimePython -I (Join-Path $PSScriptRoot 'windows_runtime.py') (Join-Path $taskApps 'runtime') $DependencyCache
if ($LASTEXITCODE -ne 0) { throw 'Could not stage the portable Python/Tk/NumPy runtime' }
$taskMetadata = [ordered]@{
    release=$Tag; source_commit=$taskCommit; repository='https://github.com/NikitaKonstantinovich/network-studio'
    platform='Windows x64'; packaged_utc=(Get-Date).ToUniversalTime().ToString('o'); numerical_build=$taskBuild
    model_runtime=(($runtimeJson -join [Environment]::NewLine) | ConvertFrom-Json); optional_gpu_backend='GeNN 5.5.0'
    executables=@(foreach ($name in $executables) {
        [ordered]@{path=('build/Release/' + $name); sha256=(Get-FileHash -LiteralPath (Join-Path $taskApps $name) -Algorithm SHA256).Hash.ToLowerInvariant()}
    })
}
[IO.File]::WriteAllText((Join-Path $taskStage 'BUILD_INFO.json'), ($taskMetadata | ConvertTo-Json -Depth 10), $utf8)
$taskLines = Get-ChildItem -LiteralPath $taskStage -Recurse -File -Force | Sort-Object FullName | ForEach-Object {
    $relative = $_.FullName.Substring($taskStage.Length+1).Replace('\','/')
    (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant() + '  ' + $relative
}
[IO.File]::WriteAllLines((Join-Path $taskStage 'CHECKSUMS.sha256'), [string[]]$taskLines, $utf8)
Add-Type -AssemblyName System.IO.Compression.FileSystem
[IO.Compression.ZipFile]::CreateFromDirectory($taskStage, $taskZip, [IO.Compression.CompressionLevel]::Optimal, $true)
Copy-Item -LiteralPath (Join-Path $taskStage 'BUILD_INFO.json') -Destination (Join-Path $taskOut 'BUILD_INFO.json')
@($taskZip,(Join-Path $taskOut 'BUILD_INFO.json')) | ForEach-Object {
    (Get-FileHash -LiteralPath $_ -Algorithm SHA256).Hash.ToLowerInvariant() + '  ' + [IO.Path]::GetFileName($_)
} | Set-Content -LiteralPath (Join-Path $taskOut 'SHA256SUMS.txt') -Encoding ascii
Write-Output $taskZip
