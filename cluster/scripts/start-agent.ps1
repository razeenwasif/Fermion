# Start this Windows node's Nexus agent if it isn't running. The coordinator runs this, over SSH with a key
# that can do nothing else (deploy.sh revive-keys), when you press Start agent on an offline node or when an
# agent has stopped. Prints one line: "started", "already running", or "error: …".
$ProgressPreference = 'SilentlyContinue'
$task = 'Nexus agent'
function Test-Agent {
  [bool](Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -match 'nexus_cluster\.agent' })
}

if (Test-Agent) { 'already running'; exit 0 }
$t = Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue
if (-not $t) { 'error: no "Nexus agent" task here (deploy.sh agent)'; exit 1 }
$note = ''
if ($t.State -eq 'Disabled') { Enable-ScheduledTask -TaskName $task | Out-Null; $note = ' (its task had been disabled; re-enabled)' }
if ($t.State -eq 'Running') { Stop-ScheduledTask -TaskName $task }   # the task's wrapper is up, but the agent is gone
Start-ScheduledTask -TaskName $task
for ($i = 0; $i -lt 12; $i++) {
  Start-Sleep -Seconds 1
  if (Test-Agent) { 'started' + $note; exit 0 }
}
'error: the task ran but the agent did not start (is anyone logged in to Windows?); see ~/.duet/agent.log'
exit 1
