param(
    [Parameter(Mandatory = $true, Position = 0)][int]$Pr,
    [Parameter(Mandatory = $true, Position = 1)][string]$Head,
    [Parameter(Mandatory = $true, Position = 2)][string]$BodyFile,
    [Parameter(Mandatory = $true, Position = 3)][string]$Session,
    [string]$Project,
    [string]$Python = "python",
    [string]$Repo = (Split-Path -Parent $PSScriptRoot)
)

$ErrorActionPreference = "Stop"
if ($Head -notmatch '^[0-9a-f]{40}$') { throw "the head takes a full 40-character commit id" }
$body = (Resolve-Path -LiteralPath $BodyFile).Path
if (-not $env:LLMORCH_RECORDS_DIR) { $env:LLMORCH_RECORDS_DIR = Join-Path $Repo "mcp_records" }
if (-not $env:LLMORCH_PROJECTS_FILE) { $env:LLMORCH_PROJECTS_FILE = Join-Path $Repo "projects.json" }
if (-not $env:LLMORC_GH_TOKEN) {
    $env:LLMORC_GH_TOKEN = [Environment]::GetEnvironmentVariable("LLMORC_GH_TOKEN", "User")
}

git -C $Repo fetch --quiet --no-tags origin main
if ($LASTEXITCODE -ne 0) { throw "git fetch origin main failed" }
$main = (git -C $Repo rev-parse "origin/main^{commit}").Trim()
$trees = Join-Path ([IO.Path]::GetTempPath()) "llmorch-aag"
New-Item -ItemType Directory -Force $trees | Out-Null
Get-ChildItem $trees -Directory | Where-Object { $_.CreationTime -lt (Get-Date).AddDays(-1) } |
    ForEach-Object { git -C $Repo worktree remove --force $_.FullName 2>$null }
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$tree = Join-Path $trees "pr$Pr-$($Head.Substring(0, 12))-$stamp"
git -C $Repo worktree add --quiet --detach $tree $main
if ($LASTEXITCODE -ne 0) { throw "git worktree add at origin/main $main failed" }

$out = Join-Path $env:LLMORCH_RECORDS_DIR "approve_at_green"
New-Item -ItemType Directory -Force $out | Out-Null
$log = Join-Path $out "pr$Pr-$($Head.Substring(0, 12))-$stamp"
$arguments = @("scripts/approve_at_green.py", "$Pr", "--head", $Head, "--body-file", "`"$body`"",
               "--session", "`"$Session`"")
if ($Project) { $arguments += @("--project", $Project) }
$p = Start-Process -PassThru -WindowStyle Hidden -WorkingDirectory $tree -FilePath $Python `
    -RedirectStandardOutput "$log.out" -RedirectStandardError "$log.err" -ArgumentList $arguments
"approve_at_green pid $($p.Id) at origin/main $($main.Substring(0, 12)); output $log.out"
