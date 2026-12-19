param(
    [string]$Project = "havne",
    [string]$Python = "python",
    [string]$Repo = (Split-Path -Parent $PSScriptRoot)
)

$runner = Join-Path $Repo "scripts\run_tasks.py"
try {
    Push-Location $Repo
    & $Python -m agent_tools health-digest --to $Project 2>&1 | Out-Null
} catch {
} finally {
    Pop-Location
}
$out = & $Python $runner pr-watch-health --project $Project 2>&1 | Out-String
if ($LASTEXITCODE -eq 0) { exit 0 }

try {
    $problems = @((ConvertFrom-Json $out).problems)
} catch {
    $problems = @("the health check could not run: " + $out.Trim())
}
$title = "pr-watch $Project needs attention"
$body = ($problems | Select-Object -First 3) -join "`n"

[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
[void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom, ContentType = WindowsRuntime]
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$text = [System.Security.SecurityElement]::Escape($body)
$xml.LoadXml("<toast><visual><binding template=`"ToastGeneric`"><text>$title</text><text>$text</text></binding></visual></toast>")
$app = "{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show(
    [Windows.UI.Notifications.ToastNotification]::new($xml))
exit 1
