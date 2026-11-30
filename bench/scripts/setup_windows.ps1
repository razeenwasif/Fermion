# Set up duet-bench on a Windows node (e.g. forge while it boots Windows).
# Usage (PowerShell, from the repo root):   .\scripts\setup_windows.ps1
#        $env:TORCH_INDEX = "cu128"; .\scripts\setup_windows.ps1   to pick a different CUDA wheel index
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)

$TorchIndex = if ($env:TORCH_INDEX) { $env:TORCH_INDEX } else { "cu128" }  # match your driver: pytorch.org/get-started

function Find-Uv {
    # WinGet installs uv behind a symlink in WinGet\Links, which cannot be launched from an SSH
    # session ("No application is associated..."), so resolve it to the real binary first.
    $link = Get-Item "$env:LOCALAPPDATA\Microsoft\WinGet\Links\uv.exe" -ErrorAction SilentlyContinue
    if ($link -and $link.Target) { return @($link.Target)[0] }
    foreach ($p in "$HOME\.local\bin\uv.exe", "$HOME\.cargo\bin\uv.exe") { if (Test-Path $p) { return $p } }
    $cmd = Get-Command uv -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    return $null
}

# Run a native program; native tools write progress to stderr, so judge success by the exit code only.
function Invoke-Native([string]$exe, [string[]]$arguments) {
    $old = $ErrorActionPreference; $ErrorActionPreference = "Continue"
    & $exe @arguments 2>&1 | ForEach-Object { "$_" }
    $code = $LASTEXITCODE; $ErrorActionPreference = $old
    if ($code -ne 0) { throw "$([IO.Path]::GetFileName($exe)) $($arguments -join ' ') failed with exit code $code" }
}

$uv = Find-Uv
if (-not $uv) { throw "uv not found. Install it with: winget install --id astral-sh.uv -e (then reconnect)" }
Write-Output "using uv: $uv"
if (-not (Get-Command nvidia-smi -ErrorAction SilentlyContinue)) { Write-Output "warning: nvidia-smi not found; GPU benches will skip" }

$py = ".venv\Scripts\python.exe"
Invoke-Native $uv @("venv", "--python", "3.12", "--allow-existing", ".venv")
Invoke-Native $uv @("pip", "install", "--python", $py, "torch", "torchvision", "--index-url", "https://download.pytorch.org/whl/$TorchIndex")
# Not on Windows: coremltools/mlx (macOS only), cuDF (Linux only), Ray clusters (Linux/macOS).
Invoke-Native $uv @("pip", "install", "--python", $py, "-e", ".[data,ci,cuda]")

foreach ($t in "cargo", "clang", "gcc", "node", "npm", "git", "docker", "rg", "zstd", "pwsh") {
    if (Get-Command $t -ErrorAction SilentlyContinue) { Write-Output "  OK $t" } else { Write-Output "  -- $t missing (optional)" }
}
Invoke-Native $py @("-c", "import torch; print('torch', torch.__version__, 'cuda', torch.cuda.is_available(), torch.cuda.get_device_name(0) if torch.cuda.is_available() else '')")
