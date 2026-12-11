[CmdletBinding()]
param([string]$Python = 'python')

$ErrorActionPreference = 'Stop'
$repository = Split-Path -Parent $PSScriptRoot
$environment = Join-Path $repository 'build\genn-env'
$interpreter = Join-Path $environment 'Scripts\python.exe'
if (-not $env:CUDA_PATH -or -not (Test-Path (Join-Path $env:CUDA_PATH 'bin\nvcc.exe'))) {
    throw 'Install the NVIDIA CUDA toolkit and set CUDA_PATH.'
}
$vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
if (-not (Test-Path -LiteralPath $vswhere)) { throw 'Install Visual Studio Build Tools with Desktop development with C++.' }
$vs = & $vswhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (-not $vs) { throw 'The x64 MSVC build tools are required.' }
$vcvars = Join-Path $vs 'VC\Auxiliary\Build\vcvars64.bat'
$toolchain = & cmd /c "`"$vcvars`" >nul && set"
if ($LASTEXITCODE -ne 0) { throw 'Unable to initialize the x64 MSVC toolchain.' }
foreach ($line in $toolchain) {
    if ($line -match '^([^=]+)=(.*)$' -and $matches[1] -ine 'Path') {
        $name, $value = $matches[1], $matches[2]
        # Windows PowerShell removes empty variables when reassigning them.
        # Apply the toolchain changes without rewriting unrelated inherited settings.
        if ($value.Length -gt 0 -and $value -cne [Environment]::GetEnvironmentVariable($name, 'Process')) {
            [Environment]::SetEnvironmentVariable($name, $value, 'Process')
        }
    }
}
$compilerPath = $toolchain | Where-Object { $_ -match '^Path=' } | Select-Object -First 1
[Environment]::SetEnvironmentVariable('Path', $null, 'Process')
[Environment]::SetEnvironmentVariable('PATH', ($compilerPath -replace '^[^=]+=', ''), 'Process')

if (-not (Test-Path $interpreter)) {
    $venvArgs = @('-m', 'venv')
    if (Test-Path -LiteralPath (Join-Path $repository 'runtime\python.exe')) {
        $venvArgs += '--system-site-packages'
    }
    & $Python @venvArgs $environment
    if ($LASTEXITCODE -ne 0) { throw 'Unable to create the GeNN environment.' }
}
# Use the same tagged checkout as the validated native build.
$sourceParent = Join-Path $repository 'build\pygenn-src-parent'
$source = Join-Path $sourceParent 'genn'
$revision = '8ee7a1a934246f8345e27b6936443a085e8e522a'
if (-not (Test-Path -LiteralPath $source)) {
    New-Item -ItemType Directory -Force -Path $sourceParent | Out-Null
    & git clone --quiet --depth 1 --branch 5.5.0 https://github.com/genn-team/genn.git $source
    if ($LASTEXITCODE -ne 0) { throw 'Could not download GeNN 5.5.0.' }
}
$checkedOut = & git -C $source rev-parse HEAD
if ($LASTEXITCODE -ne 0 -or $checkedOut -ne $revision) {
    throw "Expected GeNN $revision in $source"
}
& $interpreter -m pip install $source
if ($LASTEXITCODE -ne 0) { throw 'PyGeNN installation failed.' }
& $interpreter -c 'import pygenn; from pygenn import cuda_backend; from importlib.metadata import version; print(version("pygenn"))'
if ($LASTEXITCODE -ne 0) { throw 'PyGeNN CUDA bindings could not be loaded.' }
[IO.File]::WriteAllText((Join-Path $environment 'network-studio-ready'), $revision)
