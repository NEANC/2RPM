#!/usr/bin/env python3
# -_- coding: utf-8 -_-
"""旧事务 Helper 的固化测试夹具：只读文本，测试运行时写入临时事务。"""

LEGACY_HELPER_TEXT = r'''# 2RPM 最小安装 Helper：处理 Install 与 Recover 模式，按冻结计划备份、替换、验证或恢复成员。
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
$script:State = @{}
$script:MemberOrder = @()
$script:MemberState = @{}
$script:LockStream = $null

function Write-Log {
    # 把诊断写入事务目录，不触碰安装目标，也不输出到标准流。
    param([string]$Level, [string]$Message)
    try {
        $line = '{0} | {1} | {2}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss.fff'), $Level, $Message
        Add-Content -LiteralPath $script:LogPath -Value $line -Encoding UTF8
    } catch {
    }
}

function Get-SHA256File {
    # 以只读流计算文件 SHA256，返回小写十六进制摘要。
    param([string]$Path)
    $stream = $null
    $hashAlgorithm = $null
    try {
        $stream = [System.IO.File]::OpenRead($Path)
        $hashAlgorithm = [System.Security.Cryptography.SHA256]::Create()
        $hash = $hashAlgorithm.ComputeHash($stream)
        return ([BitConverter]::ToString($hash)).Replace('-', '').ToLowerInvariant()
    } finally {
        if ($null -ne $hashAlgorithm) { $hashAlgorithm.Dispose() }
        if ($null -ne $stream) { $stream.Dispose() }
    }
}

function Get-SHA256Bytes {
    # 计算字节数组的 SHA256，用于校验计划原始字节。
    param([byte[]]$Bytes)
    $hashAlgorithm = [System.Security.Cryptography.SHA256]::Create()
    try {
        return ([BitConverter]::ToString($hashAlgorithm.ComputeHash($Bytes))).Replace('-', '').ToLowerInvariant()
    } finally {
        $hashAlgorithm.Dispose()
    }
}

function Format-Bool {
    # 把布尔值固定写为 true 或 false。
    param($Value)
    if ($Value) { return 'true' }
    return 'false'
}

function Read-StatePhase {
    # 只读解析状态文件中的 phase；缺失或损坏时返回空串。
    try {
        $text = [System.IO.File]::ReadAllText($script:StatePath, [System.Text.Encoding]::UTF8)
    } catch {
        return ''
    }
    $match = [regex]::Match($text, '(?m)^\s*phase\s*=\s*(.*?)\s*$')
    if (-not $match.Success) { return '' }
    return $match.Groups[1].Value
}

function Write-State {
    # 先写临时文件并刷盘，再用 Move-Item -Force 原子替换状态文件。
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
    Move-Item -LiteralPath $temporary -Destination $script:StatePath -Force
}

function Save-State {
    # 写状态并读回校验；读回不明时立即停止后续写入。
    Write-State
    $readBack = Read-StatePhase
    if ($readBack -ne [string]$script:State['phase']) {
        Write-Log 'ERROR' ("state read back mismatch: '{0}'" -f $readBack)
        exit 14
    }
}

function Set-Phase {
    # 设置阶段并持久化，读回不符时停止写目标。
    param([string]$Phase)
    $script:State['phase'] = $Phase
    Save-State
}

function Get-ProcessStartEpoch {
    # 读取进程创建时间（epoch 秒）；不存在返回 -1，存在但读取失败返回 -2。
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

function Wait-InitiatorExit {
    # 仅含 GUI 成员时等待发起进程退出；超时返回 false 且不写目标。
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

function Format-Argument {
    # 按 Windows 命令行规则为含空白或引号的参数加引号。
    param([string]$Value)
    if ([string]::IsNullOrEmpty($Value)) { return '""' }
    if ($Value -notmatch '[ \t\r\n"]') { return $Value }
    $escaped = $Value -replace '"', '\"'
    return '"' + $escaped + '"'
}

function Invoke-VerifyExe {
    # 同步运行新版自检入口并返回退出码；不设超时，绝不终止外部进程。
    param([string]$File, [string]$ExpectedSha, [string]$ExpectedVersion)
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $File
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.WorkingDirectory = Split-Path -Parent $File
    $psi.Arguments = '--self-update-verify --expected-sha256 ' + (Format-Argument $ExpectedSha) + ' --expected-version ' + (Format-Argument $ExpectedVersion)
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
    # 按逆序用备份恢复已改目标并复验旧摘要；恢复失败进入 recovery_required。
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
                $currentDigest = Get-SHA256File $targetPath
            } catch {
                $currentDigest = ''
            }
            if ($currentDigest -ne $oldDigest) {
                if (-not (Test-Path -LiteralPath $backup -PathType Leaf)) {
                    throw 'backup missing'
                }
                [System.IO.File]::Copy($backup, $targetPath, $true)
                $currentDigest = Get-SHA256File $targetPath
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

function Read-StateFile {
    # 只读解析 state.ini 的键值；缺失或不可读时返回 $null。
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
    # 尽力写入 recovery_required；写入失败也不改变调用方既定的退出码。
    $script:State['phase'] = 'recovery_required'
    try {
        Write-State
    } catch {
        Write-Log 'ERROR' ("write recovery_required failed: {0}" -f $_.Exception.Message)
    }
}

function Invoke-Recover {
    # Recover 模式：锁内重读状态，按实际目标摘要恢复；不重启 GUI、不删除证据。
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

    # 以当前 Helper 身份重建可写状态，保留发起者字段与成员标志。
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
            $currentDigest = Get-SHA256File $targetPath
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
            $backupDigest = Get-SHA256File $backupPath
        } catch {
            $backupDigest = ''
        }
        if ($backupDigest -ne $oldDigest) {
            Write-Log 'ERROR' ("recover backup digest mismatch: {0}" -f $component)
            Set-RecoveryRequiredBestEffort
            exit 16
        }
        # 不依赖 Test-Path：悬空符号链接会被误判为不存在而绕过重解析检查。
        try {
            $targetAttributes = (New-Object System.IO.FileInfo($targetPath)).Attributes
            # FileInfo 对缺失文件返回 -1，按目标缺失处理而非重解析点。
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
            $restoredDigest = Get-SHA256File $targetPath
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

    # 全部成员按实际目标摘要复验通过后才记录已回滚。
    foreach ($member in $Members) {
        $component = [string]$member.component
        $targetPath = [string]$member.target
        $oldDigest = ([string]$member.old_sha256).ToLowerInvariant()
        $finalDigest = ''
        try {
            $finalDigest = Get-SHA256File $targetPath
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

# 只接受 Install 或 Recover 模式与合法事务标识；未知模式不写任何文件。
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

# 取得安装目录级排他锁；失败即退出且不改目标。
try {
    $lockPath = Join-Path $transactionRoot 'install.lock'
    $script:LockStream = [System.IO.File]::Open($lockPath, [System.IO.FileMode]::OpenOrCreate, [System.IO.FileAccess]::ReadWrite, [System.IO.FileShare]::None)
} catch {
    exit 11
}

if ($Mode -eq 'Recover') {
    Invoke-Recover -Members $members -PlanDigest $planDigest
}

# 首改目标前复核暂存文件与目标旧摘要。
try {
    foreach ($member in $members) {
        $staged = [string]$member.staged
        if (-not (Test-Path -LiteralPath $staged -PathType Leaf)) { exit 12 }
        if (([System.IO.FileInfo]$staged).Length -ne [long]$member.new_size) { exit 12 }
        if ((Get-SHA256File $staged) -ne ([string]$member.new_sha256).ToLowerInvariant()) { exit 12 }
        $target = [string]$member.target
        if (-not (Test-Path -LiteralPath $target -PathType Leaf)) { exit 13 }
        if (([System.IO.FileInfo]$target).Length -ne [long]$member.old_size) { exit 13 }
        if ((Get-SHA256File $target) -ne ([string]$member.old_sha256).ToLowerInvariant()) { exit 13 }
    }
} catch {
    exit 12
}

$script:State = @{
    'transaction_id' = $TransactionId
    'plan_digest' = $planDigest
    'helper_pid' = [string]$PID
    'helper_created_at' = [string](Get-ProcessStartEpoch -ProcessId $PID)
    'initiator_pid' = [string]$plan.initiator_pid
    'initiator_created_at' = [string]$plan.initiator_created_at
    'phase' = 'prepared'
}
foreach ($member in $members) {
    $component = [string]$member.component
    $script:MemberOrder += $component
    $script:MemberState[$component] = @{
        'backup_verified' = $false
        'replace_intent' = $false
        'replace_done' = $false
        'restore_done' = $false
    }
}
Set-Phase 'prepared'

try {
    # 逐成员独立复制目标到备份并复验，全部完成后才写 ready。
    foreach ($member in $members) {
        $component = [string]$member.component
        try {
            [System.IO.File]::Copy([string]$member.target, [string]$member.backup, $true)
            $backupDigest = Get-SHA256File ([string]$member.backup)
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
    foreach ($member in $members) {
        if ([string]$member.component -eq 'gui') { $hasGui = $true }
    }
    if ($hasGui) {
        if (-not (Wait-InitiatorExit $plan)) {
            Set-Phase 'cancelled'
            exit 2
        }
    }

    # 固定 cli→gui 顺序替换；先写首改意图，再复制并复验新摘要。
    Set-Phase 'replacing'
    foreach ($member in $members) {
        $component = [string]$member.component
        $script:MemberState[$component]['replace_intent'] = $true
        Save-State
        try {
            [System.IO.File]::Copy([string]$member.staged, [string]$member.target, $true)
            $newDigest = Get-SHA256File ([string]$member.target)
            if ($newDigest -ne ([string]$member.new_sha256).ToLowerInvariant()) {
                throw 'target digest mismatch after copy'
            }
        } catch {
            Write-Log 'ERROR' ("replace failed: {0}: {1}" -f $component, $_.Exception.Message)
            Invoke-Rollback $members
            exit 3
        }
        $script:MemberState[$component]['replace_done'] = $true
        Save-State
    }

    # 逐目标运行只读自检；任一失败按实际已改目标整体回滚。
    Set-Phase 'validating'
    foreach ($member in $members) {
        $component = [string]$member.component
        try {
            $code = Invoke-VerifyExe ([string]$member.target) ([string]$member.new_sha256).ToLowerInvariant() ([string]$member.version)
        } catch {
            Write-Log 'ERROR' ("verify start failed: {0}: {1}" -f $component, $_.Exception.Message)
            $code = 1
        }
        if ($code -ne 0) {
            Write-Log 'ERROR' ("verify failed: {0} exit {1}" -f $component, $code)
            Invoke-Rollback $members
            exit 3
        }
    }

    # 全部通过才提交；只删除本事务暂存文件，保留恢复所需备份。
    Set-Phase 'committed'
    foreach ($member in $members) {
        try {
            if (Test-Path -LiteralPath ([string]$member.staged)) {
                Remove-Item -LiteralPath ([string]$member.staged) -Force -ErrorAction Stop
            }
        } catch {
            Write-Log 'WARN' ("staged cleanup failed: {0}: {1}" -f [string]$member.component, $_.Exception.Message)
        }
    }
    # 安装已提交，先释放安装锁再按计划重启 GUI。
    if ($null -ne $script:LockStream) {
        try {
            $script:LockStream.Dispose()
        } catch {
            Write-Log 'WARN' ("release install lock failed: {0}" -f $_.Exception.Message)
        }
        $script:LockStream = $null
    }
    if ($plan.restart_gui -eq $true) {
        $guiTarget = $null
        foreach ($member in $members) {
            if ([string]$member.component -eq 'gui') { $guiTarget = [string]$member.target }
        }
        if ($null -ne $guiTarget) {
            try {
                $configPath = ''
                if ($null -ne $plan.config_path) { $configPath = [string]$plan.config_path }
                if ([string]::IsNullOrEmpty($configPath)) {
                    Start-Process -FilePath $guiTarget | Out-Null
                } else {
                    $argumentText = '-c ' + (Format-Argument $configPath)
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
'''