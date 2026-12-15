# Installs the locked NumPy built with no compiled CPU baseline. NumPy's runtime
# dispatch still selects SIMD kernels on CPUs that have them. A wheel already in
# WheelDir for the locked version is reused, otherwise the sdist is built into it
param(
    [Parameter(Mandatory)] [string] $WheelDir
)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true

$numpy = uv run --no-sync python "$PSScriptRoot/locked_numpy.py" | ConvertFrom-Json
New-Item -ItemType Directory -Force -Path $WheelDir | Out-Null
$wheel = Get-ChildItem -Path $WheelDir -Filter "numpy-$($numpy.version)-*.whl" | Select-Object -First 1

if ($wheel) {
    Write-Host "Using cached NumPy $($numpy.version) wheel: $($wheel.Name)"
} else {
    # Drop wheels for older locked versions so the cache doesn't grow
    Get-ChildItem -Path $WheelDir -Filter 'numpy-*.whl' | Remove-Item

    $sdist = Join-Path $env:RUNNER_TEMP (Split-Path $numpy.sdist_url -Leaf)
    Invoke-WebRequest -Uri $numpy.sdist_url -OutFile $sdist
    $actualSha256 = (Get-FileHash -Algorithm SHA256 $sdist).Hash.ToLowerInvariant()
    if ($actualSha256 -ne $numpy.sdist_sha256.ToLowerInvariant()) {
        throw "NumPy sdist hash mismatch: expected $($numpy.sdist_sha256), got $actualSha256"
    }

    # Build for the project's interpreter so the wheel tag matches its venv
    $python = uv run --no-sync python -c 'import sys; print(sys.executable)'
    uv build --wheel --python $python --out-dir $WheelDir `
        --config-setting 'setup-args=-Dcpu-baseline=none' `
        $sdist
    $wheel = Get-ChildItem -Path $WheelDir -Filter "numpy-$($numpy.version)-*.whl" | Select-Object -First 1
    if (-not $wheel) {
        throw "Could not find the NumPy $($numpy.version) wheel after building it."
    }
}

uv pip install --reinstall --no-deps $wheel.FullName
uv run --no-sync python -c 'import numpy; numpy.show_runtime()'
# Keep later uv run steps from reinstalling the locked wheel
'UV_NO_SYNC=1' | Out-File -FilePath $env:GITHUB_ENV -Append -Encoding utf8
