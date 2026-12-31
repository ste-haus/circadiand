# Set up this Windows host so circadiand can put it to sleep over SSH.
# For Windows 10/11; run from an administrator PowerShell. Safe to rerun.
#
# Everything runs in a child scope: piped into iex, this leaves the session's
# preference variables alone, and a failure doesn't close the window.
& {
    $ErrorActionPreference = 'Stop'
    # Module functions don't see this scope's preference, so pass it to them too.
    $PSDefaultParameterValues = @{ '*:ErrorAction' = 'Stop' }
    $ProgressPreference = 'SilentlyContinue'
    Set-StrictMode -Version 2

    $CircadiandUrl = @@BASE_URL@@
    $InstallCommand = @@INSTALL_COMMAND@@
    $UserName = @@USERNAME@@
    $PublicKey = @@PUBLIC_KEY@@
    $SleepCommandPath = @@SLEEP_COMMAND_PATH@@

    $SshPort = 22
    $NoS3ExitCode = 2
    $TaskName = 'circadiand-sleep'
    $FirewallRuleName = 'circadiand-sshd'
    $BlockBegin = '# BEGIN circadiand (managed block, replaced on rerun)'
    $BlockEnd = '# END circadiand'
    $SystemSid = 'S-1-5-18'
    $AdministratorsSid = 'S-1-5-32-544'
    $UsersSid = 'S-1-5-32-545'
    $PasswordLength = 32

    $HiddenAccountsKey = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon\SpecialAccounts\UserList'
    $InstallDirectory = Join-Path $env:ProgramFiles 'circadiand'
    $SleepScriptPath = Join-Path $InstallDirectory 'sleep.ps1'
    $SshDirectory = Join-Path $env:ProgramData 'ssh'
    $SshdConfigPath = Join-Path $SshDirectory 'sshd_config'
    $SshdBackupPath = "$SshdConfigPath.circadiand.bak"
    $KeysFileName = "circadiand_${UserName}_keys"
    $KeysPath = Join-Path $SshDirectory $KeysFileName
    $PowerShellPath = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'

    # The scheduled task runs this. It sleeps, and only sleeps: without S3
    # there's no way to be sure Windows won't hibernate instead, so it refuses.
    $SleepScript = @'
param([switch]$Check)
$ErrorActionPreference = 'Stop'
trap { exit 1 }
Add-Type -Namespace Circadiand -Name Power -MemberDefinition @"
[DllImport("powrprof.dll")]
[return: MarshalAs(UnmanagedType.U1)]
public static extern bool GetPwrCapabilities(byte[] capabilities);

[DllImport("powrprof.dll", SetLastError = true)]
[return: MarshalAs(UnmanagedType.U1)]
public static extern bool SetSuspendState(
    [MarshalAs(UnmanagedType.U1)] bool hibernate,
    [MarshalAs(UnmanagedType.U1)] bool forceCritical,
    [MarshalAs(UnmanagedType.U1)] bool disableWakeEvent);

[DllImport("ntdll.dll")]
public static extern int RtlAdjustPrivilege(
    int privilege,
    [MarshalAs(UnmanagedType.U1)] bool enable,
    [MarshalAs(UnmanagedType.U1)] bool currentThread,
    [MarshalAs(UnmanagedType.U1)] out bool wasEnabled);
"@

# SYSTEM_POWER_CAPABILITIES.SystemS3
$systemS3Offset = 5
$capabilities = New-Object byte[] 256
if (-not [Circadiand.Power]::GetPwrCapabilities($capabilities)) { exit 1 }
if ($capabilities[$systemS3Offset] -eq 0) { exit 2 }  # no S3
if ($Check) { exit 0 }

# Give the SSH command time to return before the machine goes down.
Start-Sleep -Seconds 5

$shutdownPrivilege = 19
$wasEnabled = $false
[void][Circadiand.Power]::RtlAdjustPrivilege($shutdownPrivilege, $true, $false, [ref]$wasEnabled)
if (-not [Circadiand.Power]::SetSuspendState($false, $false, $false)) { exit 1 }
'@

    function New-RandomPassword {
        $sets = 'ABCDEFGHJKLMNPQRSTUVWXYZ', 'abcdefghijkmnopqrstuvwxyz', '23456789', '!#%+-_=?'
        $all = -join $sets
        $generator = [System.Security.Cryptography.RandomNumberGenerator]::Create()
        $bytes = New-Object byte[] 4
        $password = New-Object System.Security.SecureString
        for ($i = 0; $i -lt $PasswordLength; $i++) {
            # One from each set first, to satisfy complexity rules.
            $set = if ($i -lt $sets.Count) { $sets[$i] } else { $all }
            $generator.GetBytes($bytes)
            $password.AppendChar($set[[int]([BitConverter]::ToUInt32($bytes, 0) % $set.Length)])
        }
        $generator.Dispose()
        $password.MakeReadOnly()
        $password
    }

    function Get-AdministratorSids {
        # Get-LocalGroupMember fails on groups holding orphaned accounts.
        $group = Get-CimInstance Win32_Group -Filter "SID='$AdministratorsSid' AND LocalAccount=True"
        $adsi = [ADSI]"WinNT://$env:COMPUTERNAME/$($group.Name),group"
        foreach ($member in @($adsi.psbase.Invoke('Members'))) {
            $bytes = [byte[]]$member.GetType().InvokeMember('objectSid', 'GetProperty', $null, $member, $null)
            (New-Object System.Security.Principal.SecurityIdentifier($bytes, 0)).Value
        }
    }

    function Set-KeysFileAcl($Path, $UserSid) {
        $acl = New-Object System.Security.AccessControl.FileSecurity
        $acl.SetAccessRuleProtection($true, $false)
        $acl.SetOwner((New-Object System.Security.Principal.SecurityIdentifier($AdministratorsSid)))
        $grants = @(
            @($SystemSid, 'FullControl'),
            @($AdministratorsSid, 'FullControl'),
            @($UserSid, 'Read')
        )
        foreach ($grant in $grants) {
            $sid = New-Object System.Security.Principal.SecurityIdentifier($grant[0])
            $acl.AddAccessRule((New-Object System.Security.AccessControl.FileSystemAccessRule($sid, $grant[1], 'Allow')))
        }
        [System.IO.File]::SetAccessControl($Path, $acl)
    }

    # Checks, before anything changes.
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw 'circadiand setup: run this from an administrator PowerShell.'
    }
    if ([Environment]::Is64BitOperatingSystem -and -not [Environment]::Is64BitProcess) {
        throw 'circadiand setup: run this from 64-bit PowerShell.'
    }
    if (-not $SleepCommandPath.StartsWith("$env:SystemRoot\", [StringComparison]::OrdinalIgnoreCase)) {
        throw "circadiand setup: expected Windows to be installed where $SleepCommandPath can be written."
    }

    $existingUser = Get-LocalUser -Name $UserName -ErrorAction SilentlyContinue
    if ($existingUser) {
        $sid = $existingUser.SID.Value
        if ($sid -match '-50[0-9]$' -or (@(Get-AdministratorSids) -contains $sid)) {
            throw "circadiand setup: '$UserName' is a built-in or administrator account. Choose another with ?user="
        }
    }

    $temporarySleepScript = Join-Path ([System.IO.Path]::GetTempPath()) "circadiand-check-$([Guid]::NewGuid()).ps1"
    [System.IO.File]::WriteAllText($temporarySleepScript, $SleepScript)
    try {
        & $PowerShellPath -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $temporarySleepScript -Check
        $sleepCheck = $LASTEXITCODE
    }
    finally {
        Remove-Item -LiteralPath $temporarySleepScript -Force
    }
    if ($sleepCheck -eq $NoS3ExitCode) {
        throw 'circadiand setup: this machine does not report S3 sleep (it may use Modern Standby), which is not supported. Nothing was changed.'
    }
    if ($sleepCheck -ne 0) {
        throw "circadiand setup: couldn't check sleep support. Nothing was changed."
    }

    # OpenSSH Server
    if (-not (Get-Service -Name sshd -ErrorAction SilentlyContinue)) {
        Write-Host 'Installing OpenSSH Server...'
        $capability = Get-WindowsCapability -Online -Name 'OpenSSH.Server*' | Select-Object -First 1
        [void](Add-WindowsCapability -Online -Name $capability.Name)
    }
    Set-Service -Name sshd -StartupType Automatic
    # The first start writes the default sshd_config and host keys.
    Start-Service -Name sshd

    if (Get-NetFirewallRule -Name $FirewallRuleName -ErrorAction SilentlyContinue) {
        Enable-NetFirewallRule -Name $FirewallRuleName
    }
    else {
        [void](New-NetFirewallRule -Name $FirewallRuleName -DisplayName 'circadiand SSH' -Direction Inbound `
            -Action Allow -Protocol TCP -LocalPort $SshPort -Profile Domain, Private)
    }

    # Account
    if ($existingUser) {
        Write-Host "User '$UserName' already exists; leaving its password and groups alone."
        if (-not $existingUser.Enabled) {
            Write-Warning "'$UserName' is disabled, so it can't log in."
        }
    }
    else {
        [void](New-LocalUser -Name $UserName -Password (New-RandomPassword) -PasswordNeverExpires `
            -UserMayNotChangePassword -AccountNeverExpires -Description 'circadiand power control')
        # Keep it off the sign-in screen: a second visible account can stop a
        # single-user PC signing in automatically.
        if (-not (Test-Path -LiteralPath $HiddenAccountsKey)) {
            [void](New-Item -Path $HiddenAccountsKey -Force)
        }
        [void](New-ItemProperty -LiteralPath $HiddenAccountsKey -Name $UserName -Value 0 -PropertyType DWord -Force)
        Add-LocalGroupMember -SID $UsersSid -Member $UserName
        Write-Host "Created standard user '$UserName', hidden from the sign-in screen."
    }
    $userSid = (Get-LocalUser -Name $UserName).SID.Value

    # Key. A new account has no profile, so it lives next to sshd's own config.
    [System.IO.File]::WriteAllText($KeysPath, "$PublicKey`n", [System.Text.Encoding]::ASCII)
    Set-KeysFileAcl $KeysPath $userSid

    # Sleep command
    [void](New-Item -ItemType Directory -Path $InstallDirectory -Force)
    [System.IO.File]::WriteAllText($SleepScriptPath, $SleepScript)

    $action = New-ScheduledTaskAction -Execute $PowerShellPath `
        -Argument "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$SleepScriptPath`""
    $taskPrincipal = New-ScheduledTaskPrincipal -UserId $SystemSid -LogonType ServiceAccount -RunLevel Highest
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -ExecutionTimeLimit (New-TimeSpan -Minutes 5) -MultipleInstances IgnoreNew
    [void](Register-ScheduledTask -TaskName $TaskName -Action $action -Principal $taskPrincipal `
        -Settings $settings -Force)

    # SYSTEM and Administrators keep full control; the account may read and run.
    $scheduler = New-Object -ComObject Schedule.Service
    $scheduler.Connect()
    $scheduler.GetFolder('\').GetTask($TaskName).SetSecurityDescriptor(
        "D:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;GRGX;;;$userSid)", 0)

    # What the SSH command runs. It only starts the task, so it returns before
    # the machine sleeps.
    $wrapper = @(
        '@echo off',
        "`"$env:SystemRoot\System32\schtasks.exe`" /run /tn `"$TaskName`""
    )
    [System.IO.File]::WriteAllText($SleepCommandPath, ($wrapper -join "`r`n") + "`r`n", [System.Text.Encoding]::ASCII)

    # sshd_config. Match blocks run to the next Match or the end of the file,
    # so ours goes last.
    $current = [System.IO.File]::ReadAllText($SshdConfigPath)
    $managed = '(?ms)^' + [regex]::Escape($BlockBegin) + '.*?^' + [regex]::Escape($BlockEnd) + '[ \t]*\r?\n?'
    $block = @(
        $BlockBegin,
        "Match User $UserName",
        "    AuthorizedKeysFile __PROGRAMDATA__/ssh/$KeysFileName",
        '    AuthenticationMethods publickey',
        '    PasswordAuthentication no',
        $BlockEnd
    ) -join "`r`n"
    $updated = [regex]::Replace($current, $managed, '').TrimEnd() + "`r`n`r`n" + $block + "`r`n"

    $sshdPath = (Get-CimInstance Win32_Service -Filter "Name='sshd'").PathName
    $sshdPath = if ($sshdPath -match '^"([^"]+)"') { $Matches[1] } else { ($sshdPath -split ' -')[0] }

    if ($updated -ne $current) {
        Copy-Item -LiteralPath $SshdConfigPath -Destination $SshdBackupPath -Force
        try {
            [System.IO.File]::WriteAllText($SshdConfigPath, $updated, (New-Object System.Text.UTF8Encoding($false)))
            & $sshdPath -t -f $SshdConfigPath
            if ($LASTEXITCODE -ne 0) {
                throw 'circadiand setup: sshd rejected the new sshd_config; the previous one was restored.'
            }
            Restart-Service -Name sshd
        }
        catch {
            Copy-Item -LiteralPath $SshdBackupPath -Destination $SshdConfigPath -Force
            Restart-Service -Name sshd
            throw
        }
    }

    # sshd keeps the first value it reads, so an earlier Match block that covers
    # this user would override ours.
    foreach ($line in ([regex]::Replace($current, $managed, '') -split '\r?\n')) {
        if ($line -notmatch '^\s*Match\s+([^#]+)') { continue }
        $criteria = $Matches[1]
        $applies = $criteria -match '^All\b'
        if ($criteria -match '(^|\s)User\s+"?([^\s"]+)') {
            $hits = @($Matches[2] -split ',' | Where-Object { $UserName -like ($_ -replace '^!' -replace '@.*$') })
            $applies = $hits.Count -gt 0 -and -not ($hits -like '!*')
        }
        if ($applies) {
            Write-Warning "'$($line.Trim())' in $SshdConfigPath comes before the circadiand block and may override it."
        }
    }

    # Summary
    if (Get-NetConnectionProfile | Where-Object { $_.NetworkCategory -eq 'Public' }) {
        Write-Warning 'A network is set to Public, so ping and SSH may be blocked. The profile was not changed.'
    }

    $name = $env:COMPUTERNAME.ToLowerInvariant()
    $address = '<address>'
    $mac = '<mac>'
    $route = Get-NetRoute -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue |
        Sort-Object -Property RouteMetric | Select-Object -First 1
    if ($route) {
        $ip = Get-NetIPAddress -InterfaceIndex $route.ifIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue |
            Select-Object -First 1
        if ($ip) { $address = $ip.IPAddress }
        $adapter = Get-NetAdapter -InterfaceIndex $route.ifIndex -ErrorAction SilentlyContinue
        if ($adapter) { $mac = $adapter.MacAddress.Replace('-', ':').ToLowerInvariant() }
    }

    Write-Host @"

Done. This host is set up for circadiand at $CircadiandUrl
  - OpenSSH Server is running and starts automatically
  - an account created by this script is hidden from the sign-in screen
  - '$UserName' accepts the circadiand SSH key and no password over SSH
  - $SleepCommandPath puts this machine to sleep
To run this again: $InstallCommand

Example circadiand config entry:

  ${name}:
    host: "$address"
    power:
      up: wol
      down: windows
    methods:
      - type: wol
        mac: "$mac"
      - type: windows
        username: "$UserName"
      - type: ping

Wake-on-LAN also has to be enabled in the firmware and on the network adapter.
Windows may block ping by default; allow ICMP echo requests for the ping check.
"@
}
