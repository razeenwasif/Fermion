#!/bin/sh
# Start this Mac's (or Linux node's) Nexus agent if it isn't running. The coordinator runs this, over SSH with a key that can
# do nothing else (deploy.sh revive-keys), when you press Start agent on an offline node or when an agent
# has stopped. Prints one line: "started", "already running", or "error: …".
label=com.razeenwasif.nexus.agent
uid=$(id -u)
plist="$HOME/Library/LaunchAgents/$label.plist"
running() { pgrep -f '[-]m nexus_cluster.agent' >/dev/null; }

if running; then echo "already running"; exit 0; fi

if [ "$(uname)" = Linux ]; then
  # deploy.sh agent installs it as a systemd user service (start_posix)
  export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$uid}"
  unit=nexus-agent.service
  systemctl --user cat "$unit" >/dev/null 2>&1 || { echo "error: no Nexus agent is installed here (deploy.sh agent)"; exit 1; }
  systemctl --user start "$unit" >/dev/null 2>&1
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    sleep 1
    if running; then echo "started"; exit 0; fi
  done
  echo "error: systemd didn't start it; see ~/.duet/agent.log"
  exit 1
fi

[ -f "$plist" ] || { echo "error: no Nexus agent is installed here (deploy.sh agent or here)"; exit 1; }
launchctl print "gui/$uid" >/dev/null 2>&1 || { echo "error: nobody is logged in, and the agent runs in your login session"; exit 1; }
launchctl enable "gui/$uid/$label" 2>/dev/null
launchctl print "gui/$uid/$label" >/dev/null 2>&1 || launchctl bootstrap "gui/$uid" "$plist" 2>/dev/null
launchctl kickstart "gui/$uid/$label" >/dev/null 2>&1
for _ in 1 2 3 4 5 6 7 8 9 10; do
  sleep 1
  if running; then echo "started"; exit 0; fi
done
echo "error: launchd didn't start it; see ~/.duet/agent.log"
exit 1
