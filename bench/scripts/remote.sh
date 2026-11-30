#!/usr/bin/env bash
# Drive duet-bench on the nodes from this MacBook over SSH. Works with Linux, macOS and Windows nodes
# (Windows: the built-in OpenSSH server; commands run through PowerShell).
#
#   scripts/remote.sh check  <host>...   SSH reachable? OS, CPU, GPU, tools present
#   scripts/remote.sh sync   <host>...   copy this checkout to <host>:~/duet-bench (no GitHub auth needed)
#   scripts/remote.sh setup  <host>...   run the node's setup script (Linux / macOS / Windows)
#   scripts/remote.sh quick  <host>...   start a quick run in the background (≈5 min)
#   scripts/remote.sh full   <host>...   start a full run in the background (tens of minutes)
#   scripts/remote.sh status <host>...   is it running? last lines of the log
#   scripts/remote.sh fetch  <host>...   copy the node's results/ back into ./results
#
# <host> is an ssh destination: an alias from ~/.ssh/config (forge, mini) or user@address.
# Runs are detached, so they keep going if this MacBook sleeps or disconnects.
set -euo pipefail
cd "$(dirname "$0")/.."

REMOTE_DIR="duet-bench"
SSH_OPTS=(-o BatchMode=yes -o ConnectTimeout=20 -o StrictHostKeyChecking=accept-new -o ControlMaster=auto
          -o ControlPersist=120 -o "ControlPath=$HOME/.ssh/duetbench-%r@%h:%p")
# Non-interactive SSH shells skip login profiles, so add the usual tool locations explicitly.
PATH_FIX='export PATH="$HOME/.local/bin:$HOME/.cargo/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"'

label_of() { echo "${1##*@}" | cut -d. -f1; }   # forge, mini, or the bare hostname

# POSIX node: run a shell command line.
rsh() { local host=$1; shift; ssh "${SSH_OPTS[@]}" "$host" "$PATH_FIX; $*"; }

# Windows node: run a PowerShell script, sent base64-encoded so no quoting survives cmd.exe.
rps() {
  local host=$1 script=$2 b64
  # try/catch turns PowerShell errors into plain text and a non-zero exit (otherwise they arrive as CLIXML).
  script="\$ProgressPreference='SilentlyContinue'; \$ErrorActionPreference='Stop'; Set-Location \$HOME
[Console]::OutputEncoding = [Text.Encoding]::UTF8
try { $script
} catch { [Console]::Error.WriteLine('ERROR: ' + \$_.Exception.Message); exit 1 }"
  b64=$(printf '%s' "$script" | iconv -f UTF-8 -t UTF-16LE | base64 | tr -d '\n')
  ssh "${SSH_OPTS[@]}" "$host" "powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand $b64"
}

is_windows() { ssh "${SSH_OPTS[@]}" "$1" ver 2>/dev/null | grep -qi "windows"; }

cmd=${1:-}; shift || true
[[ -n "$cmd" && $# -gt 0 ]] || { sed -n '2,15p' "$0"; exit 2; }

for host in "$@"; do
  label=$(label_of "$host")
  if is_windows "$host"; then os=windows; else os=posix; fi
  echo "── $host ($cmd · $os)"

  if [[ $os == windows ]]; then
    case "$cmd" in
      check)
        rps "$host" '
          $os = Get-CimInstance Win32_OperatingSystem; $cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
          "os:   $($os.Caption) $($os.Version)"; "host: $env:COMPUTERNAME"
          "cpu:  $($cpu.Name.Trim()), $([math]::Round($os.TotalVisibleMemorySize/1MB)) GB"
          if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) { "gpu:  $(nvidia-smi --query-gpu=name,driver_version --format=csv,noheader)" } else { "gpu:  nvidia-smi not found" }
          $line = ""; foreach ($t in "uv","python","cargo","clang","gcc","node","npm","git","docker","rg","zstd","pwsh") {
            if (Get-Command $t -ErrorAction SilentlyContinue) { $line += "  OK $t" } else { $line += "  -- $t" } }; $line'
        ;;
      sync)
        rps "$host" "New-Item -ItemType Directory -Force '$REMOTE_DIR\\results' | Out-Null; foreach (\$p in 'duetbench','scripts') { Remove-Item -Recurse -Force \"$REMOTE_DIR\\\$p\" -ErrorAction SilentlyContinue }"
        COPYFILE_DISABLE=1 tar -czf - --exclude .venv --exclude .work --exclude .cache --exclude results \
          --exclude hosts.toml --exclude .git --exclude '__pycache__' --exclude '*.egg-info' . \
          | ssh "${SSH_OPTS[@]}" -o ControlPath=none "$host" "tar -xzf - -C $REMOTE_DIR"
        echo "synced to %USERPROFILE%\\$REMOTE_DIR"
        ;;
      setup)
        rps "$host" "Set-Location '$REMOTE_DIR'; & .\\scripts\\setup_windows.ps1"
        ;;
      quick|full)
        flag=$([ "$cmd" = quick ] && echo "--quick" || echo "")
        # Win32_Process.Create starts the run outside the SSH session, so it survives the disconnect.
        rps "$host" "
          \$d = Join-Path \$HOME '$REMOTE_DIR'
          if (Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | Where-Object { \$_.CommandLine -match 'duetbench run' }) { throw 'a run is already in progress' }
          \$cmd = 'cmd.exe /c \"\"' + \$d + '\\.venv\\Scripts\\python.exe\" -m duetbench run $flag --label $label > results\\run-$label-$cmd.log 2>&1\"'
          \$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = \$cmd; CurrentDirectory = \$d }
          if (\$r.ReturnValue -ne 0) { throw \"could not start run (\$(\$r.ReturnValue))\" }
          \"started (pid \$(\$r.ProcessId)): \$d\\results\\run-$label-$cmd.log\""
        ;;
      status)
        rps "$host" "
          if (Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | Where-Object { \$_.CommandLine -match 'duetbench run' }) { '● running' } else { '○ idle' }
          \$log = Get-ChildItem '$REMOTE_DIR\\results\\run-*.log' -ErrorAction SilentlyContinue | Sort-Object LastWriteTime | Select-Object -Last 1
          if (\$log) { \"log: \$(\$log.Name)\"; Get-Content \$log.FullName -Tail 8 -Encoding UTF8 }"
        ;;
      fetch)
        mkdir -p results
        # -k: never overwrite local files (they may hold merged re-runs)
        ssh "${SSH_OPTS[@]}" -o ControlPath=none "$host" "tar -czf - -C $REMOTE_DIR/results ." | tar -xzkf - -C results 2>/dev/null || true
        ls -t results/*.json 2>/dev/null | head -5
        ;;
      *) echo "unknown command: $cmd"; exit 2 ;;
    esac
    continue
  fi

  case "$cmd" in
    check)
      rsh "$host" 'echo "os:   $(uname -sr)"; echo "host: $(hostname)";
        if [ "$(uname)" = Darwin ]; then echo "cpu:  $(sysctl -n machdep.cpu.brand_string), $(($(sysctl -n hw.memsize)/1073741824)) GB";
        else echo "cpu:  $(grep -m1 "model name" /proc/cpuinfo | cut -d: -f2 | xargs), $(free -g | awk "/Mem:/{print \$2}") GB";
             command -v nvidia-smi >/dev/null && echo "gpu:  $(nvidia-smi --query-gpu=name,driver_version --format=csv,noheader)" || echo "gpu:  nvidia-smi not found"; fi
        for t in uv python3 cargo cc make node npm git docker swift rg zstd tmux; do
          command -v $t >/dev/null && printf "  ✓ %s" $t || printf "  – %s" $t; done; echo'
      ;;
    sync)
      rsync -az --delete -e "ssh ${SSH_OPTS[*]}" \
        --exclude .venv --exclude .work --exclude .cache --exclude results --exclude hosts.toml --exclude .git \
        --exclude '__pycache__' --exclude '*.egg-info' ./ "$host:$REMOTE_DIR/"
      rsh "$host" "mkdir -p $REMOTE_DIR/results && echo synced to \$HOME/$REMOTE_DIR"
      ;;
    setup)
      rsh "$host" "cd $REMOTE_DIR && if [ \"\$(uname)\" = Darwin ]; then scripts/setup_mac.sh; else scripts/setup_linux.sh; fi"
      ;;
    quick|full)
      flag=$([ "$cmd" = quick ] && echo "--quick" || echo "")
      log="results/run-$label-$cmd.log"
      rsh "$host" "cd $REMOTE_DIR && mkdir -p results && \
        if pgrep -f 'duetbench run' >/dev/null; then echo 'a run is already in progress'; exit 1; fi; \
        nohup .venv/bin/python -m duetbench run $flag --label $label > $log 2>&1 < /dev/null & \
        echo started: tail -f ~/$REMOTE_DIR/$log"
      ;;
    status)
      rsh "$host" "cd $REMOTE_DIR && (pgrep -f 'duetbench run' >/dev/null && echo '● running' || echo '○ idle'); \
        ls -t results/run-*.log 2>/dev/null | head -1 | xargs -I{} sh -c 'echo \"log: {}\"; tail -n 8 {}'"
      ;;
    fetch)
      mkdir -p results
      # --ignore-existing: never overwrite local files (they may hold merged re-runs)
      rsync -az --ignore-existing -e "ssh ${SSH_OPTS[*]}" --include '*.json' --include '*.log' --include 'cluster/***' --exclude '*' \
        "$host:$REMOTE_DIR/results/" results/
      ls -t results/*.json 2>/dev/null | head -5
      ;;
    *) echo "unknown command: $cmd"; exit 2 ;;
  esac
done
