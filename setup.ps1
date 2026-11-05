# setup.ps1 - build everything this project needs inside its own folder.
# Needs: uv (https://docs.astral.sh/uv/), an NVIDIA driver with CUDA 13.4+, and internet access.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$root = $PSScriptRoot
$llamaBuild = 'b12125'
$llamaBase = "https://github.com/ggml-org/llama.cpp/releases/download/$llamaBuild"
$ffmpegVersion = '8.0.1'
$ffmpegZip = "https://github.com/GyanD/codexffmpeg/releases/download/$ffmpegVersion/ffmpeg-$ffmpegVersion-essentials_build.zip"

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    throw 'uv not found. Install it first: https://docs.astral.sh/uv/getting-started/installation/'
}

function Expand-Url($url, $dest) {
    $zip = Join-Path $env:TEMP ([IO.Path]::GetRandomFileName() + '.zip')
    Write-Host "Downloading $url"
    Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $zip
    Expand-Archive -Path $zip -DestinationPath $dest -Force
    Remove-Item $zip -Force
}

$python = Join-Path $root 'venv\Scripts\python.exe'
if (-not (Test-Path $python)) {
    uv venv --python 3.12 (Join-Path $root 'venv')
    if ($LASTEXITCODE -ne 0) { throw 'uv venv failed' }
}
uv pip install --python $python --index-strategy unsafe-best-match -r (Join-Path $root 'requirements.txt')
if ($LASTEXITCODE -ne 0) { throw 'pip install failed' }

$llamaDir = Join-Path $root 'tools\llama.cpp'
if (-not (Test-Path (Join-Path $llamaDir 'llama-server.exe'))) {
    Expand-Url "$llamaBase/llama-$llamaBuild-bin-win-cuda-13.4-x64.zip" $llamaDir
    Expand-Url "$llamaBase/cudart-llama-bin-win-cuda-13.4-x64.zip" $llamaDir
}

$ffmpegDir = Join-Path $root 'tools\ffmpeg'
if (-not (Test-Path (Join-Path $ffmpegDir 'bin\ffmpeg.exe'))) {
    $tmp = Join-Path $env:TEMP ([IO.Path]::GetRandomFileName())
    Expand-Url $ffmpegZip $tmp
    New-Item -ItemType Directory -Force (Join-Path $ffmpegDir 'bin') | Out-Null
    Get-ChildItem $tmp -Recurse -Filter 'ffmpeg.exe' | Copy-Item -Destination (Join-Path $ffmpegDir 'bin')
    Remove-Item $tmp -Recurse -Force
}

Write-Host 'Setup complete. Start the player with run.bat'
