#!/usr/bin/env python3
# -_- coding: utf-8 -_-

"""PowerShell 脚本片段生成函数。"""

import textwrap


def generate_common_base_functions_ps1() -> str:
    """生成 Helper 与 Update 共享的基础 PowerShell 函数片段。"""
    return textwrap.dedent(r"""
        function Normalize-IniValue($value) {
            if ($null -eq $value) { return "" }
            return ([string]$value) -replace "(`r`n|`n|`r)", " "
        }

        function Assert-NotEmpty($name, $value) {
            if ([string]::IsNullOrWhiteSpace($value)) {
                throw "missing required ini value: $name"
            }
        }

        function Write-Log($level, $message) {
            try {
                $line = "{0} -> {1} | {2} | {3}" -f $scriptTag, (Get-Date -Format 'yyyy-MM-dd HH:mm:ss.fff'), $level, $message
                Add-Content -LiteralPath $logFile -Value $line -Encoding UTF8
            } catch {}
        }
    """)


def generate_common_state_functions_ps1() -> str:
    """生成 Helper 与 Update 共享的 INI 状态读写 PowerShell 函数片段。"""
    return textwrap.dedent(r"""
        function Read-IniValue($section, $key) {
            try {
                $content = Get-Content -LiteralPath $stateFile -Raw -Encoding UTF8 -ErrorAction Stop
                $sectionEsc = [regex]::Escape("[$section]")
                $keyEsc = [regex]::Escape($key)
                $sectionPattern = "(?ms)^$sectionEsc\s*\r?\n(.*?)(?=^\s*\[|\z)"
                if ($content -match $sectionPattern) {
                    $keyPattern = "(?m)^$keyEsc\s*=\s*(.*?)[\r\t ]*$"
                    if ($matches[1] -match $keyPattern) { return $matches[1] }
                }
            } catch {}
            return ""
        }

        function Write-IniValue($section, $key, $value) {
            try {
                $value = Normalize-IniValue $value
                $lines = @(Get-Content -LiteralPath $stateFile -Encoding UTF8 -ErrorAction Stop)

                $out = New-Object System.Collections.Generic.List[string]
                $inSection = $false
                $sectionFound = $false
                $keyWritten = $false
                $keyEsc = [regex]::Escape($key)

                foreach ($line in $lines) {
                    if ($line -match '^\s*\[(.+?)\]\s*$') {
                        if ($inSection -and -not $keyWritten) {
                            $out.Add("$key = $value")
                            $keyWritten = $true
                        }
                        $inSection = ($matches[1] -eq $section)
                        if ($inSection) { $sectionFound = $true }
                        $out.Add($line)
                        continue
                    }

                    if ($inSection -and -not $keyWritten -and $line -match "^\s*$keyEsc\s*=") {
                        $out.Add("$key = $value")
                        $keyWritten = $true
                        continue
                    }

                    $out.Add($line)
                }

                if (-not $sectionFound) {
                    if ($out.Count -gt 0 -and $out[-1].Trim() -ne '') { $out.Add("") }
                    $out.Add("[$section]")
                    $out.Add("$key = $value")
                } elseif ($inSection -and -not $keyWritten) {
                    $out.Add("$key = $value")
                }

                $tmp = "$stateFile.tmp"
                [System.IO.File]::WriteAllLines($tmp, [string[]]$out.ToArray())
                Move-Item -LiteralPath $tmp -Destination $stateFile -Force
            } catch {
                Write-Log "ERROR" "Write-IniValue failed: $($_.Exception.Message)"
                throw "Write-IniValue failed: $($_.Exception.Message)"
            }
        }

        function Set-UpdateStatus($state, $step, $message, $progress, $level) {
            $message = Normalize-IniValue $message
            if ($state) { Write-IniValue "State" "state" $state }
            if ($step) { Write-IniValue "State" "current_step" $step }
            if ($null -ne $progress) { Write-IniValue "State" "progress" "$progress" }
            if ($level) { Write-IniValue "State" "level" $level }
            Write-IniValue "State" "message" $message
            Write-IniValue "State" "updated_at" (Get-Date -Format 'yyyy-MM-dd HH:mm:ss.fff')
            if ($level -eq "ERROR") { Write-IniValue "State" "last_error" $message }
            Write-Log $level $message
            try {
                Write-Host ("[{0}] [{1}] {2} - {3}" -f (Get-Date -Format "HH:mm:ss"), $level, $step, $message)
            } catch {}
        }
    """)


def generate_move_with_retry_ps1() -> str:
    """生成 Helper 与 Update 共享的 PowerShell 文件移动重试函数片段。"""
    return textwrap.dedent(r"""
        function Move-WithRetry($src, $dst, $timeoutSec) {
            $deadline = (Get-Date).AddSeconds($timeoutSec)
            $lastError = $null
            while ((Get-Date) -lt $deadline) {
                try {
                    Move-Item -LiteralPath $src -Destination $dst -Force -ErrorAction Stop
                    return
                } catch {
                    $lastError = $_.Exception.Message
                    Start-Sleep -Milliseconds 1000
                }
            }
            throw "Move failed after retry: $src -> $dst ; $lastError"
        }
    """)


def generate_helper_argument_functions_ps1() -> str:
    """生成 Helper 专用的 PowerShell 命令行参数编码函数片段。"""
    return textwrap.dedent(r"""
        function ConvertTo-WindowsCommandLineArg($arg) {
            if ($null -eq $arg) { return '""' }
            $s = [string]$arg
            if ($s -eq '') { return '""' }
            if ($s -notmatch '[ \t\r\n"]') { return $s }
            $sb = New-Object System.Text.StringBuilder
            [void]$sb.Append('"')
            $backslashes = 0
            foreach ($ch in $s.ToCharArray()) {
                if ($ch -eq '\') {
                    $backslashes++
                } elseif ($ch -eq '"') {
                    for ($i = 0; $i -lt ($backslashes * 2 + 1); $i++) { [void]$sb.Append('\') }
                    $backslashes = 0
                    [void]$sb.Append('"')
                } else {
                    for ($i = 0; $i -lt $backslashes; $i++) { [void]$sb.Append('\') }
                    $backslashes = 0
                    [void]$sb.Append($ch)
                }
            }
            for ($i = 0; $i -lt ($backslashes * 2); $i++) { [void]$sb.Append('\') }
            [void]$sb.Append('"')
            return $sb.ToString()
        }
    """)


def generate_sha256_function_ps1() -> str:
    """生成 PowerShell SHA256 多路径回退函数片段。"""
    return textwrap.dedent(r"""
        function Get-SHA256($filePath) {
            $lastError = $null

            $stream = $null
            $sha256 = $null
            try {
                $stream = [System.IO.File]::OpenRead($filePath)
                $sha256 = [System.Security.Cryptography.SHA256]::Create()
                $hash = $sha256.ComputeHash($stream)
                return [BitConverter]::ToString($hash).Replace('-', '').ToLowerInvariant()
            } catch {
                $lastError = $_.Exception.Message
            } finally {
                if ($sha256) { $sha256.Dispose() }
                if ($stream) { $stream.Dispose() }
            }

            try {
                if (Get-Command Get-FileHash -ErrorAction SilentlyContinue) {
                    return (Get-FileHash -Algorithm SHA256 -LiteralPath $filePath -ErrorAction Stop).Hash.ToLowerInvariant()
                }
            } catch {
                $lastError = $_.Exception.Message
            }

            try {
                $certOutput = & certutil.exe -hashfile $filePath SHA256 2>&1
                if ($LASTEXITCODE -ne 0) {
                    throw ($certOutput -join "`n")
                }
                foreach ($line in $certOutput) {
                    $hex = $line -replace '\s', ''
                    if ($hex -match '^[0-9A-Fa-f]{64}$') {
                        return $hex.ToLowerInvariant()
                    }
                }
                throw "certutil output did not contain a SHA256 hash"
            } catch {
                $lastError = $_.Exception.Message
            }

            throw "Get-SHA256 failed: $lastError"
        }
    """)


def generate_install_helper_prelude_ps1() -> str:
    """生成安装 Helper 的参数入口与事务路径变量片段。"""
    return textwrap.dedent(r"""
        param(
            [string]$Mode = '',
            [string]$TransactionId = ''
        )

        $ErrorActionPreference = 'Stop'

        $script:TransactionDir = $PSScriptRoot
        $script:TransactionId = $TransactionId
        $script:PlanPath = Join-Path $PSScriptRoot 'plan.json'
        $script:PlanDigestPath = Join-Path $PSScriptRoot 'plan.sha256'
        $script:StatePath = Join-Path $PSScriptRoot 'state.ini'
        $script:LogPath = Join-Path $PSScriptRoot 'helper.log'
        $scriptTag = '2rpm-install-helper'
        $logFile = $script:LogPath
        $stateFile = $script:StatePath
        $script:State = @{}
        $script:MemberOrder = @()
        $script:MemberState = @{}
        $script:LockStream = $null
    """)


def generate_install_state_functions_ps1() -> str:
    """生成安装 Helper 的事务状态读写与服务进程身份片段。"""
    return textwrap.dedent(r"""
        function Format-Bool {
            param($Value)
            if ($Value) { return 'true' }
            return 'false'
        }

        function Read-StatePhase {
            return [string](Read-IniValue 'State' 'phase')
        }

        function Write-State {
            $lines = New-Object System.Collections.Generic.List[string]
            $lines.Add('[State]')
            $lines.Add('schema = 1')
            $lines.Add('transaction_id = ' + [string]$script:State['transaction_id'])
            $lines.Add('plan_digest = ' + [string]$script:State['plan_digest'])
            $lines.Add('helper_pid = ' + [string]$script:State['helper_pid'])
            $lines.Add('helper_created_at = ' + [string]$script:State['helper_created_at'])
            $lines.Add('initiator_pid = ' + [string]$script:State['initiator_pid'])
            $lines.Add('initiator_created_at = ' + [string]$script:State['initiator_created_at'])
            $lines.Add('phase = ' + [string]$script:State['phase'])
            $lines.Add('')
            $lines.Add('[Members]')
            foreach ($component in $script:MemberOrder) {
                $member = $script:MemberState[$component]
                $lines.Add($component + '.backup_verified = ' + (Format-Bool $member['backup_verified']))
                $lines.Add($component + '.replace_intent = ' + (Format-Bool $member['replace_intent']))
                $lines.Add($component + '.replace_done = ' + (Format-Bool $member['replace_done']))
                $lines.Add($component + '.restore_done = ' + (Format-Bool $member['restore_done']))
            }
            $temporary = $script:StatePath + '.tmp'
            $stream = [System.IO.File]::Open($temporary, [System.IO.FileMode]::Create, [System.IO.FileAccess]::Write, [System.IO.FileShare]::None)
            try {
                $encoding = New-Object System.Text.UTF8Encoding($false)
                $writer = New-Object System.IO.StreamWriter($stream, $encoding)
                try {
                    foreach ($line in $lines) {
                        $writer.WriteLine($line)
                    }
                    $writer.Flush()
                    $stream.Flush($true)
                } finally {
                    $writer.Dispose()
                }
            } finally {
                $stream.Dispose()
            }
            Move-WithRetry $temporary $script:StatePath 2
        }

        function Save-State {
            Write-State
            $readBack = Read-StatePhase
            if ($readBack -ne [string]$script:State['phase']) {
                Write-Log 'ERROR' ("state read back mismatch: '{0}'" -f $readBack)
                exit 14
            }
        }

        function Set-Phase {
            param([string]$Phase)
            $script:State['phase'] = $Phase
            Save-State
        }

        function Get-ProcessStartEpoch {
            param([int]$ProcessId)
            $process = $null
            try {
                $process = Get-Process -Id $ProcessId -ErrorAction Stop
            } catch {
                return -1
            }
            try {
                $offset = [System.DateTimeOffset]$process.StartTime
                return [long]$offset.ToUnixTimeSeconds()
            } catch {
                return -2
            }
        }

        function Read-StateFile {
            if (-not (Test-Path -LiteralPath $script:StatePath -PathType Leaf)) { return $null }
            try {
                $lines = [System.IO.File]::ReadAllLines($script:StatePath, [System.Text.Encoding]::UTF8)
            } catch {
                return $null
            }
            $values = @{}
            foreach ($line in $lines) {
                $index = $line.IndexOf('=')
                if ($index -lt 0) { continue }
                $name = $line.Substring(0, $index).Trim()
                if ($name.Length -eq 0) { continue }
                if ($values.ContainsKey($name)) { return $null }
                $values[$name] = $line.Substring($index + 1).Trim()
            }
            return $values
        }

        function Set-RecoveryRequiredBestEffort {
            $script:State['phase'] = 'recovery_required'
            try {
                Write-State
            } catch {
                Write-Log 'ERROR' ("write recovery_required failed: {0}" -f $_.Exception.Message)
            }
        }
    """)


def generate_install_transaction_functions_ps1() -> str:
    """生成安装 Helper 的摘要、等待、自检与回滚函数片段。"""
    return textwrap.dedent(r"""
        function Get-SHA256Bytes {
            param([byte[]]$Bytes)
            $hashAlgorithm = [System.Security.Cryptography.SHA256]::Create()
            try {
                return ([BitConverter]::ToString($hashAlgorithm.ComputeHash($Bytes))).Replace('-', '').ToLowerInvariant()
            } finally {
                $hashAlgorithm.Dispose()
            }
        }

        function Wait-InitiatorExit {
            param($Plan)
            $initiatorPid = 0
            if ($null -ne $Plan.initiator_pid) { $initiatorPid = [int]$Plan.initiator_pid }
            if ($initiatorPid -le 0) { return $true }
            $expected = 0
            if ($null -ne $Plan.initiator_created_at) { $expected = [long]$Plan.initiator_created_at }
            $waitSeconds = 120
            if ($null -ne $Plan.initiator_wait_seconds) { $waitSeconds = [double]$Plan.initiator_wait_seconds }
            $deadline = (Get-Date).AddSeconds($waitSeconds)
            while ((Get-Date) -lt $deadline) {
                $epoch = Get-ProcessStartEpoch -ProcessId $initiatorPid
                if ($epoch -eq -1) { return $true }
                if ($epoch -ne -2) {
                    if ([math]::Abs($epoch - $expected) -gt 2) { return $true }
                }
                Start-Sleep -Milliseconds 200
            }
            return $false
        }

        function Invoke-VerifyExe {
            param([string]$File, [string]$ExpectedSha, [string]$ExpectedVersion)
            $psi = New-Object System.Diagnostics.ProcessStartInfo
            $psi.FileName = $File
            $psi.UseShellExecute = $false
            $psi.CreateNoWindow = $true
            $psi.WorkingDirectory = Split-Path -Parent $File
            $arguments = @('--self-update-verify', '--expected-sha256', $ExpectedSha, '--expected-version', $ExpectedVersion)
            $encoded = @($arguments | ForEach-Object { ConvertTo-WindowsCommandLineArg $_ })
            $psi.Arguments = $encoded -join ' '
            $process = [System.Diagnostics.Process]::Start($psi)
            if ($null -eq $process) {
                throw 'verify process start returned null'
            }
            try {
                $process.WaitForExit()
                return $process.ExitCode
            } finally {
                $process.Dispose()
            }
        }

        function Invoke-Rollback {
            param($Members)
            Set-Phase 'rolling_back'
            $reversed = @($Members)
            [array]::Reverse($reversed)
            foreach ($member in $reversed) {
                $component = [string]$member.component
                if (-not $script:MemberState[$component]['replace_intent']) { continue }
                try {
                    $backup = [string]$member.backup
                    $targetPath = [string]$member.target
                    $oldDigest = ([string]$member.old_sha256).ToLowerInvariant()
                    $currentDigest = ''
                    try {
                        $currentDigest = Get-SHA256 $targetPath
                    } catch {
                        $currentDigest = ''
                    }
                    if ($currentDigest -ne $oldDigest) {
                        if (-not (Test-Path -LiteralPath $backup -PathType Leaf)) {
                            throw 'backup missing'
                        }
                        [System.IO.File]::Copy($backup, $targetPath, $true)
                        $currentDigest = Get-SHA256 $targetPath
                    }
                    if ($currentDigest -ne $oldDigest) {
                        throw 'restored digest mismatch'
                    }
                } catch {
                    Write-Log 'ERROR' ("restore failed: {0}: {1}" -f $component, $_.Exception.Message)
                    Set-Phase 'recovery_required'
                    exit 4
                }
                $script:MemberState[$component]['restore_done'] = $true
                Save-State
            }
            Set-Phase 'rolled_back'
            exit 3
        }
    """)


def generate_install_flow_functions_ps1() -> str:
    """生成安装 Helper 的备份、替换、自检与提交流程片段。"""
    return textwrap.dedent(r"""
        function Invoke-Install {
            param($Plan, $Members, [string]$PlanDigest)
            $script:State = @{
                'transaction_id' = $script:TransactionId
                'plan_digest' = $PlanDigest
                'helper_pid' = [string]$PID
                'helper_created_at' = [string](Get-ProcessStartEpoch -ProcessId $PID)
                'initiator_pid' = [string]$Plan.initiator_pid
                'initiator_created_at' = [string]$Plan.initiator_created_at
                'phase' = 'prepared'
            }
            foreach ($member in $Members) {
                $component = [string]$member.component
                $script:MemberOrder += $component
                $script:MemberState[$component] = @{
                    'backup_verified' = $false
                    'replace_intent' = $false
                    'replace_done' = $false
                    'restore_done' = $false
                }
            }
            try {
                Set-Phase 'prepared'
                foreach ($member in $Members) {
                    $component = [string]$member.component
                    try {
                        [System.IO.File]::Copy([string]$member.target, [string]$member.backup, $true)
                        $backupDigest = Get-SHA256 ([string]$member.backup)
                        if ($backupDigest -ne ([string]$member.old_sha256).ToLowerInvariant()) {
                            throw 'backup digest mismatch'
                        }
                    } catch {
                        Write-Log 'ERROR' ("backup failed: {0}: {1}" -f $component, $_.Exception.Message)
                        Set-Phase 'cancelled'
                        exit 5
                    }
                    $script:MemberState[$component]['backup_verified'] = $true
                    Save-State
                }
                Set-Phase 'ready'

                $hasGui = $false
                foreach ($member in $Members) {
                    if ([string]$member.component -eq 'gui') { $hasGui = $true }
                }
                if ($hasGui) {
                    if (-not (Wait-InitiatorExit $Plan)) {
                        Set-Phase 'cancelled'
                        exit 2
                    }
                }

                Set-Phase 'replacing'
                foreach ($member in $Members) {
                    $component = [string]$member.component
                    $script:MemberState[$component]['replace_intent'] = $true
                    Save-State
                    try {
                        [System.IO.File]::Copy([string]$member.staged, [string]$member.target, $true)
                        $newDigest = Get-SHA256 ([string]$member.target)
                        if ($newDigest -ne ([string]$member.new_sha256).ToLowerInvariant()) {
                            throw 'target digest mismatch after copy'
                        }
                    } catch {
                        Write-Log 'ERROR' ("replace failed: {0}: {1}" -f $component, $_.Exception.Message)
                        Invoke-Rollback $Members
                        exit 3
                    }
                    $script:MemberState[$component]['replace_done'] = $true
                    Save-State
                }

                Set-Phase 'validating'
                foreach ($member in $Members) {
                    $component = [string]$member.component
                    try {
                        $code = Invoke-VerifyExe ([string]$member.target) ([string]$member.new_sha256).ToLowerInvariant() ([string]$member.version)
                    } catch {
                        Write-Log 'ERROR' ("verify start failed: {0}: {1}" -f $component, $_.Exception.Message)
                        $code = 1
                    }
                    if ($code -ne 0) {
                        Write-Log 'ERROR' ("verify failed: {0} exit {1}" -f $component, $code)
                        Invoke-Rollback $Members
                        exit 3
                    }
                }

                Set-Phase 'committed'
                foreach ($member in $Members) {
                    try {
                        if (Test-Path -LiteralPath ([string]$member.staged)) {
                            Remove-Item -LiteralPath ([string]$member.staged) -Force -ErrorAction Stop
                        }
                    } catch {
                        Write-Log 'WARN' ("staged cleanup failed: {0}: {1}" -f [string]$member.component, $_.Exception.Message)
                    }
                }
                if ($null -ne $script:LockStream) {
                    try {
                        $script:LockStream.Dispose()
                    } catch {
                        Write-Log 'WARN' ("release install lock failed: {0}" -f $_.Exception.Message)
                    }
                    $script:LockStream = $null
                }
                if ($Plan.restart_gui -eq $true) {
                    $guiTarget = $null
                    foreach ($member in $Members) {
                        if ([string]$member.component -eq 'gui') { $guiTarget = [string]$member.target }
                    }
                    if ($null -ne $guiTarget) {
                        try {
                            $configPath = ''
                            if ($null -ne $Plan.config_path) { $configPath = [string]$Plan.config_path }
                            if ([string]::IsNullOrEmpty($configPath)) {
                                Start-Process -FilePath $guiTarget | Out-Null
                            } else {
                                $argumentText = '-c ' + (ConvertTo-WindowsCommandLineArg $configPath)
                                Start-Process -FilePath $guiTarget -ArgumentList $argumentText | Out-Null
                            }
                        } catch {
                            Write-Log 'WARN' ("restart gui failed: {0}" -f $_.Exception.Message)
                        }
                    }
                }
                exit 0
            } catch {
                Write-Log 'ERROR' ("unhandled helper error: {0}" -f $_.Exception.Message)
                exit 1
            }
        }
    """)


def generate_recovery_flow_functions_ps1() -> str:
    """生成恢复 Helper 的只读校验与按实际摘要恢复流程片段。"""
    return textwrap.dedent(r"""
        function Invoke-Recover {
            param($Members, [string]$PlanDigest)
            $state = Read-StateFile
            if ($null -eq $state) {
                Write-Log 'ERROR' 'recover: state missing or unreadable'
                exit 16
            }
            if ([string]$state['schema'] -ne '1') { exit 16 }
            if ([string]$state['transaction_id'] -ne $script:TransactionId) { exit 16 }
            if (([string]$state['plan_digest']).ToLowerInvariant() -ne $PlanDigest) { exit 16 }
            $phase = [string]$state['phase']
            $knownPhases = @('prepared', 'ready', 'replacing', 'validating',
                'rolling_back', 'recovery_required', 'committed', 'rolled_back',
                'cancelled')
            if ($knownPhases -notcontains $phase) { exit 16 }

            $oldPid = 0
            try { $oldPid = [int]$state['helper_pid'] } catch { $oldPid = 0 }
            $oldCreated = 0
            try { $oldCreated = [long]$state['helper_created_at'] } catch { $oldCreated = 0 }
            if ($oldPid -gt 0 -and $oldCreated -gt 0) {
                $epoch = Get-ProcessStartEpoch -ProcessId $oldPid
                if ($epoch -gt 0 -and [math]::Abs($epoch - $oldCreated) -le 2) { exit 17 }
            }

            if ($phase -eq 'committed' -or $phase -eq 'rolled_back' -or $phase -eq 'cancelled') {
                exit 0
            }

            $script:State = @{
                'transaction_id' = $script:TransactionId
                'plan_digest' = $PlanDigest
                'helper_pid' = [string]$PID
                'helper_created_at' = [string](Get-ProcessStartEpoch -ProcessId $PID)
                'initiator_pid' = [string]$state['initiator_pid']
                'initiator_created_at' = [string]$state['initiator_created_at']
                'phase' = $phase
            }
            $script:MemberOrder = @()
            $script:MemberState = @{}
            foreach ($member in $Members) {
                $component = [string]$member.component
                $script:MemberOrder += $component
                $backupKey = $component + '.backup_verified'
                $intentKey = $component + '.replace_intent'
                $replaceKey = $component + '.replace_done'
                $restoreKey = $component + '.restore_done'
                $script:MemberState[$component] = @{
                    'backup_verified' = ([string]$state[$backupKey] -eq 'true')
                    'replace_intent' = ([string]$state[$intentKey] -eq 'true')
                    'replace_done' = ([string]$state[$replaceKey] -eq 'true')
                    'restore_done' = ([string]$state[$restoreKey] -eq 'true')
                }
            }

            foreach ($member in $Members) {
                $component = [string]$member.component
                $targetPath = [string]$member.target
                $backupPath = [string]$member.backup
                $oldDigest = ([string]$member.old_sha256).ToLowerInvariant()
                $currentDigest = ''
                try {
                    $currentDigest = Get-SHA256 $targetPath
                } catch {
                    $currentDigest = ''
                }
                if ($currentDigest -eq $oldDigest) {
                    $script:MemberState[$component]['restore_done'] = $true
                    Save-State
                    continue
                }
                if (-not $script:MemberState[$component]['replace_intent']) {
                    Write-Log 'ERROR' ("recover unknown state: {0}" -f $component)
                    Set-RecoveryRequiredBestEffort
                    exit 16
                }
                if (-not (Test-Path -LiteralPath $backupPath -PathType Leaf)) {
                    Write-Log 'ERROR' ("recover backup missing: {0}" -f $component)
                    Set-RecoveryRequiredBestEffort
                    exit 16
                }
                $backupDigest = ''
                try {
                    $backupDigest = Get-SHA256 $backupPath
                } catch {
                    $backupDigest = ''
                }
                if ($backupDigest -ne $oldDigest) {
                    Write-Log 'ERROR' ("recover backup digest mismatch: {0}" -f $component)
                    Set-RecoveryRequiredBestEffort
                    exit 16
                }
                try {
                    $targetAttributes = (New-Object System.IO.FileInfo($targetPath)).Attributes
                    if ([int]$targetAttributes -eq -1) { $targetAttributes = $null }
                } catch [System.IO.FileNotFoundException] {
                    $targetAttributes = $null
                } catch [System.IO.DirectoryNotFoundException] {
                    $targetAttributes = $null
                } catch {
                    Write-Log 'ERROR' ("recover target inspect failed: {0}: {1}" -f $component, $_.Exception.Message)
                    Set-RecoveryRequiredBestEffort
                    exit 16
                }
                if ($null -ne $targetAttributes -and ($targetAttributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
                    Write-Log 'ERROR' ("recover target is reparse point: {0}" -f $component)
                    Set-RecoveryRequiredBestEffort
                    exit 16
                }
                try {
                    [System.IO.File]::Copy($backupPath, $targetPath, $true)
                    $restoredDigest = Get-SHA256 $targetPath
                } catch {
                    Write-Log 'ERROR' ("recover copy failed: {0}: {1}" -f $component, $_.Exception.Message)
                    Set-RecoveryRequiredBestEffort
                    exit 4
                }
                if ($restoredDigest -ne $oldDigest) {
                    Write-Log 'ERROR' ("recover restored digest mismatch: {0}" -f $component)
                    Set-RecoveryRequiredBestEffort
                    exit 4
                }
                $script:MemberState[$component]['restore_done'] = $true
                Save-State
            }

            foreach ($member in $Members) {
                $component = [string]$member.component
                $targetPath = [string]$member.target
                $oldDigest = ([string]$member.old_sha256).ToLowerInvariant()
                $finalDigest = ''
                try {
                    $finalDigest = Get-SHA256 $targetPath
                } catch {
                    $finalDigest = ''
                }
                if ($finalDigest -ne $oldDigest) {
                    Write-Log 'ERROR' ("recover final digest mismatch: {0}" -f $component)
                    Set-RecoveryRequiredBestEffort
                    exit 4
                }
            }
            Set-Phase 'rolled_back'
            exit 0
        }
    """)


def generate_install_helper_entry_ps1() -> str:
    """生成安装 Helper 的计划校验、安装锁与模式分派入口片段。"""
    return textwrap.dedent(r"""
        if ($Mode -ne 'Install' -and $Mode -ne 'Recover') { exit 10 }
        if ($TransactionId -notmatch '^[0-9a-f]{32}$') { exit 10 }
        if ((Split-Path -Leaf $script:TransactionDir) -ne $TransactionId) { exit 10 }
        if (-not (Test-Path -LiteralPath $script:PlanPath -PathType Leaf)) { exit 10 }
        if (-not (Test-Path -LiteralPath $script:PlanDigestPath -PathType Leaf)) { exit 10 }

        $planBytes = [System.IO.File]::ReadAllBytes($script:PlanPath)
        $planDigest = Get-SHA256Bytes $planBytes
        $storedDigest = ([System.IO.File]::ReadAllText($script:PlanDigestPath, [System.Text.Encoding]::UTF8)).Trim().ToLowerInvariant()
        if ($planDigest -ne $storedDigest) { exit 10 }

        $planText = [System.Text.Encoding]::UTF8.GetString($planBytes)
        try {
            $plan = ConvertFrom-Json -InputObject $planText
        } catch {
            exit 10
        }
        if ([int]$plan.schema -ne 1) { exit 10 }
        if ([string]$plan.plan_id -ne $TransactionId) { exit 10 }
        $installRoot = [string]$plan.install_root
        if ([string]::IsNullOrWhiteSpace($installRoot)) { exit 10 }
        $transactionRoot = Join-Path $installRoot '.2rpm-update'
        if (-not (Test-Path -LiteralPath $transactionRoot -PathType Container)) { exit 10 }

        $orderMap = @{ 'cli' = 0; 'gui' = 1 }
        $stableNames = @{ 'cli' = '2RPM.exe'; 'gui' = '2RPM-GUI.exe' }
        $members = @(@($plan.members) | Sort-Object { $orderMap[[string]$_.component] })
        if ($members.Count -eq 0) { exit 10 }
        if ((Split-Path -Leaf (Split-Path -Parent $script:TransactionDir)) -ne '.2rpm-update') { exit 10 }
        if ((Split-Path -Parent (Split-Path -Parent $script:TransactionDir)) -ne $installRoot) { exit 10 }
        $seenComponents = @{}
        foreach ($member in $members) {
            $component = [string]$member.component
            if ($component -ne 'cli' -and $component -ne 'gui') { exit 10 }
            if ($seenComponents.ContainsKey($component)) { exit 10 }
            $seenComponents[$component] = $true
            if ((Split-Path -Parent ([string]$member.staged)) -ne $script:TransactionDir) { exit 10 }
            if ((Split-Path -Parent ([string]$member.backup)) -ne $script:TransactionDir) { exit 10 }
            $targetPath = [string]$member.target
            if ((Split-Path -Parent $targetPath) -ne $installRoot) { exit 10 }
            if ((Split-Path -Leaf $targetPath) -ne $stableNames[$component]) { exit 10 }
        }

        try {
            $lockPath = Join-Path $transactionRoot 'install.lock'
            $script:LockStream = [System.IO.File]::Open($lockPath, [System.IO.FileMode]::OpenOrCreate, [System.IO.FileAccess]::ReadWrite, [System.IO.FileShare]::None)
        } catch {
            exit 11
        }

        if ($Mode -eq 'Recover') {
            Invoke-Recover -Members $members -PlanDigest $planDigest
        }

        try {
            foreach ($member in $members) {
                $staged = [string]$member.staged
                if (-not (Test-Path -LiteralPath $staged -PathType Leaf)) { exit 12 }
                if (([System.IO.FileInfo]$staged).Length -ne [long]$member.new_size) { exit 12 }
                if ((Get-SHA256 $staged) -ne ([string]$member.new_sha256).ToLowerInvariant()) { exit 12 }
                $target = [string]$member.target
                if (-not (Test-Path -LiteralPath $target -PathType Leaf)) { exit 13 }
                if (([System.IO.FileInfo]$target).Length -ne [long]$member.old_size) { exit 13 }
                if ((Get-SHA256 $target) -ne ([string]$member.old_sha256).ToLowerInvariant()) { exit 13 }
            }
        } catch {
            exit 12
        }

        Invoke-Install -Plan $plan -Members $members -PlanDigest $planDigest
    """)


def generate_install_helper_ps1() -> str:
    """组合安装 Helper 的基础、状态、安装与恢复片段为完整脚本。"""
    fragments = (
        generate_install_helper_prelude_ps1(),
        generate_common_base_functions_ps1(),
        generate_common_state_functions_ps1(),
        generate_helper_argument_functions_ps1(),
        generate_sha256_function_ps1(),
        generate_move_with_retry_ps1(),
        generate_install_state_functions_ps1(),
        generate_install_transaction_functions_ps1(),
        generate_install_flow_functions_ps1(),
        generate_recovery_flow_functions_ps1(),
        generate_install_helper_entry_ps1(),
    )
    return '\n'.join(fragment.rstrip('\n') for fragment in fragments) + '\n'


def render_install_helper() -> bytes:
    """返回确定性安装 Helper 字节：UTF-8 BOM 与 CRLF 标准化一次。"""
    text = generate_install_helper_ps1()
    normalized = text.replace('\r\n', '\n').replace('\r', '\n')
    if not normalized.endswith('\n'):
        normalized += '\n'
    return b'\xef\xbb\xbf' + normalized.replace('\n', '\r\n').encode('utf-8')
