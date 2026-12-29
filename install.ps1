<#
.SYNOPSIS
  Install, update, or safely uninstall the study-plan agent skill on Windows.

.DESCRIPTION
  Noninteractive installer for Windows PowerShell 5.1+ and PowerShell 7+.
  Requires no administrator privileges, supports paths with spaces, verifies
  SHA-256 checksums for release archives, and backs up existing installations.
  Canonical source: https://github.com/louaikrara/study-plan
  License: Study-Plan Source-Available Attribution and No-Sale License (v1.0)

.EXAMPLE
  irm https://raw.githubusercontent.com/louaikrara/study-plan/v2.0.0/install.ps1 | iex

.EXAMPLE
  .\install.ps1 -Agent codex

.EXAMPLE
  .\install.ps1 -Source . -Target "C:\Users\Student\My Skills\study-plan"

.EXAMPLE
  .\install.ps1 -Uninstall -Agent agents
#>

[CmdletBinding()]
param(
    [ValidateSet("agents", "codex", "claude", "antigravity")]
    [string]$Agent = "agents",
    [string]$SkillsDir = "",
    [string]$Target = "",
    [string]$Ref = "v2.0.0",
    [string]$Source = "",
    [string]$BackupDir = "",
    [switch]$Uninstall,
    [switch]$NoBackup,
    [switch]$SkipChecksum,
    [switch]$Force,
    [switch]$Help
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$RepoOwner = "louaikrara"
$RepoName = "study-plan"
$SkillName = "study-plan"

$SkillFiles = @(
    "SKILL.md",
    "VERSION",
    "LICENSE",
    "NOTICE",
    "agents/openai.yaml",
    "assets/STUDY_PLAN_GEMINI.md",
    "assets/STUDY_PLAN_BASIC_CHAT.md",
    "assets/web-skill/SKILL.md",
    "references/delegation.md",
    "references/intake.md",
    "references/outputs.md",
    "references/planning.md",
    "scripts/checklist.py",
    "scripts/checkpoints.py",
    "scripts/curriculum.py",
    "scripts/evidence.py",
    "scripts/intake.py",
    "scripts/inventory.py",
    "scripts/markdown_lint.py",
    "scripts/mock_isolation.py",
    "scripts/native_pdf.py",
    "scripts/progress.py",
    "scripts/queue_manager.py",
    "scripts/review_flow.py",
    "scripts/schedule.py",
    "scripts/subject_state.py",
    "scripts/synthesis.py",
    "scripts/timer.py",
    "scripts/updates.py",
    "scripts/zed_preview.py"
)

if ($Help) {
    Write-Output @"
Usage: install.ps1 [OPTIONS]

Install, update, or safely uninstall the study-plan agent skill without administrator privileges.

Options:
  -Agent NAME       Preset target agent directory:
                      agents       -> `$HOME\.agents\skills\study-plan (default)
                      codex        -> `$HOME\.codex\skills\study-plan
                      claude       -> `$HOME\.claude\skills\study-plan
                      antigravity  -> `$HOME\.gemini\antigravity\skills\study-plan
  -SkillsDir DIR    Parent skills directory (installs to DIR\study-plan)
  -Target DIR       Exact destination directory for the skill
  -Ref REF          Git tag or branch to download (default: v2.0.0)
  -Source PATH      Install from a local repo directory or portable .zip file
  -BackupDir DIR    Directory where backups of previous installs are stored
  -NoBackup         Skip creating a backup before update or uninstall
  -SkipChecksum     Skip SHA-256 verification when downloading a release zip
  -Force            Overwrite an unrecognized target directory (still backed up unless -NoBackup)
  -Uninstall        Safely remove an existing study-plan installation
  -Help             Show this help message and exit
"@
    exit 0
}

function Fail([string]$Message) {
    throw "Error: $Message"
}

function Resolve-TargetPath {
    if ($Target -and $SkillsDir) {
        Fail "Use either -Target or -SkillsDir, not both."
    }
    if ($Target) {
        return [System.IO.Path]::GetFullPath($Target)
    }
    if ($SkillsDir) {
        return [System.IO.Path]::GetFullPath((Join-Path -Path $SkillsDir -ChildPath $SkillName))
    }
    $HomePath = if ($env:USERPROFILE) { $env:USERPROFILE } elseif ($HOME) { $HOME } else { "" }
    if (-not $HomePath) {
        Fail "Could not determine user home directory; pass -Target DIR or -SkillsDir DIR explicitly."
    }
    switch ($Agent) {
        "agents"      { return [System.IO.Path]::GetFullPath((Join-Path $HomePath ".agents\skills\$SkillName")) }
        "codex"       { return [System.IO.Path]::GetFullPath((Join-Path $HomePath ".codex\skills\$SkillName")) }
        "claude"      { return [System.IO.Path]::GetFullPath((Join-Path $HomePath ".claude\skills\$SkillName")) }
        "antigravity" { return [System.IO.Path]::GetFullPath((Join-Path $HomePath ".gemini\antigravity\skills\$SkillName")) }
        default       { Fail "Unsupported -Agent preset '$Agent'." }
    }
}

function Assert-SafeTarget([string]$Dir) {
    $Trimmed = $Dir.TrimEnd('\', '/')
    $Root = ([System.IO.Path]::GetPathRoot($Dir)).TrimEnd('\', '/')
    if (-not $Trimmed -or $Trimmed -eq $Root) {
        Fail "Refusing unsafe target path: '$Dir'"
    }
    $HomePath = if ($env:USERPROFILE) { $env:USERPROFILE } elseif ($HOME) { $HOME } else { "" }
    if ($HomePath) {
        $FullHome = ([System.IO.Path]::GetFullPath($HomePath)).TrimEnd('\', '/')
        if ($Trimmed.Equals($FullHome, [System.StringComparison]::OrdinalIgnoreCase)) {
            Fail "Refusing to target user profile directory directly: '$Dir'"
        }
    }
}

function Test-StudyPlanInstall([string]$Dir) {
    $Manifest = Join-Path -Path $Dir -ChildPath ".study-plan-install.json"
    if (Test-Path -LiteralPath $Manifest -PathType Leaf) {
        return $true
    }
    $SkillMd = Join-Path -Path $Dir -ChildPath "SKILL.md"
    if (Test-Path -LiteralPath $SkillMd -PathType Leaf) {
        $Content = Get-Content -LiteralPath $SkillMd -Encoding UTF8 -ErrorAction SilentlyContinue
        if ($Content -match '^\s*name:\s*study-plan\s*$') {
            return $true
        }
    }
    return $false
}

function Invoke-Backup([string]$SourceDir, [string]$BackupRoot, [string]$BaseName, [string]$Label, [string]$Stamp) {
    if ($NoBackup) {
        return
    }
    $Dest = Join-Path -Path $BackupRoot -ChildPath ("{0}-{1}-{2}" -f $BaseName, $Label, $Stamp)
    $Suffix = 1
    while (Test-Path -LiteralPath $Dest) {
        $Dest = Join-Path -Path $BackupRoot -ChildPath ("{0}-{1}-{2}-{3}" -f $BaseName, $Label, $Stamp, $Suffix)
        $Suffix++
    }
    New-Item -ItemType Directory -Path $BackupRoot -Force | Out-Null
    Copy-Item -LiteralPath $SourceDir -Destination $Dest -Recurse -Force
    Write-Output "Backup saved to: $Dest"
}

function Find-SkillRoot([string]$SearchDir) {
    if (Test-Path -LiteralPath (Join-Path $SearchDir "SKILL.md") -PathType Leaf) {
        return $SearchDir
    }
    $Named = Join-Path $SearchDir $SkillName
    if (Test-Path -LiteralPath (Join-Path $Named "SKILL.md") -PathType Leaf) {
        return $Named
    }
    $Matches = @(Get-ChildItem -LiteralPath $SearchDir -Directory | Where-Object {
        Test-Path -LiteralPath (Join-Path $_.FullName "SKILL.md") -PathType Leaf
    })
    if ($Matches.Count -eq 1) {
        return $Matches[0].FullName
    }
    return ""
}

function Enable-ModernTls {
    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    } catch {
        # Ignore on runtimes where ServicePointManager protocol selection is managed automatically
    }
}

function Invoke-DownloadFile([string]$Uri, [string]$OutFile) {
    Enable-ModernTls
    $Params = @{
        Uri             = $Uri
        OutFile         = $OutFile
        UseBasicParsing = $true
        ErrorAction     = "Stop"
    }
    Invoke-WebRequest @Params | Out-Null
}

function Find-PythonCommand {
    $PyLauncher = Get-Command -Name "py" -ErrorAction SilentlyContinue
    if ($PyLauncher) {
        try {
            & py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" 2>$null
            if ($LASTEXITCODE -eq 0) {
                return @("py", "-3")
            }
        } catch {}
    }
    foreach ($Candidate in @("python", "python3")) {
        $Cmd = Get-Command -Name $Candidate -ErrorAction SilentlyContinue
        if ($Cmd) {
            try {
                & $Candidate -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" 2>$null
                if ($LASTEXITCODE -eq 0) {
                    return @($Candidate)
                }
            } catch {}
        }
    }
    return @()
}

$TargetDir = (Resolve-TargetPath).TrimEnd('\', '/')
Assert-SafeTarget $TargetDir

$ParentDir = Split-Path -Path $TargetDir -Parent
$TargetBase = Split-Path -Path $TargetDir -Leaf
$Timestamp = [DateTime]::UtcNow.ToString("yyyyMMddTHHmmssZ")
$BackupRoot = if ($BackupDir) { [System.IO.Path]::GetFullPath($BackupDir) } else { Join-Path $ParentDir ".study-plan-backups" }

if ($Uninstall) {
    if (-not (Test-Path -LiteralPath $TargetDir)) {
        Write-Output "Nothing to uninstall: '$TargetDir' does not exist."
        exit 0
    }
    $Item = Get-Item -LiteralPath $TargetDir -Force
    if (-not $Item.PSIsContainer -or ($Item.Attributes -band [System.IO.FileAttributes]::ReparsePoint)) {
        Fail "Target '$TargetDir' is not a regular directory; refusing to remove."
    }
    if (-not (Test-StudyPlanInstall $TargetDir)) {
        Fail "Refusing to uninstall '$TargetDir': it does not appear to be a study-plan installation."
    }
    Invoke-Backup -SourceDir $TargetDir -BackupRoot $BackupRoot -BaseName $TargetBase -Label "uninstall" -Stamp $Timestamp
    Remove-Item -LiteralPath $TargetDir -Recurse -Force
    Write-Output "Uninstalled study-plan from: $TargetDir"
    exit 0
}

$TempDir = Join-Path -Path ([System.IO.Path]::GetTempPath()) -ChildPath ("study-plan-install-" + [Guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $TempDir -Force | Out-Null

try {
    $PayloadSource = ""
    if ($Source) {
        $FullSource = [System.IO.Path]::GetFullPath($Source)
        if (Test-Path -LiteralPath $FullSource -PathType Container) {
            $PayloadSource = Find-SkillRoot $FullSource
            if (-not $PayloadSource) {
                Fail "Source directory '$FullSource' does not contain a valid study-plan skill (missing SKILL.md)."
            }
        } elseif (Test-Path -LiteralPath $FullSource -PathType Leaf) {
            if ($FullSource.ToLowerInvariant().EndsWith(".zip")) {
                $ExtractDir = Join-Path $TempDir "extracted"
                Expand-Archive -LiteralPath $FullSource -DestinationPath $ExtractDir -Force
                $PayloadSource = Find-SkillRoot $ExtractDir
                if (-not $PayloadSource) {
                    Fail "Archive '$FullSource' does not contain a valid study-plan skill."
                }
            } else {
                Fail "Unsupported archive format: '$FullSource' (expected directory or .zip)"
            }
        } else {
            Fail "Source path does not exist: '$FullSource'"
        }
    } else {
        $Downloaded = $false
        $ExtractDir = Join-Path $TempDir "extracted"
        if ($Ref.StartsWith("v")) {
            $ZipName = "$SkillName-$Ref.zip"
            $ZipUrl = "https://github.com/$RepoOwner/$RepoName/releases/download/$Ref/$ZipName"
            $SumsUrl = "https://github.com/$RepoOwner/$RepoName/releases/download/$Ref/SHA256SUMS.txt"
            $ZipPath = Join-Path $TempDir $ZipName
            Write-Output "Downloading release archive: $ZipUrl"
            try {
                Invoke-DownloadFile -Uri $ZipUrl -OutFile $ZipPath
                if (-not $SkipChecksum) {
                    $SumsPath = Join-Path $TempDir "SHA256SUMS.txt"
                    Invoke-DownloadFile -Uri $SumsUrl -OutFile $SumsPath
                    $Expected = ""
                    foreach ($Line in (Get-Content -LiteralPath $SumsPath -Encoding UTF8)) {
                        if ($Line -match '^([0-9a-fA-F]{64})\s+\*?(.+)$') {
                            if ($Matches[2].Trim() -eq $ZipName) {
                                $Expected = $Matches[1].ToLowerInvariant()
                                break
                            }
                        }
                    }
                    if (-not $Expected) {
                        Fail "Could not find checksum entry for $ZipName in SHA256SUMS.txt"
                    }
                    $Actual = (Get-FileHash -LiteralPath $ZipPath -Algorithm SHA256).Hash.ToLowerInvariant()
                    if ($Actual -ne $Expected) {
                        Fail "SHA-256 mismatch for $ZipName (expected $Expected, got $Actual)"
                    }
                    Write-Output "Verified SHA-256 checksum for $ZipName"
                }
                Expand-Archive -LiteralPath $ZipPath -DestinationPath $ExtractDir -Force
                $Downloaded = $true
            } catch {
                if (Test-Path -LiteralPath $ZipPath) {
                    throw
                }
                Write-Warning "Release ZIP not available at $ZipUrl; falling back to GitHub source archive."
            }
        }

        if (-not $Downloaded) {
            $ZipUrl = if ($Ref.StartsWith("v")) {
                "https://github.com/$RepoOwner/$RepoName/archive/refs/tags/$Ref.zip"
            } else {
                "https://github.com/$RepoOwner/$RepoName/archive/refs/heads/$Ref.zip"
            }
            $ZipPath = Join-Path $TempDir "source.zip"
            Write-Output "Downloading source archive: $ZipUrl"
            Invoke-DownloadFile -Uri $ZipUrl -OutFile $ZipPath
            Expand-Archive -LiteralPath $ZipPath -DestinationPath $ExtractDir -Force
        }

        $PayloadSource = Find-SkillRoot $ExtractDir
        if (-not $PayloadSource) {
            Fail "Downloaded archive did not contain a valid study-plan skill."
        }
    }

    $StageDir = Join-Path $TempDir "stage"
    New-Item -ItemType Directory -Path $StageDir -Force | Out-Null

    foreach ($Rel in $SkillFiles) {
        $WinRel = $Rel -replace '/', '\'
        $SrcFile = Join-Path -Path $PayloadSource -ChildPath $WinRel
        if (-not (Test-Path -LiteralPath $SrcFile -PathType Leaf)) {
            Fail "Missing required skill file in source: $Rel"
        }
        $DstFile = Join-Path -Path $StageDir -ChildPath $WinRel
        $DstParent = Split-Path -Path $DstFile -Parent
        New-Item -ItemType Directory -Path $DstParent -Force | Out-Null
        Copy-Item -LiteralPath $SrcFile -Destination $DstFile -Force
    }

    $InstalledVersion = (Get-Content -LiteralPath (Join-Path $StageDir "VERSION") -Encoding UTF8 -Raw).Trim()
    $ManifestObj = [ordered]@{
        skill            = "study-plan"
        version          = $InstalledVersion
        ref              = $Ref
        source           = "https://github.com/$RepoOwner/$RepoName"
        installed_at_utc = $Timestamp
    }
    $ManifestJson = ($ManifestObj | ConvertTo-Json -Depth 3) + "`n"
    $Utf8NoBom = New-Object System.Text.UTF8Encoding $false
    [System.IO.File]::WriteAllText((Join-Path $StageDir ".study-plan-install.json"), $ManifestJson, $Utf8NoBom)

    $PyVerifiedMessage = ""
    $PyCmd = @(Find-PythonCommand)
    if ($PyCmd.Count -gt 0) {
        $PyExe = $PyCmd[0]
        $PyArgs = @()
        if ($PyCmd.Count -gt 1) {
            $PyArgs += $PyCmd[1..($PyCmd.Count - 1)]
        }
        $PyHelpers = @($SkillFiles | Where-Object { $_ -like '*.py' } | ForEach-Object { Join-Path $StageDir ($_ -replace '/', '\') })
        if ($PyHelpers.Count -gt 0) {
            $CheckCode = "import pathlib, sys; [compile(pathlib.Path(p).read_bytes(), p, 'exec') for p in sys.argv[1:]]"
            $PyArgs += @("-c", $CheckCode) + $PyHelpers
            & $PyExe @PyArgs
            if ($LASTEXITCODE -ne 0) {
                Fail "Python syntax verification failed for staged helper scripts."
            }
            $PyVerifiedMessage = "Verified $($PyHelpers.Count) Python 3.10+ helper scripts with $($PyCmd -join ' ')."
        }
    } else {
        Write-Warning "Python 3.10+ not found on PATH. Install Python 3.10+ to run the local helper scripts."
    }

    if (Test-Path -LiteralPath $TargetDir) {
        $Item = Get-Item -LiteralPath $TargetDir -Force
        if (-not $Item.PSIsContainer -or ($Item.Attributes -band [System.IO.FileAttributes]::ReparsePoint)) {
            Fail "Target '$TargetDir' exists and is not a regular directory."
        }
        if (-not (Test-StudyPlanInstall $TargetDir) -and -not $Force) {
            Fail "Target '$TargetDir' exists and does not look like a study-plan installation. Pass -Force to back it up and replace it, or choose another -Target."
        }
        Invoke-Backup -SourceDir $TargetDir -BackupRoot $BackupRoot -BaseName $TargetBase -Label "backup" -Stamp $Timestamp
        Remove-Item -LiteralPath $TargetDir -Recurse -Force
    }

    New-Item -ItemType Directory -Path $ParentDir -Force | Out-Null
    Copy-Item -LiteralPath $StageDir -Destination $TargetDir -Recurse -Force

    Write-Output "Installed study-plan v$InstalledVersion to: $TargetDir"
    if ($PyVerifiedMessage) {
        Write-Output $PyVerifiedMessage
    }

    Write-Output 'Next step: open your subject folder in your agent and run $study-plan'
} finally {
    if (Test-Path -LiteralPath $TempDir) {
        Remove-Item -LiteralPath $TempDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}
