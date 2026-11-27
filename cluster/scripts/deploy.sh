#!/usr/bin/env bash
# Deploy and run the Nexus cluster backend (from Duet) on the nodes from this Mac (Linux, macOS or Windows nodes).
#
#   scripts/deploy.sh token                         create ~/.duet/token here (shared secret for coordinator and agents)
#   scripts/deploy.sh install <host>...             copy the backend to <host>:~/nexus-cluster, create its venv, push the token
#   scripts/deploy.sh agent <host> <id> <role> <accent>   (re)start nexus-agent on <host>  (role: head|worker); it
#                                                   starts at login (LaunchAgent on macOS, scheduled task on Windows,
#                                                   systemd user service on Linux: at boot once lingering is on)
#   scripts/deploy.sh here <id> <accent>            make this Mac a worker: install to ~/nexus-cluster and run
#                                                   nexus-agent as a LaunchAgent (starts at login; `here-stop` removes it)
#   scripts/deploy.sh coordinator <host> <cluster.toml> <firebase-key.json>
#                                                   replace duet-server with nexus-coordinator on <host> (macOS/Linux),
#                                                   with the Firestore bridge to the Nexus apps
#   scripts/deploy.sh server <host> <cluster.toml>  the coordinator without the bridge (Duet.app only)
#   scripts/deploy.sh llama <host>...               install llama.cpp's official prebuilt release into ~/.duet/bin/llama.cpp
#   scripts/deploy.sh all [--force] [<coordinator host>]
#                                                   install and restart every node in the coordinator's cluster.toml,
#                                                   then the coordinator (default host: mini); skips nodes that are off
#   scripts/deploy.sh revive-keys [<coordinator host>]
#                                                   let the coordinator start stopped agents (Start agent in Fleet):
#                                                   a key each node accepts only for scripts/start-agent.*
#   scripts/deploy.sh openrouter-key [--remove] [<coordinator host>]
#                                                   store your OpenRouter key on the coordinator (asked for, never shown),
#                                                   for OpenRouter models through the one endpoint (server/gateway.py)
#   scripts/deploy.sh hf-token [--remove] [<node>]  store your Hugging Face token on a node (default forge; asked for,
#                                                   never shown), for gated repos such as Ideogram 4
#   scripts/deploy.sh app-env [<host>]              copy the app's Firebase settings (.env.local) to a node, for scripts/build-mac.sh
#   scripts/deploy.sh request-token [--remove] [<coordinator host>]
#                                                   a token that can only ask for jobs (tickets) and follow them, for agents
#   scripts/deploy.sh ideogram-key [--remove] [<coordinator host>]
#                                                   store your Ideogram API key on the coordinator (asked for, never
#                                                   shown), for Ideogram 4's magic prompt (server/magic_prompt.py)
#   scripts/deploy.sh diffuse <host>               Diffuse's image server environment on <host>: PyTorch (CUDA on
#                                                   NVIDIA), diffusers, and the models/checkpoints, loras, vae and
#                                                   upscalers folders (nexus_cluster/diffuse)
#   scripts/deploy.sh firewall <host> [<coordinator host>]
#                                                   (run it yourself: a firewall change) Windows Firewall rules for a
#                                                   node's Nexus ports: agent and image server from the coordinator only,
#                                                   model endpoint and rpc-server from the home network and Tailscale
#   scripts/deploy.sh status <host>...              is the agent / server running there? (and forge's task enabled?)
#   scripts/deploy.sh logs <host>                   tail the agent and server logs
set -euo pipefail
self="$(cd "$(dirname "$0")" && pwd)/$(basename "$0")"   # it calls itself from cluster/, where a relative $0 is wrong
cd "$(dirname "$self")/.."

DIR="nexus-cluster"
# State stays in ~/.duet (jobs.db, token, work/, models/) so the coordinator takes over from duet-server
# with its history, and the agents already running from ~/duet keep working.
SSH_OPTS=(-o BatchMode=yes -o ConnectTimeout=20 -o StrictHostKeyChecking=accept-new -o ControlMaster=auto
          -o ControlPersist=120 -o "ControlPath=$HOME/.ssh/duet-%r@%h:%p")
PATH_FIX='export PATH="$HOME/.local/bin:$HOME/.cargo/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"'

rsh() { local host=$1; shift; ssh "${SSH_OPTS[@]}" "$host" "$PATH_FIX; $*"; }
rps() {  # PowerShell on a Windows node, base64-encoded so cmd.exe quoting cannot break it
  local host=$1 script b64
  script="\$ProgressPreference='SilentlyContinue'; \$ErrorActionPreference='Stop'; Set-Location \$HOME
[Console]::OutputEncoding = [Text.Encoding]::UTF8
\$env:Path = \"\$HOME\\.local\\bin;\$env:LOCALAPPDATA\\Microsoft\\WinGet\\Links;\$env:Path\"
try { $2
} catch { [Console]::Error.WriteLine('ERROR: ' + \$_.Exception.Message); exit 1 }"
  b64=$(printf '%s' "$script" | iconv -f UTF-8 -t UTF-16LE | base64 | tr -d '\n')
  ssh "${SSH_OPTS[@]}" "$host" "powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand $b64"
}
is_windows() {
  ssh "${SSH_OPTS[@]}" "$1" exit 0 >/dev/null 2>&1 || { echo "$1 is not reachable over SSH (asleep or off?)" >&2; exit 1; }
  ssh "${SSH_OPTS[@]}" "$1" ver 2>/dev/null | grep -qi windows
}
token_file="$HOME/.duet/token"
# Stop every earlier agent: its cmd.exe wrapper (holds the log open) and python processes (hold the port and venv).
WIN_STOP_AGENT="Get-CimInstance Win32_Process | Where-Object { \$_.CommandLine -match '(duet|nexus_cluster)\\.agent' -and \$_.ProcessId -ne \$PID } | ForEach-Object { Stop-Process -Id \$_.ProcessId -Force -ErrorAction SilentlyContinue }
        Start-Sleep -Seconds 1"

# (Re)start `python -m <module> <args>` on a macOS or Linux node, logging to ~/.duet/<name>.log.
# macOS runs it as a LaunchAgent in the login session: a process left behind by nohup loses
# Local Network access when the SSH session closes ("No route to host" to every LAN address).
start_posix() {
  local host=$1 name=$2 module=$3; shift 3
  local args="" a
  for a in "$@"; do args+="<string>$a</string>"; done
  if [[ $(rsh "$host" uname) == Darwin ]]; then
    rsh "$host" "label=com.razeenwasif.nexus.$name; plist=~/Library/LaunchAgents/\$label.plist
      # unload first (KeepAlive would restart a killed process), and wait: bootstrap fails while unloading
      launchctl bootout gui/\$(id -u)/\$label 2>/dev/null || true
      for i in 1 2 3 4 5 6 7 8 9 10; do launchctl print gui/\$(id -u)/\$label >/dev/null 2>&1 || break; sleep 0.5; done
      pkill -f '[-]m $module' || true
      mkdir -p ~/Library/LaunchAgents
      cat > \$plist <<EOF
<?xml version=\"1.0\" encoding=\"UTF-8\"?>
<!DOCTYPE plist PUBLIC \"-//Apple//DTD PLIST 1.0//EN\" \"http://www.apple.com/DTDs/PropertyList-1.0.dtd\">
<plist version=\"1.0\"><dict>
  <key>Label</key><string>\$label</string>
  <key>ProgramArguments</key><array><string>\$HOME/$DIR/.venv/bin/python</string><string>-m</string><string>$module</string>$args</array>
  <key>WorkingDirectory</key><string>\$HOME/$DIR</string>
  <key>StandardOutPath</key><string>\$HOME/.duet/$name.log</string>
  <key>StandardErrorPath</key><string>\$HOME/.duet/$name.log</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
</dict></plist>
EOF
      : > ~/.duet/$name.log
      # RunAtLoad doesn't always fire on a bootstrap that follows a bootout: start it explicitly
      launchctl bootstrap gui/\$(id -u) \$plist && launchctl kickstart gui/\$(id -u)/\$label && sleep 3 && tail -1 ~/.duet/$name.log"
  else
    # Linux runs it as a systemd user service, restarted if it stops. Without lingering the user's systemd (and the
    # service) stops when their last session ends, this SSH one included, so it's turned on when allowed, or asked for.
    # Without systemd: nohup, which nothing restarts. pkill's pattern is anchored to a python command: this shell's own
    # command line holds "-m $module" too, and an unanchored match ends it.
    rsh "$host" "unit=nexus-$name.service; export XDG_RUNTIME_DIR=\${XDG_RUNTIME_DIR:-/run/user/\$(id -u)}
      if command -v systemctl >/dev/null && systemctl --user show-environment >/dev/null 2>&1; then
        systemctl --user stop \$unit 2>/dev/null || true
        pkill -f '^[^ ]*python[^ ]* -m $module' || true
        mkdir -p ~/.config/systemd/user ~/.duet
        cat > ~/.config/systemd/user/\$unit <<EOF
[Unit]
Description=Nexus $name

[Service]
WorkingDirectory=%h/$DIR
Environment=PATH=%h/.local/bin:%h/.cargo/bin:/usr/local/bin:/usr/bin:/bin
ExecStart=%h/$DIR/.venv/bin/python -m $module $*
StandardOutput=append:%h/.duet/$name.log
StandardError=append:%h/.duet/$name.log
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
EOF
        : > ~/.duet/$name.log
        systemctl --user daemon-reload && systemctl --user enable -q \$unit && systemctl --user start \$unit && sleep 3 && tail -1 ~/.duet/$name.log
        loginctl enable-linger 2>/dev/null || true
        loginctl show-user \$(id -un) -p Linger 2>/dev/null | grep -q yes \
          || echo \"NOT LINGERING: $name stops when you log out of \$(hostname). Once, on it: sudo loginctl enable-linger \$(id -un)\"
      else
        pkill -f '^[^ ]*python[^ ]* -m $module' || true; cd $DIR && setsid nohup .venv/bin/python -m $module $* > ~/.duet/$name.log 2>&1 < /dev/null & sleep 3; tail -1 ~/.duet/$name.log
      fi"
  fi
}

# The nodes in the coordinator's cluster.toml, one per line: id role accent ssh-host url-host. The SSH host (from
# this Mac) is the node's `ssh = "…"` if set; the coordinator's host for an agent it reaches on 127.0.0.1; `here`
# for this Mac; otherwise its id.
cluster_nodes() {
  local coord=$1 toml
  toml=$(rsh "$coord" "cat ~/.duet/cluster.toml") || { echo "can't read ~/.duet/cluster.toml on $coord" >&2; return 1; }
  printf '%s' "$toml" | python3 -c '
import sys, tomllib, urllib.parse
coord, me = sys.argv[1], sys.argv[2].lower()
nodes = tomllib.loads(sys.stdin.read()).get("node", [])
if not nodes:
    sys.exit("no [[node]] entries in the coordinator\x27s cluster.toml")
for n in nodes:
    host = (urllib.parse.urlparse(n["url"]).hostname or "").lower()
    ssh = n.get("ssh") or (coord if host in ("127.0.0.1", "localhost") else "here" if host in (me, me + ".local") else n["id"])
    print(n["id"], n.get("role", "worker"), n.get("accent") or "neutral", ssh, host)' "$coord" "$(scutil --get LocalHostName 2>/dev/null || hostname -s)"
}

# Restart the coordinator with the bridge, on the cluster.toml and Firebase key already on <host>.
restart_coordinator() {
  local host=$1
  rsh "$host" "cd $DIR && uv pip install --python .venv/bin/python -q -e '.[bridge]'"
  start_posix "$host" coordinator nexus_cluster.server --firebase-credentials "\$HOME/.nexus/firebase-admin.json"
}

cmd=${1:-}; shift || true
case "$cmd" in
  token)
    mkdir -p "$HOME/.duet"; chmod 700 "$HOME/.duet"
    [[ -s $token_file ]] || { openssl rand -hex 24 > "$token_file"; chmod 600 "$token_file"; }
    echo "token at $token_file (paste it into Duet → Settings)"
    ;;

  install)
    [[ -s $token_file ]] || { echo "run: scripts/deploy.sh token"; exit 1; }
    for host in "$@"; do
      echo "── install $host"
      if is_windows "$host"; then
        # a running agent holds .venv\Scripts\python.exe open, and Windows will not let uv touch it
        rps "$host" "$WIN_STOP_AGENT
          New-Item -ItemType Directory -Force '$DIR', '.duet' | Out-Null; if (Test-Path '$DIR\\duet') { Remove-Item -Recurse -Force '$DIR\\duet' }"
        COPYFILE_DISABLE=1 tar -czf - --exclude .venv --exclude '__pycache__' --exclude '*.egg-info' --exclude .pytest_cache . \
          | ssh "${SSH_OPTS[@]}" -o ControlPath=none "$host" "tar -xzf - -C $DIR"
        ssh "${SSH_OPTS[@]}" -o ControlPath=none "$host" "powershell -NoProfile -Command \"\$input | Set-Content -NoNewline -Encoding ascii \$HOME\\.duet\\token\"" < "$token_file"
        rps "$host" "
          \$link = Get-Item \"\$env:LOCALAPPDATA\\Microsoft\\WinGet\\Links\\uv.exe\" -ErrorAction SilentlyContinue
          \$uv = if (\$link -and \$link.Target) { @(\$link.Target)[0] } else { (Get-Command uv).Source }
          Set-Location '$DIR'
          \$ErrorActionPreference = 'Continue'   # uv reports progress on stderr; judge by exit codes
          & \$uv venv --python 3.12 --allow-existing .venv 2>&1 | Out-Null
          if (\$LASTEXITCODE) { throw 'uv venv failed' }
          & \$uv pip install --python .venv\\Scripts\\python.exe -q -e . 2>&1 | ForEach-Object { \"\$_\" }
          if (\$LASTEXITCODE) { throw 'pip install failed' }
          'installed to ' + (Get-Location)"
      else
        rsync -az --delete -e "ssh ${SSH_OPTS[*]}" --exclude .venv --exclude '__pycache__' --exclude '*.egg-info' \
          --exclude .pytest_cache ./ "$host:$DIR/"
        rsh "$host" "mkdir -p ~/.duet && chmod 700 ~/.duet && cat > ~/.duet/token && chmod 600 ~/.duet/token" < "$token_file"
        rsh "$host" "cd $DIR && uv venv --python 3.12 --allow-existing .venv -q && uv pip install --python .venv/bin/python -q -e . && echo installed to \$PWD"
      fi
    done
    ;;

  agent)
    host=$1 id=$2 role=$3 accent=$4
    echo "── agent $id on $host"
    if is_windows "$host"; then
      # A scheduled task in the user's session: it starts at logon, and starting it from here leaves
      # nothing tied to this SSH session. Re-running replaces the task (and any earlier agent, Duet's too).
      # Elevated, like the agent started over SSH was: what SSH installs (llama.cpp) is readable by Administrators only.
      # Priority 4 is normal: a task's default of 7 means below-normal CPU, low disk and low memory priority, and jobs inherit them.
      rps "$host" "try { Stop-ScheduledTask -TaskName 'Nexus agent' } catch {}
        $WIN_STOP_AGENT
        \$d = Join-Path \$HOME '$DIR'
        \$argv = '/c \"\"' + \$d + '\\.venv\\Scripts\\python.exe\" -m nexus_cluster.agent --id $id --role $role --accent $accent > \"' + \$HOME + '\\.duet\\agent.log\" 2>&1\"'
        \$action = New-ScheduledTaskAction -Execute 'cmd.exe' -Argument \$argv -WorkingDirectory \$d
        \$trigger = New-ScheduledTaskTrigger -AtLogOn -User \$env:USERNAME
        \$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 5 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew -Priority 4
        \$principal = New-ScheduledTaskPrincipal -UserId \$env:USERNAME -LogonType Interactive -RunLevel Highest
        Register-ScheduledTask -TaskName 'Nexus agent' -Action \$action -Trigger \$trigger -Settings \$settings -Principal \$principal -Force | Out-Null
        Enable-ScheduledTask -TaskName 'Nexus agent' | Out-Null
        # Task Scheduler's history is off by default; with it on, a task that stops or is disabled leaves a record.
        & wevtutil set-log Microsoft-Windows-TaskScheduler/Operational /enabled:true 2>\$null
        Start-ScheduledTask -TaskName 'Nexus agent'
        Start-Sleep -Seconds 4
        \$p = Get-CimInstance Win32_Process | Where-Object { \$_.CommandLine -match 'nexus_cluster\\.agent' -and \$_.Name -eq 'python.exe' }
        if (-not \$p) { throw 'the Nexus agent task did not start (is anyone logged in on $host?) - see ~/.duet/agent.log' }
        'started (pid ' + @(\$p)[0].ProcessId + '), and at every logon (task: Nexus agent)'"
    else
      start_posix "$host" agent nexus_cluster.agent --id "$id" --role "$role" --accent "$accent"
    fi
    ;;

  here)
    # This Mac as a worker node, without SSH to itself. Same layout and LaunchAgent as start_posix.
    id=${1:?usage: deploy.sh here <id> <accent>} accent=${2:?usage: deploy.sh here <id> <accent>}
    [[ $(uname) == Darwin ]] || { echo "here is for macOS"; exit 1; }
    [[ -s $token_file ]] || { echo "run: scripts/deploy.sh token"; exit 1; }
    py=$(command -v python3.12 || true)
    [[ -n $py ]] || { echo "needs python3.12 on PATH (or uv)"; exit 1; }
    echo "── $id on this Mac"
    rsync -a --delete --exclude .venv --exclude '__pycache__' --exclude '*.egg-info' --exclude .pytest_cache ./ "$HOME/$DIR/"
    ( cd "$HOME/$DIR" && { [[ -x .venv/bin/python ]] || "$py" -m venv .venv; } && .venv/bin/pip install -q -e . )
    label=com.razeenwasif.nexus.agent plist=$HOME/Library/LaunchAgents/com.razeenwasif.nexus.agent.plist
    launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
    for i in 1 2 3 4 5 6 7 8 9 10; do launchctl print "gui/$(id -u)/$label" >/dev/null 2>&1 || break; sleep 0.5; done
    mkdir -p "$HOME/Library/LaunchAgents" "$HOME/.duet"
    cat > "$plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$label</string>
  <key>ProgramArguments</key><array><string>$HOME/$DIR/.venv/bin/python</string><string>-m</string><string>nexus_cluster.agent</string>
    <string>--id</string><string>$id</string><string>--role</string><string>worker</string><string>--accent</string><string>$accent</string></array>
  <key>WorkingDirectory</key><string>$HOME/$DIR</string>
  <!-- /usr/sbin has sysctl and ioreg, which the agent needs to see the chip and the Apple GPU -->
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>$(dirname "$py"):/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string></dict>
  <key>StandardOutPath</key><string>$HOME/.duet/agent.log</string>
  <key>StandardErrorPath</key><string>$HOME/.duet/agent.log</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
</dict></plist>
EOF
    : > "$HOME/.duet/agent.log"
    launchctl bootstrap "gui/$(id -u)" "$plist" && launchctl kickstart "gui/$(id -u)/$label" && sleep 3 && tail -1 "$HOME/.duet/agent.log"
    echo "Add it to the coordinator's cluster.toml: url = \"http://$(scutil --get LocalHostName).local:7421\". If macOS asks whether python may accept incoming connections, allow it."
    ;;

  here-stop)
    launchctl bootout "gui/$(id -u)/com.razeenwasif.nexus.agent" 2>/dev/null || true
    rm -f "$HOME/Library/LaunchAgents/com.razeenwasif.nexus.agent.plist"
    echo "stopped; this Mac is no longer a node (remove it from cluster.toml too)"
    ;;

  server)
    host=$1 cfg=$2
    echo "── coordinator (no bridge) on $host"
    rsh "$host" "cat > ~/.duet/cluster.toml" < "$cfg"
    start_posix "$host" coordinator nexus_cluster.server
    ;;

  coordinator)
    host=$1 cfg=$2 key=$3
    [[ -s $key ]] || { echo "no Firebase service-account key at $key"; exit 1; }
    echo "── coordinator on $host (replacing duet-server)"
    # Duet's server holds port 7420. Stop it, and park its LaunchAgent so it does not come back at the next
    # login (rollback: rename the .disabled plist back and `launchctl bootstrap` it).
    rsh "$host" "launchctl bootout gui/\$(id -u)/com.razeenwasif.duet.server 2>/dev/null || true; pkill -f '[-]m duet.server' || true
      p=~/Library/LaunchAgents/com.razeenwasif.duet.server.plist; [ -f \$p ] && mv \$p \$p.disabled || true"
    rsh "$host" "cat > ~/.duet/cluster.toml" < "$cfg"
    rsh "$host" "mkdir -p ~/.nexus && chmod 700 ~/.nexus && cat > ~/.nexus/firebase-admin.json && chmod 600 ~/.nexus/firebase-admin.json" < "$key"
    restart_coordinator "$host"
    ;;

  all)
    force=0; [[ ${1:-} == --force ]] && { force=1; shift; }
    coord=${1:-mini}
    [[ -s $token_file ]] || { echo "run: scripts/deploy.sh token"; exit 1; }
    addr=$(ssh -G "$coord" 2>/dev/null | awk '$1 == "hostname" { print $2; exit }')   # an SSH alias like mini isn't a DNS name
    nodes=$(cluster_nodes "$coord") || exit 1
    # Restarting an agent ends what it runs: refuse while jobs or a serve are running, unless --force.
    running=$(curl -s -m 5 -H "Authorization: Bearer $(cat "$token_file")" "http://$addr:7420/v1/jobs" 2>/dev/null \
      | python3 -c 'import sys, json
try: d = json.load(sys.stdin)
except Exception: sys.exit()
jobs = d.get("jobs", d) if isinstance(d, dict) else d
print(" ".join(j["id"] for j in jobs if isinstance(j, dict) and j.get("status") == "running"))' || true)
    if [[ -n $running && $force == 0 ]]; then
      echo "running now: $running. Restarting the agents would end them; wait, or pass --force."; exit 1
    fi
    skipped=()
    while read -r -u 3 id role accent ssh_host _url_host; do       # fd 3: ssh in the loop would read the list from stdin
      if [[ $ssh_host == here ]]; then "$self" here "$id" "$accent"; continue; fi
      if ! ssh "${SSH_OPTS[@]}" -o ConnectTimeout=8 "$ssh_host" exit 0 >/dev/null 2>&1; then
        echo "── $id ($ssh_host) is not reachable: skipped"; skipped+=("$id"); continue
      fi
      "$self" install "$ssh_host"
      "$self" agent "$ssh_host" "$id" "$role" "$accent"
    done 3<<< "$nodes"
    echo "── coordinator on $coord"
    printf '%s\n' "$nodes" | awk -v c="$coord" '$4 == c { found = 1 } END { exit !found }' || "$self" install "$coord"
    restart_coordinator "$coord"
    sleep 5
    curl -s -m 5 "http://$addr:7420/healthz" && echo
    (( ${#skipped[@]} == 0 )) || echo "skipped (offline): ${skipped[*]}. Run deploy.sh all again when they're back."
    "$self" revive-keys "$coord" || echo "revive-keys failed: Start agent may not work on every node"
    ;;

  openrouter-key)
    # Your OpenRouter key, for the one endpoint (server/gateway.py). It's typed (or piped) here and written only to
    # the coordinator's ~/.nexus/openrouter-key: never to Firestore, never to the app. The coordinator picks it up
    # within seconds; no restart.
    if [[ ${1:-} == --remove ]]; then
      rsh "${2:-mini}" "rm -f ~/.nexus/openrouter-key" && echo "removed: OpenRouter models stop working until you store a key again"
      exit 0
    fi
    coord=${1:-mini}
    if [[ -t 0 ]]; then read -rs -p "OpenRouter key (openrouter.ai → Settings → Keys; it won't show as you type): " key; echo
    else read -r key; fi
    [[ $key == sk-or-* ]] || { echo "that doesn't look like an OpenRouter key (they start with sk-or-)"; exit 1; }
    printf '%s' "$key" | rsh "$coord" "mkdir -p ~/.nexus && chmod 700 ~/.nexus && umask 077 && cat > ~/.nexus/openrouter-key && chmod 600 ~/.nexus/openrouter-key"
    unset key
    echo "stored on $coord. Nexus → Inference shows OpenRouter as connected within a minute."
    ;;

  app-env)
    # The settings the web app is built with. Snapshots never carry .env files, so scripts/build-mac.sh reads them from here.
    host=${1:-mini}
    env_file="$(dirname "$self")/../../.env.local"
    [[ -s $env_file ]] || { echo "no .env.local at the repo root"; exit 1; }
    rsh "$host" "mkdir -p ~/.nexus && chmod 700 ~/.nexus && umask 077 && cat > ~/.nexus/nexus-app.env && chmod 600 ~/.nexus/nexus-app.env" < "$env_file"
    echo "stored on $host at ~/.nexus/nexus-app.env"
    ;;

  request-token)
    # A token that can only ask for jobs (tickets) and follow them, for agents: NEXUS_TOKEN=$(cat ~/.duet/request-token).
    # It's kept here and on the coordinator, which reads it when it starts.
    rt="$HOME/.duet/request-token"
    if [[ ${1:-} == --remove ]]; then
      coord=${2:-mini}
      rsh "$coord" "rm -f ~/.duet/request-token"; rm -f "$rt"
    else
      coord=${1:-mini}
      [[ -s $rt ]] || { (umask 077; openssl rand -hex 24 > "$rt"); }
      rsh "$coord" "umask 077 && cat > ~/.duet/request-token" < "$rt"
    fi
    restart_coordinator "$coord"
    [[ -s $rt ]] && echo "request-only token at $rt" || echo "removed"
    ;;

  ideogram-key)
    # Your Ideogram API key, for Ideogram 4's magic prompt (server/magic_prompt.py): it turns a plain prompt into the
    # JSON caption the model needs. Typed (or piped) here and written only to the coordinator's ~/.nexus/ideogram-key;
    # the coordinator sends it to api.ideogram.ai and nowhere else. No restart.
    if [[ ${1:-} == --remove ]]; then
      rsh "${2:-mini}" "rm -f ~/.nexus/ideogram-key" && echo "removed: plain prompts for Ideogram 4 fall back to the model served on the cluster"
      exit 0
    fi
    coord=${1:-mini}
    if [[ -t 0 ]]; then read -rs -p "Ideogram API key (ideogram.ai/platform → API keys; it won't show as you type): " key; echo
    else read -r key; fi
    [[ -n $key && $key != *[[:space:]]* ]] || { echo "that doesn't look like an API key"; exit 1; }
    printf '%s' "$key" | rsh "$coord" "mkdir -p ~/.nexus && chmod 700 ~/.nexus && umask 077 && cat > ~/.nexus/ideogram-key && chmod 600 ~/.nexus/ideogram-key"
    unset key
    echo "stored on $coord. Plain prompts for Ideogram 4 go through Ideogram's magic prompt from now on."
    ;;

  hf-token)
    # Your Hugging Face token, for gated repos (FLUX.1, Ideogram 4…). Typed (or piped) here and written only to the
    # node's ~/.nexus/hf-token; its agent sends it to huggingface.co with downloads and nowhere else. No restart.
    if [[ ${1:-} == --remove ]]; then
      host=${2:-forge}
      if is_windows "$host"; then rps "$host" "Remove-Item -Force -ErrorAction SilentlyContinue \"\$HOME\\.nexus\\hf-token\""
      else rsh "$host" "rm -f ~/.nexus/hf-token"; fi
      echo "removed from $host"; exit 0
    fi
    host=${1:-forge}
    if [[ -t 0 ]]; then read -rs -p "Hugging Face token (huggingface.co → Settings → Access Tokens, read access; it won't show as you type): " key; echo
    else read -r key; fi
    [[ $key == hf_* ]] || { echo "that doesn't look like a Hugging Face token (they start with hf_)"; exit 1; }
    if is_windows "$host"; then
      printf '%s' "$key" | ssh "${SSH_OPTS[@]}" -o ControlPath=none "$host" "powershell -NoProfile -Command \"New-Item -ItemType Directory -Force \$HOME\\.nexus | Out-Null; \$input | Set-Content -NoNewline -Encoding ascii \$HOME\\.nexus\\hf-token\""
    else
      printf '%s' "$key" | rsh "$host" "mkdir -p ~/.nexus && chmod 700 ~/.nexus && umask 077 && cat > ~/.nexus/hf-token && chmod 600 ~/.nexus/hf-token"
    fi
    unset key
    echo "stored on $host. Gated Hugging Face downloads to $host use it from now on."
    ;;

  revive-keys)
    # Let the coordinator start a stopped agent (Start agent on an offline Fleet card, and on its own after a few
    # minutes; server/revive.py): a key on the coordinator that each node accepts only for scripts/start-agent.*,
    # through a forced command, and `Host nexus-<id>` entries in the coordinator's ~/.ssh/config.
    coord=${1:-mini}
    nodes=$(cluster_nodes "$coord") || exit 1
    pub=$(rsh "$coord" "mkdir -p ~/.ssh && chmod 700 ~/.ssh
      [ -f ~/.ssh/nexus_coordinator ] || ssh-keygen -q -t ed25519 -N '' -C nexus-coordinator -f ~/.ssh/nexus_coordinator
      cat ~/.ssh/nexus_coordinator.pub")
    [[ $pub == ssh-ed25519\ * ]] || { echo "no key on $coord"; exit 1; }
    opts="no-port-forwarding,no-agent-forwarding,no-X11-forwarding,no-pty"
    config="# >>> nexus nodes (deploy.sh revive-keys): only for starting their agents"
    while read -r -u 3 id role accent ssh_host url_host; do
      [[ $ssh_host == "$coord" ]] && { echo "── $id: the coordinator's own node, started directly"; continue; }
      if [[ $ssh_host == here ]]; then user=$(whoami)
      else
        if ! ssh "${SSH_OPTS[@]}" -o ConnectTimeout=8 "$ssh_host" exit 0 >/dev/null 2>&1; then
          echo "── $id ($ssh_host) is not reachable: skipped"; continue
        fi
        user=$(ssh -G "$ssh_host" 2>/dev/null | awk '$1 == "user" { print $2; exit }')
      fi
      echo "── $id: $user@$url_host may start its agent from $coord"
      if [[ $ssh_host == here ]]; then
        line="command=\"/bin/sh $HOME/$DIR/scripts/start-agent.sh\",$opts $pub"
        mkdir -p ~/.ssh && touch ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys
        { grep -v 'nexus-coordinator$' ~/.ssh/authorized_keys || true; echo "$line"; } > ~/.ssh/authorized_keys.nexus
        mv ~/.ssh/authorized_keys.nexus ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys
      elif is_windows "$ssh_host"; then
        # Administrators' keys live in ProgramData (sshd_config's Match Group administrators); rewriting the file in
        # place keeps its owner-only permissions, which sshd insists on.
        rps "$ssh_host" "
          \$script = (Join-Path \$HOME '$DIR\\scripts\\start-agent.ps1') -replace '\\\\', '/'
          \$line = 'command=\"powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -File ' + \$script + '\",$opts $pub'
          \$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
          \$file = if (\$admin) { Join-Path \$env:ProgramData 'ssh\\administrators_authorized_keys' } else { Join-Path \$HOME '.ssh\\authorized_keys' }
          \$keep = @(if (Test-Path \$file) { Get-Content \$file | Where-Object { \$_ -and \$_ -notmatch 'nexus-coordinator\$' } })
          [IO.File]::WriteAllLines(\$file, [string[]](\$keep + \$line))
          'key added to ' + \$file"
      else
        line="command=\"/bin/sh \$HOME/$DIR/scripts/start-agent.sh\",$opts $pub"
        rsh "$ssh_host" "mkdir -p ~/.ssh && touch ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys
          { grep -v 'nexus-coordinator\$' ~/.ssh/authorized_keys || true; echo '$line'; } > ~/.ssh/authorized_keys.nexus
          mv ~/.ssh/authorized_keys.nexus ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys"
      fi
      config+=$'\n'"Host nexus-$id"$'\n'"  HostName $url_host"$'\n'"  User $user"$'\n'"  IdentityFile ~/.ssh/nexus_coordinator"
      config+=$'\n'"  IdentitiesOnly yes"$'\n'"  BatchMode yes"$'\n'"  StrictHostKeyChecking accept-new"
    done 3<<< "$nodes"
    config+=$'\n'"# <<< nexus nodes"
    printf '%s\n' "$config" | rsh "$coord" "touch ~/.ssh/config && chmod 600 ~/.ssh/config
      awk '/^# >>> nexus nodes/ { skip = 1 } !skip { print } /^# <<< nexus nodes/ { skip = 0 }' ~/.ssh/config > ~/.ssh/config.nexus
      cat >> ~/.ssh/config.nexus && mv ~/.ssh/config.nexus ~/.ssh/config"
    # Check each one from the coordinator: a running agent answers "already running".
    while read -r -u 3 id role accent ssh_host url_host; do
      [[ $ssh_host == "$coord" ]] && continue
      echo "$id from $coord: $(rsh "$coord" "ssh -o ConnectTimeout=8 nexus-$id start 2>&1 | tail -1" || true)"
    done 3<<< "$nodes"
    ;;

  diffuse)
    # Its own environment (~/nexus-diffuse/.venv), so the agent's stays small: PyTorch is gigabytes. It imports the
    # backend from ~/nexus-cluster (run install first).
    for host in "$@"; do
      echo "── diffuse on $host"
      if is_windows "$host"; then
        rps "$host" "
          \$link = Get-Item \"\$env:LOCALAPPDATA\\Microsoft\\WinGet\\Links\\uv.exe\" -ErrorAction SilentlyContinue
          \$uv = if (\$link -and \$link.Target) { @(\$link.Target)[0] } else { (Get-Command uv).Source }
          \$d = Join-Path \$HOME 'nexus-diffuse'; New-Item -ItemType Directory -Force \$d | Out-Null; Set-Location \$d
          foreach (\$m in 'checkpoints', 'loras', 'vae', 'upscalers') { New-Item -ItemType Directory -Force (Join-Path \$HOME \".duet\\models\\\$m\") | Out-Null }
          \$ErrorActionPreference = 'Continue'
          & \$uv venv --python 3.12 --allow-existing .venv 2>&1 | Out-Null
          # A CPU-only torch (from an earlier resolve against the default index) counts as installed: remove it first.
          & .venv\\Scripts\\python.exe -c \"import sys, torch; sys.exit(0 if torch.version.cuda else 1)\" 2>\$null
          if (\$LASTEXITCODE) { & \$uv pip uninstall --python .venv\\Scripts\\python.exe -q torch 2>&1 | Out-Null }
          # One install, PyTorch from its CUDA index: installed separately, a later resolve 'upgrades' it to the CPU build.
          & \$uv pip install --python .venv\\Scripts\\python.exe -q --torch-backend cu128 torch -e \"\$HOME\\$DIR[diffuse]\" 2>&1 | ForEach-Object { \"\$_\" }
          if (\$LASTEXITCODE) { throw 'torch and diffusers failed to install' }
          & .venv\\Scripts\\python.exe -c \"import torch, diffusers; print('torch', torch.__version__, '| CUDA', torch.cuda.is_available(), torch.cuda.get_device_name(0) if torch.cuda.is_available() else '', '| diffusers', diffusers.__version__)\""
      else
        rsh "$host" "mkdir -p ~/nexus-diffuse ~/.duet/models/{checkpoints,loras,vae,upscalers} && cd ~/nexus-diffuse && uv venv --python 3.12 --allow-existing .venv -q \
          && uv pip install --python .venv/bin/python -q torch && uv pip install --python .venv/bin/python -q -e ~/$DIR'[diffuse]' \
          && .venv/bin/python -c \"import torch, diffusers; print('torch', torch.__version__, '| MPS', torch.backends.mps.is_available(), '| CUDA', torch.cuda.is_available(), torch.cuda.get_device_name(0) if torch.cuda.is_available() else '', '| diffusers', diffusers.__version__)\""
      fi
    done
    ;;

  firewall|diffuse-firewall)
    # (A firewall change: you run it.) Windows Firewall blocks every inbound port without a rule, so a Windows node
    # needs one per Nexus port. The agent (7421) and the image server (7430), which trust whoever reaches them,
    # take the coordinator only, and every other address is blocked outright (Windows applies a Block over any
    # Allow, such as an old "allow Python" one). The model endpoint (8080, its own key) and llama.cpp's rpc-server
    # for a split (50052) take the home network and Tailscale.
    host=${1:?usage: deploy.sh firewall <host> [<coordinator host>]} coord=${2:-mini}
    addrs=$(rsh "$coord" "ifconfig 2>/dev/null | awk '/inet / && \$2 != \"127.0.0.1\" { print \$2 }' | paste -sd, -")
    [[ -n $addrs ]] || { echo "couldn't read $coord's addresses"; exit 1; }
    is_windows "$host" || { echo "$host isn't Windows: macOS's firewall asks per app; nothing to do"; exit 0; }
    others=$(python3 -c '
import ipaddress, sys
keep = sorted(int(ipaddress.IPv4Address(a)) for a in sys.argv[1].split(","))
out, lo = [], 0
for k in keep + [2**32]:
    if k > lo:
        out.append(f"{ipaddress.IPv4Address(lo)}-{ipaddress.IPv4Address(k - 1)}")
    lo = k + 1
print(",".join(out + ["::-ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff"]))' "$addrs")
    echo "── $host: agent and image server open to $coord only ($addrs); model endpoint and rpc-server to the LAN and Tailscale"
    rps "$host" "
      Get-NetFirewallRule -DisplayName 'Nexus *' -ErrorAction SilentlyContinue | Remove-NetFirewallRule
      foreach (\$p in @(@{n='agent'; port=7421}, @{n='image server'; port=7430})) {
        New-NetFirewallRule -DisplayName (\"Nexus \" + \$p.n + ' (coordinator only)') -Direction Inbound -Protocol TCP -LocalPort \$p.port \`
          -RemoteAddress ('$addrs' -split ',') -Action Allow -Profile Any | Out-Null
        New-NetFirewallRule -DisplayName (\"Nexus \" + \$p.n + ' (everyone else)') -Direction Inbound -Protocol TCP -LocalPort \$p.port \`
          -RemoteAddress ('$others' -split ',') -Action Block -Profile Any | Out-Null
      }
      New-NetFirewallRule -DisplayName 'Nexus model endpoint and rpc-server (home network, Tailscale)' -Direction Inbound -Protocol TCP \`
        -LocalPort 8080, 50052 -RemoteAddress LocalSubnet, 100.64.0.0/10 -Action Allow -Profile Any | Out-Null
      Get-NetFirewallRule -DisplayName 'Nexus *' | Sort-Object DisplayName | ForEach-Object { \$_.DisplayName + ': ' + \$_.Action }"
    ;;

  llama)
    # Official prebuilt llama.cpp (duet/agent/install_llama.py): Metal on Apple silicon, CUDA + runtime on NVIDIA.
    for host in "$@"; do
      echo "── llama.cpp on $host"
      if is_windows "$host"; then
        rps "$host" "Set-Location '$DIR'; & .venv\\Scripts\\python.exe -m nexus_cluster.agent.install_llama 2>&1 | ForEach-Object { \"\$_\" }
          if (\$LASTEXITCODE) { throw 'install failed' }"
      else
        rsh "$host" "cd $DIR && .venv/bin/python -m nexus_cluster.agent.install_llama"
      fi
    done
    ;;

  status)
    for host in "$@"; do
      if is_windows "$host"; then
        rps "$host" "
          \$p = Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | Where-Object { \$_.CommandLine -match '(duet|nexus_cluster)\\.(agent|server)' }
          if (\$p) { \$p | ForEach-Object { '$host: running ' + (\$_.CommandLine -replace '.*-m ((duet|nexus_cluster)\\.\\w+).*', '\$1') } } else { '$host: nothing running' }
          \$t = Get-ScheduledTask -TaskName 'Nexus agent' -ErrorAction SilentlyContinue
          if (-not \$t) { '$host: no Nexus agent task: it will not start at logon (run deploy.sh agent)' }
          else {
            \$i = Get-ScheduledTaskInfo -TaskName 'Nexus agent'
            '$host: task ' + \$t.State + ', last run ' + \$i.LastRunTime + ', result 0x' + ('{0:X}' -f \$i.LastTaskResult)
            if (\$t.State -eq 'Disabled') { '$host: the task is DISABLED, so the agent will not start at logon. Re-enable it: deploy.sh agent $host <id> <role> <accent>' }
          }"
      else
        rsh "$host" "pgrep -fl '(duet|nexus_cluster)\\.(agent|server)' | sed 's/^/$host: /' || echo '$host: nothing running'"
      fi
    done
    ;;

  logs)
    host=$1
    if is_windows "$host"; then rps "$host" "Get-Content \"\$HOME\\.duet\\agent.log\" -Tail 20"
    else rsh "$host" "tail -n 20 ~/.duet/agent.log ~/.duet/coordinator.log ~/.duet/server.log 2>/dev/null"; fi
    ;;

  *) sed -n '2,10p' "$self"; exit 2 ;;
esac
