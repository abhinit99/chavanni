#Requires -Version 7.4
[CmdletBinding()]
param(
    [switch] $SkipFrontend,
    [string] $OutputDir = (Join-Path $PSScriptRoot '..\..\dist\windows')
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
if (-not $IsWindows -or [Runtime.InteropServices.RuntimeInformation]::OSArchitecture -ne 'X64') {
    throw 'Build the Windows ZIP on Windows x64.'
}

$output = [IO.Path]::GetFullPath($OutputDir, $PWD.Path)
$stage = $null
Push-Location (Join-Path $PSScriptRoot '..\..')
try {
    if (-not $SkipFrontend) {
        pnpm --dir frontend build
        if ($LASTEXITCODE) { throw 'Frontend build failed.' }
    }
    foreach ($file in 'index.html', '.vite\manifest.json', 'THIRD_PARTY_NOTICES.md') {
        if (-not (Test-Path -LiteralPath "src\chavanni\web\static\$file" -PathType Leaf)) {
            throw "Missing frontend asset: $file. Build the production frontend first."
        }
    }

    $source = uv python find --system --managed-python 3.12
    $version = & $source -I -B -c "import tomllib; print(tomllib.load(open('pyproject.toml', 'rb'))['project']['version'])"
    if ($version -notmatch '^[0-9]+\.[0-9]+\.[0-9]+$') { throw 'Invalid project version.' }
    $name = "Chavanni-$version-windows-x64"
    $stage = [IO.Directory]::CreateTempSubdirectory('chavanni-build-').FullName
    $bundle = Join-Path $stage $name
    $runtime = Join-Path $bundle 'python'
    $python = Join-Path $runtime 'python.exe'
    $wheels = Join-Path $stage 'wheels'
    $requirements = Join-Path $stage 'requirements.txt'
    $icon = Join-Path $stage 'Chavanni.ico'

    Write-Host "Building $name"
    uv export --locked --no-dev --no-emit-project --output-file $requirements --quiet
    uv build --wheel --out-dir $wheels

    # Copy only the managed interpreter and stdlib, never a venv or the builder's packages.
    & $source -I -B -c @'
import platform, shutil, sys
from pathlib import Path

if (sys.version_info[:2] != (3, 12) or platform.machine() != "AMD64"
        or sys.maxsize <= 2**32 or sys.prefix != sys.base_prefix):
    raise SystemExit("Expected standalone CPython 3.12 x64.")
root = Path(sys.executable).resolve().parent
dest = Path(sys.argv[1])
dest.mkdir(parents=True)
for name in ("python.exe", "python3.dll", "python312.dll", "vcruntime140.dll",
             "vcruntime140_1.dll", "LICENSE.txt"):
    shutil.copy2(root / name, dest / name)
skip = shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", "site-packages", "EXTERNALLY-MANAGED",
                              "ensurepip", "idlelib", "tkinter", "turtledemo", "_tkinter.pyd",
                              "tk86t.dll", "tcl86t.dll")
for folder in ("DLLs", "Lib"):
    shutil.copytree(root / folder, dest / folder, ignore=skip)
'@ $runtime

    uv pip install --python $python --link-mode=copy --no-deps -r $requirements
    # Install by version, not a wheel path: direct_url.json must not point to the build machine.
    uv pip install --python $python --link-mode=copy --no-deps --no-index --find-links $wheels "chavanni==$version"
    uv pip check --python $python
    @('.', 'DLLs', 'Lib', 'Lib\site-packages', 'import site') |
        Set-Content -LiteralPath "$runtime\python312._pth" -Encoding ascii

    magick -background none -density 96 'desktop\assets\chavanni-icon.svg' `
        -define 'icon:auto-resize=256,128,64,48,32,24,16' $icon
    dotnet msbuild "$PSScriptRoot\Chavanni.csproj" -nologo -verbosity:minimal -warnAsError `
        -p:Configuration=Release "-p:ApplicationIcon=$icon" "-p:OutputPath=$stage\launcher\" `
        "-p:BaseIntermediateOutputPath=$stage\obj\"
    Copy-Item -LiteralPath "$stage\launcher\Chavanni.exe", 'LICENSE', 'THIRD_PARTY_NOTICES.md' -Destination $bundle

    # Check the installed wheel, not the checkout. Do not start a server or open a ledger.
    & $python -I -B -X utf8 -c @'
import sys
from pathlib import Path
from zoneinfo import ZoneInfo
import win32job
from chavanni import __version__
from chavanni.cli.start import check_frontend_built
from chavanni.core.install_kind import install_kind
from chavanni.core.ledger.fmv_2018 import listed_fmv_2018

if __version__ != sys.argv[1] or install_kind() != "app":
    raise SystemExit("Unexpected Chavanni build or installation type.")
if not check_frontend_built().is_relative_to(Path(sys.prefix)):
    raise SystemExit("The frontend must be in the bundled interpreter.")
if not listed_fmv_2018():
    raise SystemExit("The bundled valuation table failed verification. Check Git line endings.")
ZoneInfo("Asia/Kolkata")
'@ $version

    $zip = Join-Path $stage "$name.zip"
    & $source -I -B -c @'
import sys, zipfile
from pathlib import Path

root = Path(sys.argv[1])
with zipfile.ZipFile(sys.argv[2], "x", compression=zipfile.ZIP_DEFLATED) as archive:
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        # Console entry points contain absolute paths. The launcher uses python.exe -m.
        if rel.parts[:2] == ("python", "Scripts") or "__pycache__" in rel.parts:
            continue
        if path.is_file() and path.suffix not in (".pyc", ".pyo"):
            archive.write(path, path.relative_to(root.parent))
'@ $bundle $zip

    $digest = (Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash.ToLowerInvariant()
    "$digest  $name.zip" | Set-Content -LiteralPath "$zip.sha256" -Encoding ascii
    [void][IO.Directory]::CreateDirectory($output)
    Move-Item -LiteralPath $zip, "$zip.sha256" -Destination $output -Force
    Write-Host "Created $output\$name.zip and $name.zip.sha256"
}
finally {
    Pop-Location
    if ($null -ne $stage) {
        [IO.Directory]::Delete($stage, $true)
    }
}
