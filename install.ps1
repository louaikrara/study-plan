<#
.SYNOPSIS
  Install, update, or safely uninstall the study-plan agent skill on Windows.

.DESCRIPTION
  Noninteractive installer for Windows PowerShell 5.1+ and PowerShell 7+.
  Requires no administrator privileges, supports paths with spaces, verifies
  SHA-256 checksums for release archives, and backs up existing installations.
  Canonical source: https://github.com/louaikrara/study-plan
  SPDX-License-Identifier: MIT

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
    "scripts/doc_prep.py",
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

$script:ProgressMode = "plain"
$script:CurrentPercent = -1
$script:ProgressActive = $false
$script:LastProgressLen = 0
$script:SavedOutputEncoding = $null

function Get-ProgressMode {
    $NoColor = -not [string]::IsNullOrEmpty([Environment]::GetEnvironmentVariable("NO_COLOR"))
    if ($NoColor) {
        return "plain"
    }
    $IsInteractive = $false
    try {
        $IsInteractive = -not [Console]::IsOutputRedirected
    } catch {
        $IsInteractive = $false
    }
    if (-not $IsInteractive) {
        return "plain"
    }
    $HasWtSession = -not [string]::IsNullOrEmpty([Environment]::GetEnvironmentVariable("WT_SESSION"))
    $IsUtf8 = $false
    try {
        $IsUtf8 = ([Console]::OutputEncoding.CodePage -eq 65001)
    } catch {
        $IsUtf8 = $false
    }
    if ($IsUtf8) {
        return "unicode"
    }
    if ($HasWtSession) {
        try {
            $script:SavedOutputEncoding = [Console]::OutputEncoding
            [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false
            return "unicode"
        } catch {
            $script:SavedOutputEncoding = $null
            return "ascii"
        }
    }
    return "ascii"
}

function Close-ProgressLine {
    if ($script:ProgressActive) {
        [Console]::WriteLine()
        $script:ProgressActive = $false
        $script:LastProgressLen = 0
    }
}

function Write-OutputLine([string]$Text) {
    if ($script:ProgressMode -eq "plain") {
        Write-Output $Text
    } else {
        [Console]::WriteLine($Text)
    }
}

function Write-WarnLine([string]$Message) {
    Close-ProgressLine
    [Console]::Error.WriteLine("Warning: $Message")
}

function Write-ProgressHeader([string]$Label) {
    $script:ProgressMode = Get-ProgressMode
    $script:CurrentPercent = -1
    $script:ProgressActive = $false
    $script:LastProgressLen = 0
    Write-OutputLine "study-plan installer ($Label)"
}

function Write-ProgressStep([int]$Percent, [string]$Label) {
    $Clamped = [Math]::Max(0, [Math]::Min(100, $Percent))
    if ($Clamped -lt $script:CurrentPercent) {
        return
    }
    # After a warning closes an active interactive bar (e.g. ZIP -> source fallback at 20%),
    # re-open the bar below the warning; in plain mode skip duplicate percentage lines.
    if ($Clamped -eq $script:CurrentPercent) {
        if ($script:ProgressMode -eq "plain" -or $script:ProgressActive) {
            return
        }
    }
    $script:CurrentPercent = $Clamped
    if ($script:ProgressMode -eq "plain") {
        Write-Output "$Clamped%  $Label"
        return
    }
    if ($script:ProgressMode -eq "unicode") {
        $Width = 20
        $FillChar = [string][char]0x2588
        $EmptyChar = [string][char]0x2591
    } else {
        $Width = 10
        $FillChar = "#"
        $EmptyChar = "-"
    }
    $Filled = [int][Math]::Round(($Clamped / 100.0) * $Width)
    $Bar = ($FillChar * $Filled) + ($EmptyChar * ($Width - $Filled))
    $Line = "[{0}] {1}%  {2}" -f $Bar, $Clamped, $Label
    $Pad = if ($script:LastProgressLen -gt $Line.Length) { " " * ($script:LastProgressLen - $Line.Length) } else { "" }
    [Console]::Write("`r$Line$Pad")
    if ($Clamped -ge 100) {
        [Console]::WriteLine()
        $script:ProgressActive = $false
        $script:LastProgressLen = 0
    } else {
        $script:ProgressActive = $true
        $script:LastProgressLen = $Line.Length
    }
}

function Fail([string]$Message) {
    Close-ProgressLine
    throw "Error: $Message"
}

function Format-ErrorMessage($ErrorRecord) {
    $Raw = ""
    if ($null -ne $ErrorRecord) {
        if ($ErrorRecord -is [System.Management.Automation.ErrorRecord] -and $null -ne $ErrorRecord.Exception) {
            $Raw = [string]$ErrorRecord.Exception.Message
        } else {
            $Raw = [string]$ErrorRecord
        }
    }
    $SingleLine = ($Raw -replace '\s+', ' ').Trim().TrimEnd('.')
    if (-not $SingleLine) {
        return "unknown error"
    }
    return $SingleLine
}

function Expand-SkillArchive([string]$ArchivePath, [string]$DestinationPath, [string]$Hint) {
    try {
        Expand-Archive -LiteralPath $ArchivePath -DestinationPath $DestinationPath -Force -ErrorAction Stop
    } catch {
        $Detail = Format-ErrorMessage $_
        Fail "Failed to extract '$ArchivePath' ($Detail). Check that the archive is intact, or $Hint"
    }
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
        default       { Fail "Unsupported -Agent preset '$Agent'. Choose agents, codex, claude, or antigravity, or pass -Target DIR." }
    }
}

function Assert-SafeTarget([string]$Dir) {
    $Trimmed = if ($null -ne $Dir) { $Dir.TrimEnd('\', '/') } else { "" }
    $RawRoot = if ($Trimmed) { [System.IO.Path]::GetPathRoot($Dir) } else { $null }
    $Root = if ($null -ne $RawRoot) { $RawRoot.TrimEnd('\', '/') } else { "" }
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
        return $null
    }
    $Dest = Join-Path -Path $BackupRoot -ChildPath ("{0}-{1}-{2}" -f $BaseName, $Label, $Stamp)
    $Suffix = 1
    while (Test-Path -LiteralPath $Dest) {
        $Dest = Join-Path -Path $BackupRoot -ChildPath ("{0}-{1}-{2}-{3}" -f $BaseName, $Label, $Stamp, $Suffix)
        $Suffix++
    }
    New-Item -ItemType Directory -Path $BackupRoot -Force | Out-Null
    Copy-Item -LiteralPath $SourceDir -Destination $Dest -Recurse -Force
    return $Dest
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

function Find-PythonInfo {
    $Candidates = @(
        @("py", "-3"),
        @("python"),
        @("python3")
    )
    $VersionCode = "import sys; print('%d.%d.%d' % sys.version_info[:3]); sys.exit(0 if sys.version_info >= (3, 10) else 1)"
    $OutdatedVersion = ""
    foreach ($Candidate in $Candidates) {
        $Exe = $Candidate[0]
        $Cmd = Get-Command -Name $Exe -ErrorAction SilentlyContinue
        if (-not $Cmd) {
            continue
        }
        $CandidateArgs = @()
        if ($Candidate.Count -gt 1) {
            $CandidateArgs += $Candidate[1..($Candidate.Count - 1)]
        }
        $CandidateArgs += @("-c", $VersionCode)
        $PrevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            $VerOutput = @(& $Exe @CandidateArgs 2>$null)
            $VerExit = $LASTEXITCODE
        } catch {
            $VerOutput = @()
            $VerExit = 1
        } finally {
            $ErrorActionPreference = $PrevEap
        }
        $Detected = ""
        foreach ($Line in $VerOutput) {
            $Trimmed = ([string]$Line).Trim()
            if ($Trimmed -match '^\d+\.\d+\.\d+$') {
                $Detected = $Trimmed
                break
            }
        }
        if ($VerExit -eq 0 -and $Detected) {
            return [PSCustomObject]@{
                Command         = $Candidate
                OutdatedVersion = ""
            }
        }
        if ($Detected -and -not $OutdatedVersion) {
            $OutdatedVersion = $Detected
        }
    }
    return [PSCustomObject]@{
        Command         = @()
        OutdatedVersion = $OutdatedVersion
    }
}

$ResolvedTarget = Resolve-TargetPath
Assert-SafeTarget $ResolvedTarget
$TargetDir = $ResolvedTarget.TrimEnd('\', '/')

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
        Fail "Refusing to uninstall '$TargetDir': it does not appear to be a study-plan installation. Check -Target or remove the directory manually if intended."
    }
    $UninstallBackup = Invoke-Backup -SourceDir $TargetDir -BackupRoot $BackupRoot -BaseName $TargetBase -Label "uninstall" -Stamp $Timestamp
    if ($UninstallBackup) {
        Write-Output "Backup saved to: $UninstallBackup"
    }
    Remove-Item -LiteralPath $TargetDir -Recurse -Force
    Write-Output "Uninstalled study-plan from: $TargetDir"
    exit 0
}

$SavedLocalProgressPreference = $ProgressPreference
$SavedGlobalProgressPreference = $global:ProgressPreference
$TempDir = ""
$BackupPath = $null
$InstallSucceeded = $false

try {
    # Set both local and global scopes: compiled cmdlets read caller scope, while script modules
    # such as Microsoft.PowerShell.Archive\Expand-Archive resolve preference vars via global scope.
    $ProgressPreference = 'SilentlyContinue'
    $global:ProgressPreference = 'SilentlyContinue'

    $HeaderLabel = if ($Source) { "local" } else { $Ref }
    Write-ProgressHeader $HeaderLabel
    Write-ProgressStep -Percent 0 -Label "Starting..."

    $TempDir = Join-Path -Path ([System.IO.Path]::GetTempPath()) -ChildPath ("study-plan-install-" + [Guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $TempDir -Force | Out-Null
    $PayloadSource = ""
    if ($Source) {
        Write-ProgressStep -Percent 20 -Label "Locating local source..."
        $FullSource = [System.IO.Path]::GetFullPath($Source)
        if (Test-Path -LiteralPath $FullSource -PathType Container) {
            $PayloadSource = Find-SkillRoot $FullSource
            if (-not $PayloadSource) {
                Fail "Source directory '$FullSource' does not contain a valid study-plan skill (missing SKILL.md)."
            }
            Write-ProgressStep -Percent 60 -Label "Extracting & staging..."
        } elseif (Test-Path -LiteralPath $FullSource -PathType Leaf) {
            if ($FullSource.ToLowerInvariant().EndsWith(".zip")) {
                Write-ProgressStep -Percent 60 -Label "Extracting & staging..."
                $ExtractDir = Join-Path $TempDir "extracted"
                Expand-SkillArchive -ArchivePath $FullSource -DestinationPath $ExtractDir -Hint "extract it manually and re-run with -Source <extracted-dir>."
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
            $ZipDownloaded = $false
            Write-ProgressStep -Percent 20 -Label "Downloading release archive..."
            try {
                Invoke-DownloadFile -Uri $ZipUrl -OutFile $ZipPath
                $ZipDownloaded = $true
            } catch {
                if (Test-Path -LiteralPath $ZipPath) {
                    Remove-Item -LiteralPath $ZipPath -Force -ErrorAction SilentlyContinue
                }
                Write-WarnLine "Release ZIP unavailable at $ZipUrl; falling back to source tag archive."
            }
            if ($ZipDownloaded) {
                if (-not $SkipChecksum) {
                    Write-ProgressStep -Percent 40 -Label "Verifying SHA-256..."
                    $SumsPath = Join-Path $TempDir "SHA256SUMS.txt"
                    try {
                        Invoke-DownloadFile -Uri $SumsUrl -OutFile $SumsPath
                    } catch {
                        $Detail = Format-ErrorMessage $_
                        Fail "Failed to download SHA256SUMS.txt from $SumsUrl ($Detail). Check your network connection and -Ref '$Ref', or pass -SkipChecksum only if you accept unverified downloads."
                    }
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
                        Fail "Checksum entry for $ZipName is missing from SHA256SUMS.txt. Verify -Ref '$Ref' or retry later, or pass -SkipChecksum only if you accept unverified downloads."
                    }
                    try {
                        $Actual = (Get-FileHash -LiteralPath $ZipPath -Algorithm SHA256 -ErrorAction Stop).Hash.ToLowerInvariant()
                    } catch {
                        $Detail = Format-ErrorMessage $_
                        Fail "Failed to compute SHA-256 checksum for $ZipName ($Detail). Retry the download or check file permissions."
                    }
                    if ($Actual -ne $Expected) {
                        Fail "SHA-256 checksum mismatch for $ZipName (expected $Expected, got $Actual). The download may be corrupted or tampered with; retry or download a verified release manually."
                    }
                }
                Write-ProgressStep -Percent 60 -Label "Extracting & staging..."
                Expand-SkillArchive -ArchivePath $ZipPath -DestinationPath $ExtractDir -Hint "re-download the archive or extract it manually and re-run with -Source <extracted-dir>."
                $Downloaded = $true
            }
        }

        if (-not $Downloaded) {
            $ZipUrl = if ($Ref.StartsWith("v")) {
                "https://github.com/$RepoOwner/$RepoName/archive/refs/tags/$Ref.zip"
            } else {
                "https://github.com/$RepoOwner/$RepoName/archive/refs/heads/$Ref.zip"
            }
            $ZipPath = Join-Path $TempDir "source.zip"
            Write-ProgressStep -Percent 20 -Label "Downloading source archive..."
            try {
                Invoke-DownloadFile -Uri $ZipUrl -OutFile $ZipPath
            } catch {
                $Detail = Format-ErrorMessage $_
                Fail "Failed to download archive from $ZipUrl ($Detail). Check your network connection and -Ref '$Ref', or download the release ZIP manually and re-run with -Source <path-to-zip>."
            }
            Write-ProgressStep -Percent 60 -Label "Extracting & staging..."
            Expand-SkillArchive -ArchivePath $ZipPath -DestinationPath $ExtractDir -Hint "download the release ZIP manually and re-run with -Source <path-to-zip>."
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

    Write-ProgressStep -Percent 80 -Label "Checking Python 3.10+..."
    $PyInfo = Find-PythonInfo
    $PyCmd = @($PyInfo.Command)
    if ($PyCmd.Count -gt 0) {
        $PyExe = $PyCmd[0]
        $PyArgs = @()
        if ($PyCmd.Count -gt 1) {
            $PyArgs += $PyCmd[1..($PyCmd.Count - 1)]
        }
        $PyHelpers = @($SkillFiles | Where-Object { $_ -like '*.py' } | ForEach-Object { Join-Path $StageDir ($_ -replace '/', '\') })
        if ($PyHelpers.Count -gt 0) {
            $CheckScript = @'
import os, pathlib, sys, warnings
stage_dir = sys.argv[1]
for path in sys.argv[2:]:
    rel = os.path.relpath(path, stage_dir).replace(os.sep, "/")
    try:
        src = pathlib.Path(path).read_bytes()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            compile(src, rel, "exec")
    except SyntaxError as exc:
        loc = " (line {0})".format(exc.lineno) if exc.lineno else ""
        msg = exc.msg or str(exc)
        print("Syntax error in {0}{1}: {2}".format(rel, loc, msg))
        sys.exit(1)
    except Exception as exc:
        print("Failed to validate {0}: {1}".format(rel, exc))
        sys.exit(1)
'@
            $PyArgs += @("-", $StageDir) + $PyHelpers
            $PrevEap = $ErrorActionPreference
            $ErrorActionPreference = "Continue"
            try {
                $PyOutput = @($CheckScript | & $PyExe @PyArgs 2>&1)
                $PyExit = $LASTEXITCODE
            } finally {
                $ErrorActionPreference = $PrevEap
            }
            if ($PyExit -ne 0) {
                $ErrText = (($PyOutput | ForEach-Object { $_.ToString() }) -join " ") -replace '\s+', ' '
                $ErrText = $ErrText.Trim().TrimEnd('.')
                if (-not $ErrText) {
                    $ErrText = "unknown error"
                }
                Fail "Helper syntax check failed: $ErrText. No existing installation was modified; retry with a valid release or check your source files."
            }
        }
    } elseif ($PyInfo.OutdatedVersion) {
        Write-WarnLine "Found Python $($PyInfo.OutdatedVersion), but Python 3.10+ is required for local helper scripts."
    } else {
        Write-WarnLine "Python 3.10+ not found. Install Python 3.10+ to run local helper scripts."
    }

    Write-ProgressStep -Percent 90 -Label "Installing..."
    if (Test-Path -LiteralPath $TargetDir) {
        $Item = Get-Item -LiteralPath $TargetDir -Force
        if (-not $Item.PSIsContainer -or ($Item.Attributes -band [System.IO.FileAttributes]::ReparsePoint)) {
            Fail "Target '$TargetDir' exists and is not a regular directory."
        }
        if (-not (Test-StudyPlanInstall $TargetDir) -and -not $Force) {
            Fail "Target '$TargetDir' exists and does not look like a study-plan installation. Pass -Force to back it up and replace it, or choose another -Target."
        }
        $BackupPath = Invoke-Backup -SourceDir $TargetDir -BackupRoot $BackupRoot -BaseName $TargetBase -Label "backup" -Stamp $Timestamp
        Remove-Item -LiteralPath $TargetDir -Recurse -Force
    }

    New-Item -ItemType Directory -Path $ParentDir -Force | Out-Null
    Copy-Item -LiteralPath $StageDir -Destination $TargetDir -Recurse -Force
    $InstallSucceeded = $true

    Write-ProgressStep -Percent 100 -Label "Installed v$InstalledVersion"
    Write-OutputLine 'Done! Open your subject folder in your agent and run: $study-plan'
    if ($BackupPath) {
        Write-OutputLine "Backup saved to: $BackupPath"
    }
} finally {
    Close-ProgressLine
    if (-not $InstallSucceeded -and $BackupPath) {
        [Console]::Error.WriteLine("Backup saved to: $BackupPath")
    }
    $ProgressPreference = $SavedLocalProgressPreference
    $global:ProgressPreference = $SavedGlobalProgressPreference
    if ($null -ne $script:SavedOutputEncoding) {
        try {
            [Console]::OutputEncoding = $script:SavedOutputEncoding
        } catch {}
    }
    if ($TempDir -and (Test-Path -LiteralPath $TempDir)) {
        Remove-Item -LiteralPath $TempDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}
