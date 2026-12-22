[CmdletBinding()]
param(
    [ValidateSet('Launch', 'ListCampaigns', 'Preflight', 'VerifyScope', 'Install', 'Disable', 'PrepareCertificate')]
    [string]$Mode = 'Launch',
    [string]$Bind,
    [string]$Network,
    [string]$PythonPath,
    [string]$Campaign,
    [string]$Peer,
    [string]$TlsDirectory,
    [switch]$RenewCertificate,
    [switch]$AllowPeer,
    [ValidatePattern('^[a-f0-9]{64}$')]
    [string]$ExpectedScope,
    [switch]$TrustNetwork,
    [switch]$Background,
    [switch]$Resume,
    [switch]$OpenAdmin
)

$ErrorActionPreference = 'Stop'
$TabletPort = 48744
$CertificatePort = 48745
$CertificateScript = Join-Path $PSScriptRoot 'Prepare-TabletCertificate.ps1'
$TabletScript = Join-Path $PSScriptRoot 'tablet.py'

function Test-Administrator {
    $principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
    $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Get-ScopeHash($context) {
    $sha = [Security.Cryptography.SHA256]::Create()
    try {
        $data = [Text.Encoding]::UTF8.GetBytes(($context | ConvertTo-Json -Depth 3 -Compress))
        [BitConverter]::ToString($sha.ComputeHash($data)).Replace('-', '').ToLowerInvariant()
    } finally {
        $sha.Dispose()
    }
}

function Get-TabletCertificate([string]$Address, [bool]$Renew) {
    if (!$Address) { throw 'PrepareCertificate requires the PC address in -Bind.' }
    $options = @{ Bind = $Address; Renew = $Renew }
    if ($TlsDirectory) { $options.Directory = $TlsDirectory }
    $summary = & $CertificateScript @options
    $summary | ConvertFrom-Json
}

function Confirm-PeerAddress([string]$Address, [string]$LocalAddress, [string]$Subnet) {
    $peerIp = $null
    if (!$Address -or ![Net.IPAddress]::TryParse($Address, [ref]$peerIp) -or
        $peerIp.AddressFamily -ne [Net.Sockets.AddressFamily]::InterNetwork -or
        $peerIp.ToString() -cne $Address -or $Address -eq $LocalAddress) {
        throw 'Use the iPhone IPv4 address shown in Wi-Fi settings. It must differ from the PC address.'
    }
    $bytes = $peerIp.GetAddressBytes()
    if (!($bytes[0] -eq 10 -or ($bytes[0] -eq 172 -and $bytes[1] -ge 16 -and $bytes[1] -le 31) -or
          ($bytes[0] -eq 192 -and $bytes[1] -eq 168))) {
        throw 'The iPhone must use a private IPv4 address on the shared Wi-Fi network.'
    }
    $network, $prefix = $Subnet.Split('/')
    $bits = [int]$prefix
    if ($bits -lt 1 -or $bits -gt 31) { throw 'The selected adapter must have a usable directly attached subnet.' }
    $mask = ([Net.IPAddress]::Parse((Get-Netmask $bits))).GetAddressBytes()
    $base = ([Net.IPAddress]::Parse($network)).GetAddressBytes()
    $hostBits = 0
    $broadcast = $true
    for ($i = 0; $i -lt 4; $i++) {
        if (($bytes[$i] -band $mask[$i]) -ne $base[$i]) {
            throw "The iPhone address is outside the selected subnet ($Subnet)."
        }
        $inverse = 255 -bxor $mask[$i]
        $hostBits = $hostBits -bor ($bytes[$i] -band $inverse)
        if (($bytes[$i] -band $inverse) -ne $inverse) { $broadcast = $false }
    }
    if ($bits -le 30 -and ($hostBits -eq 0 -or $broadcast)) {
        throw 'Use the iPhone host address instead of a network or broadcast address.'
    }
    $peerIp.ToString()
}

function Get-TabletPython([string]$Command = $PythonPath, [switch]$VerifyLibraries) {
    if (!$Command) { $Command = (Get-Command python.exe -CommandType Application | Select-Object -First 1).Source }
    $probeCode = 'import json, sys; print(json.dumps(dict(launch=sys.executable, process=sys._base_executable, supported=sys.version_info >= (3, 10))))'
    if ($VerifyLibraries) {
        $probeCode = 'import os, sys; sys.path.insert(0, os.path.dirname(sys.argv[1])); import tablet; from PIL import Image; Image.new(''RGB'', (1, 1)); ' + $probeCode
    }
    $arguments = @('-Xutf8', '-B')
    if ($Background) { $arguments += '-I' }
    $probe = if ($VerifyLibraries) { & $Command @arguments -c $probeCode $TabletScript 2>$null }
        else { & $Command @arguments -c $probeCode }
    if ($LASTEXITCODE -ne 0 -or !$probe) { throw 'Camp Atlas requires a working Python 3.10 or later installation.' }
    $runtime = $probe | ConvertFrom-Json
    if (!$runtime.supported) { throw 'Camp Atlas requires Python 3.10 or later.' }
    foreach ($attribute in @('launch', 'process')) {
        $path = $runtime.$attribute
        if ([IO.Path]::GetFileName($path) -ine 'python.exe') {
            throw 'Camp Atlas requires the full path to a working python.exe.'
        }
        $runtime.$attribute = (Resolve-Path -LiteralPath $path).ProviderPath
    }
    $runtime
}

function Get-TabletCampaigns($runtime) {
    $arguments = @('-Xutf8', '-B')
    if ($Background) { $arguments += '-I' }
    $raw = & $runtime.launch @arguments $TabletScript --list-campaigns
    if ($LASTEXITCODE -ne 0 -or !$raw) { throw 'Could not list campaigns. See the Python message above.' }
    $raw | ConvertFrom-Json
}

function Select-TabletCampaign($options) {
    $choices = @($options.campaigns.PSObject.Properties)
    if ($Campaign) {
        if (!($choices.Name -ccontains $Campaign)) {
            throw "Campaign '$Campaign' is unavailable. Run -Mode ListCampaigns to find the local campaign key."
        }
        return $Campaign
    }
    if ($Background -or $choices.Count -eq 1) { return $options.default }
    Write-Host 'Choose one campaign to share with paired screens.'
    for ($i = 0; $i -lt $choices.Count; $i++) {
        $label = $choices[$i].Value -replace '\p{C}', ''
        Write-Host "  $($i + 1). $label [$($choices[$i].Name)]"
    }
    $answer = Read-Host 'Enter the campaign number, or press Enter to cancel'
    if (!$answer) { return }
    $index = 0
    if (![int]::TryParse($answer, [ref]$index) -or $index -lt 1 -or $index -gt $choices.Count) {
        throw 'Choose a campaign number from the list, or pass -Campaign with its local key.'
    }
    $choices[$index - 1].Name
}

function Get-TabletNetwork($selection) {
    $adapters = @(Get-NetAdapter -InterfaceIndex $selection.index -ErrorAction SilentlyContinue)
    if ($adapters.Count -ne 1) { return }
    $adapter = $adapters[0]
    $profiles = @(Get-NetConnectionProfile -InterfaceIndex $selection.index -ErrorAction SilentlyContinue)
    $routes = @(Get-NetRoute -InterfaceIndex $selection.index -DestinationPrefix $selection.network `
        -AddressFamily IPv4 -PolicyStore ActiveStore -ErrorAction SilentlyContinue | Where-Object NextHop -eq '0.0.0.0')
    if (!$adapter.HardwareInterface -or $adapter.Status -ne 'Up' -or $adapter.Name -cne $selection.adapter -or
        [Management.Automation.WildcardPattern]::ContainsWildcardCharacters($adapter.Name) -or
        $profiles.Count -ne 1 -or $routes.Count -eq 0) { return }
    $profile = $profiles[0]
    if ([string]$profile.NetworkCategory -notin 'Public', 'Private' -or !$profile.Name -or !$adapter.InterfaceGuid -or
        ($Background -and !$profile.InstanceID)) { return }
    [pscustomobject]@{
        bind = $selection.bind; network = $selection.network; adapter = $adapter.Name; index = [int]$selection.index
        profile = [string]$profile.NetworkCategory; networkName = $profile.Name; hasGateway = $selection.hasGateway
        adapterId = [string]$adapter.InterfaceGuid; profileId = [string]$profile.InstanceID
    }
}

function Get-ExplicitTabletNetwork($runtime, [string]$Address, [string]$Subnet) {
    $discovery = @('-Xutf8', '-B')
    if ($Background) { $discovery += '-I' }
    $discovery += @($TabletScript, '--discover')
    if ($Address) { $discovery += @('--bind', $Address, '--network', $Subnet) }
    $rawSelection = & $runtime.launch @discovery
    if ($LASTEXITCODE -ne 0 -or !$rawSelection) { throw 'Camp Atlas could not verify the selected Windows network. Connect this PC to the same local network as the other screen and try again.' }
    $validatedNetwork = Get-TabletNetwork ($rawSelection | ConvertFrom-Json)
    if (!$validatedNetwork) {
        throw 'Select an active physical adapter with a directly connected private IPv4 subnet and a Windows Public or Private network profile.'
    }
    $validatedNetwork
}

function Get-BackgroundNetworks($runtime) {
    $raw = & $runtime.launch -Xutf8 -B -I $TabletScript --list-networks
    if ($LASTEXITCODE -ne 0 -or !$raw) { throw 'Camp Atlas could not list local networks. Connect to a trusted Wi-Fi or Ethernet network and try again.' }
    foreach ($selection in ($raw | ConvertFrom-Json)) { Get-TabletNetwork $selection }
}

function Get-TabletContext($runtime = (Get-TabletPython), $validatedNetwork = $null) {
    if ([bool]$Bind -ne [bool]$Network) { throw 'Use -Bind and -Network together.' }
    if (!$validatedNetwork) { $validatedNetwork = Get-ExplicitTabletNetwork $runtime $Bind $Network }
    $scope = [ordered]@{
        bind = $validatedNetwork.bind; network = $validatedNetwork.network; adapter = $validatedNetwork.adapter; index = $validatedNetwork.index
        # A Windows venv redirects to its base python.exe, which owns the listening socket.
        profile = $validatedNetwork.profile; networkName = $validatedNetwork.networkName; python = $runtime.process; port = $TabletPort
    }
    if ($Peer) {
        $scope['peer'] = Confirm-PeerAddress $Peer $scope.bind $scope.network
        $scope['bootstrapPort'] = $CertificatePort
    }
    $hash = Get-ScopeHash ([ordered]@{
        scope = $scope; adapterId = $validatedNetwork.adapterId; profileId = $validatedNetwork.profileId
    })
    $scope['scope'] = $hash
    $scope['ruleName'] = 'CampAtlas.Tablet.' + $hash.Substring(0, 24)
    [pscustomobject]$scope
}

function Get-RuleDescription($context) {
    "Camp Atlas paired second-screen access. Scope $($context.scope)"
}

function Get-Netmask([int]$prefix) {
    $octets = for ($i = 0; $i -lt 4; $i++) {
        $bits = [Math]::Min(8, [Math]::Max(0, $prefix - (8 * $i)))
        [int](256 - [Math]::Pow(2, 8 - $bits))
    }
    $octets -join '.'
}

function Get-TabletPorts($context) {
    if ($context.peer) { $context.port; $context.bootstrapPort }
    else { $context.port }
}

function Get-ScopedRule($context, [string]$store) {
    try {
        $rules = @(Get-NetFirewallRule -PolicyStore $store -Name $context.ruleName)
    } catch {
        if ($_.FullyQualifiedErrorId -like 'CmdletizationQuery_NotFound_InstanceID,*') { return }
        throw
    }
    if (!$rules.Count) { return }
    if ($rules.Count -ne 1) { throw "Multiple firewall rules match $($context.ruleName). Resolve the conflict before setup." }
    $rule = $rules[0]
    $address = $rule | Get-NetFirewallAddressFilter
    $port = $rule | Get-NetFirewallPortFilter
    $iface = $rule | Get-NetFirewallInterfaceFilter
    $app = $rule | Get-NetFirewallApplicationFilter
    $subnet, $prefix = $context.network.Split('/')
    $masked = "$subnet/$(Get-Netmask ([int]$prefix))"
    $remote = if ($context.peer) {
        @($context.peer, "$($context.peer)/32", "$($context.peer)/255.255.255.255")
    } else {
        @($context.network, $masked)
    }
    $ports = @(Get-TabletPorts $context | ForEach-Object { [string]$_ } | Sort-Object)
    $actual = @($port.LocalPort | ForEach-Object { [string]$_ } | Sort-Object)
    if ($rule.Description -cne (Get-RuleDescription $context) -or [string]$rule.Profile -ne $context.profile -or
        [string]$rule.Direction -ne 'Inbound' -or [string]$rule.Action -ne 'Allow' -or
        [string]$rule.EdgeTraversalPolicy -ne 'Block' -or [string]$port.Protocol -notin 'TCP', '6' -or
        ($actual -join ',') -cne ($ports -join ',') -or
        @($address.LocalAddress).Count -ne 1 -or [string]$address.LocalAddress -notin @(
            $context.bind, "$($context.bind)/32", "$($context.bind)/255.255.255.255") -or
        @($address.RemoteAddress).Count -ne 1 -or [string]$address.RemoteAddress -notin $remote -or
        @($iface.InterfaceAlias).Count -ne 1 -or [string]$iface.InterfaceAlias -cne $context.adapter -or
        [string]$app.Program -ine $context.python) {
        throw "Firewall rule $($context.ruleName) in $store has a different scope. It was left intact."
    }
    $rule
}

function Test-FirewallReady($context) {
    $profile = Get-NetFirewallProfile -PolicyStore ActiveStore -Name $context.profile
    [string]$profile.Enabled -eq 'True' -and [string]$profile.AllowLocalFirewallRules -ne 'False'
}

function Get-RuleStatus($context) {
    $saved = Get-ScopedRule $context 'PersistentStore'
    $live = Get-ScopedRule $context 'ActiveStore'
    if (!$saved) {
        if ($live) { throw "Firewall rule $($context.ruleName) is supplied by another policy store. It was left intact." }
        return 'missing'
    }
    if ([string]$saved.Enabled -ne 'True') {
        if ([string]$live.Enabled -eq 'True') { throw "Another policy store is enabling $($context.ruleName). It was left intact." }
        return 'disabled'
    }
    if ([string]$live.Enabled -eq 'True') { return 'ready' }
    'inactive'
}

function Get-LaunchFirewall($context) {
    try {
        @{ firewallReady = Test-FirewallReady $context; ruleStatus = Get-RuleStatus $context }
    } catch {
        $denied = $_.CategoryInfo.Category -eq 'PermissionDenied' -or
            $_.FullyQualifiedErrorId -match '0x80070005|0x80041003'
        if (!$denied -or (Test-Administrator)) { throw }
        @{ firewallReady = $null; ruleStatus = 'administrator-read-required' }
    }
}

function Get-UserPythonCandidates {
    $local = [Environment]::GetFolderPath([Environment+SpecialFolder]::LocalApplicationData)
    if (!$local) { return }
    $programs = Join-Path $local 'Programs'
    $directory = Join-Path $programs 'Python'
    foreach ($path in @($local, $programs, $directory)) {
        $item = Get-Item -LiteralPath $path -ErrorAction SilentlyContinue
        if (!$item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { return }
    }
    $user = [Security.Principal.WindowsIdentity]::GetCurrent().User
    foreach ($installation in (Get-ChildItem -LiteralPath $directory -Directory)) {
        if ($installation.Name -notmatch '^Python3[1-9][0-9](?:-arm64)?$' -or
            ($installation.Attributes -band [IO.FileAttributes]::ReparsePoint)) { continue }
        $program = Get-Item -LiteralPath (Join-Path $installation.FullName 'python.exe') -ErrorAction SilentlyContinue
        if (!$program -or $program.PSIsContainer -or ($program.Attributes -band [IO.FileAttributes]::ReparsePoint)) { continue }
        $acl = Get-Acl -LiteralPath $program.FullName -ErrorAction SilentlyContinue
        if ($acl -and $acl.GetOwner([Security.Principal.SecurityIdentifier]) -eq $user) { $program.FullName }
    }
}

function Select-BackgroundRuntime($runtime, $validatedNetwork) {
    $primary = Get-TabletContext $runtime $validatedNetwork
    $firewall = $null
    if (!$Resume -or $primary.scope -ceq $ExpectedScope) {
        $firewall = Get-LaunchFirewall $primary
        if ($firewall.firewallReady -eq $true -and $firewall.ruleStatus -eq 'ready') {
            return @{ runtime = $runtime; context = $primary; firewall = $firewall }
        }
    }
    foreach ($program in (Get-UserPythonCandidates)) {
        if ($program -ieq $primary.python) { continue }
        $context = Get-TabletContext @{ process = $program } $validatedNetwork
        if ($Resume -and $context.scope -cne $ExpectedScope) { continue }
        $candidateFirewall = Get-LaunchFirewall $context
        if ($candidateFirewall.firewallReady -ne $true -or $candidateFirewall.ruleStatus -ne 'ready') { continue }
        $signature = Get-AuthenticodeSignature -LiteralPath $program
        if ($signature.Status -ne 'Valid' -or
            $signature.SignerCertificate.Subject -notmatch '(?:^|,\s*)CN=Python Software Foundation(?:,|$)') { continue }
        try {
            $candidate = Get-TabletPython $program -VerifyLibraries
        } catch {
            continue
        }
        if ($candidate.launch -ieq $program -and $candidate.process -ieq $program) {
            return @{ runtime = $candidate; context = $context; firewall = $candidateFirewall }
        }
    }
    if ($Resume) {
        throw 'Camp Atlas could not verify the previously approved Windows network and firewall rule. Use Screens to start sharing again.'
    }
    @{ runtime = $runtime; context = $primary; firewall = $firewall }
}

function Confirm-Scope($context) {
    if (!$ExpectedScope -or $context.scope -cne $ExpectedScope) {
        throw 'The selected network, adapter, address, subnet, peer, ports, or Python executable changed. Run Preflight again.'
    }
}

function Confirm-TabletPortFree($context) {
    try {
        $listeners = @(Get-NetTCPConnection -State Listen -LocalPort @(Get-TabletPorts $context))
    } catch {
        if ($_.CategoryInfo.Category -eq 'ObjectNotFound' -and $_.FullyQualifiedErrorId -like 'CmdletizationQuery_NotFound*') { return }
        throw
    }
    $tabletAddresses = @('0.0.0.0', '::', '127.0.0.1', $context.bind, "::ffff:$($context.bind)")
    if ($listeners | Where-Object { $_.LocalAddress -in $tabletAddresses }) {
        throw "A TCP port Camp Atlas needs ($((Get-TabletPorts $context) -join ', ')) is already listening. Windows firewall access was not changed."
    }
}

function Enable-TabletRule($context) {
    if (!(Test-FirewallReady $context)) { throw 'This Windows firewall profile is disabled or blocks local rules.' }
    $status = Get-RuleStatus $context
    if ($status -eq 'ready') { return }
    if ($status -eq 'inactive') { throw 'Windows did not activate the existing scoped rule. Check Windows Firewall policy.' }
    Confirm-TabletPortFree $context
    if ($status -eq 'disabled') {
        Enable-NetFirewallRule -PolicyStore PersistentStore -Name $context.ruleName
    } else {
        $rule = @{
            PolicyStore = 'PersistentStore'; Name = $context.ruleName; DisplayName = 'Camp Atlas Second Screen'
            Description = Get-RuleDescription $context; Enabled = 'True'; Direction = 'Inbound'; Action = 'Allow'
            Profile = $context.profile; Protocol = 'TCP'; LocalPort = @(Get-TabletPorts $context); LocalAddress = $context.bind
            RemoteAddress = if ($context.peer) { $context.peer } else { $context.network }
            InterfaceAlias = $context.adapter; Program = $context.python
            EdgeTraversalPolicy = 'Block'
        }
        New-NetFirewallRule @rule | Out-Null
    }
    try {
        if (!(Test-FirewallReady $context) -or (Get-RuleStatus $context) -ne 'ready') {
            throw 'The new rule is missing from the active Windows firewall policy.'
        }
        Confirm-Scope (Get-TabletContext)
    } catch {
        $failure = $_
        $owned = Get-NetFirewallRule -PolicyStore PersistentStore -Name $context.ruleName
        if ($owned.Description -ceq (Get-RuleDescription $context)) {
            Disable-NetFirewallRule -InputObject $owned
        }
        throw $failure
    }
}

function Disable-TabletRule($context) {
    $status = Get-RuleStatus $context
    if ($status -in 'disabled', 'missing') { return $status }
    $rule = Get-ScopedRule $context 'PersistentStore'
    Disable-NetFirewallRule -InputObject $rule
    $status = Get-RuleStatus $context
    if ($status -notin 'disabled', 'missing') { throw 'Windows still reports this tablet rule as active.' }
    $status
}

function Confirm-TabletNetworkSharing($context) {
    Add-Type -AssemblyName System.Windows.Forms
    Add-Type -AssemblyName System.Drawing
    $dialog = [Windows.Forms.Form]::new()
    $timer = [Windows.Forms.Timer]::new()
    try {
        $dialog.Text = 'Camp Atlas'
        $dialog.StartPosition = 'CenterScreen'
        $dialog.FormBorderStyle = 'FixedDialog'
        $dialog.MaximizeBox = $false
        $dialog.MinimizeBox = $false
        $dialog.TopMost = $true
        $dialog.AutoScaleMode = 'Dpi'
        $dialog.AutoSize = $true
        $dialog.AutoSizeMode = 'GrowAndShrink'

        $layout = [Windows.Forms.FlowLayoutPanel]::new()
        $layout.AutoSize = $true
        $layout.FlowDirection = 'TopDown'
        $layout.WrapContents = $false
        $layout.Padding = [Windows.Forms.Padding]::new(14)
        $dialog.Controls.Add($layout)
        $message = [Windows.Forms.Label]::new()
        $message.AutoSize = $true
        $message.MaximumSize = [Drawing.Size]::new(380, 0)
        $networkLabel = $context.networkName -replace '\p{C}', ''
        $adapterLabel = $context.adapter -replace '\p{C}', ''
        $message.Text = "Allow Camp Atlas to share your game on $networkLabel?`r`n`r`n" +
            "By default, anyone on $($context.network) can choose Connect to view the shared campaign. " +
            "This allows access to $($context.bind):$($context.port) on $adapterLabel ($($context.profile)). " +
            "Share only on a network you trust."
        $layout.Controls.Add($message)

        $buttons = [Windows.Forms.FlowLayoutPanel]::new()
        $buttons.AutoSize = $true
        $allow = [Windows.Forms.Button]::new()
        $allow.Text = 'Allow'
        $allow.DialogResult = 'Yes'
        $decline = [Windows.Forms.Button]::new()
        $decline.Text = 'Decline'
        $decline.DialogResult = 'Cancel'
        $buttons.Controls.AddRange(@($allow, $decline))
        $layout.Controls.Add($buttons)
        $dialog.AcceptButton = $decline
        $dialog.CancelButton = $decline
        $dialog.Add_Shown({ $decline.Focus() | Out-Null })
        $timer.Interval = 90000
        $timer.Add_Tick({ $dialog.DialogResult = 'Cancel' })
        $timer.Start()
        $dialog.ShowDialog() -eq [Windows.Forms.DialogResult]::Yes
    } finally {
        $timer.Dispose()
        $dialog.Dispose()
    }
}

function Invoke-RuleSetup($context, [string]$action) {
    $powershell = Join-Path ([Environment]::SystemDirectory) 'WindowsPowerShell\v1.0\powershell.exe'
    $arguments = @('-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'RemoteSigned', '-File', ('"{0}"' -f $PSCommandPath),
        '-Mode', $action, '-ExpectedScope', $context.scope, '-Bind', $context.bind, '-Network', $context.network,
        '-PythonPath', ('"{0}"' -f $context.python))
    if ($context.peer) { $arguments += @('-Peer', $context.peer) }
    if ($action -eq 'Install') {
        $arguments += if ($context.peer) { '-AllowPeer' } else { '-TrustNetwork' }
    }
    $start = @{FilePath = $powershell; ArgumentList = $arguments; WindowStyle = 'Hidden'; Wait = $true; PassThru = $true}
    if (!(Test-Administrator)) { $start['Verb'] = 'RunAs' }
    $worker = Start-Process @start
    if ($worker.ExitCode -ne 0) { throw "Windows could not $($action.ToLowerInvariant()) the Camp Atlas firewall rule for this network. Check Windows Firewall and try again." }
}

$previousEncoding = [Console]::OutputEncoding
$configuredEnvironment = @()
try {
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    if (($Background -and $Mode -ne 'Launch') -or ($OpenAdmin -and !$Background) -or
        ($Resume -and (!$Background -or !$ExpectedScope -or $OpenAdmin))) {
        throw 'Background sharing requires Launch mode. Resume also requires a previously verified Windows network scope.'
    }
    if ($Background -and $Peer) { throw 'Phone-only HTTPS is supported by the interactive Windows launcher.' }
    if ($AllowPeer -and (!$Peer -or $Mode -ne 'Install')) { throw 'Use -AllowPeer with -Peer and -Mode Install.' }
    if ($Peer -and $TrustNetwork) { throw 'Use -AllowPeer for a single iPhone or -TrustNetwork for the trusted network mode.' }
    if ($Mode -eq 'Install' -and $Peer -and !$AllowPeer) { throw 'Scoped Install requires -AllowPeer and the current -ExpectedScope.' }
    if ($Mode -eq 'Install' -and !$Peer -and !$TrustNetwork) {
        throw 'Install requires -TrustNetwork after confirming that this is the trusted home network.'
    }
    if ($Mode -eq 'PrepareCertificate') {
        Get-TabletCertificate $Bind ([bool]$RenewCertificate) | ConvertTo-Json -Compress
        exit 0
    }
    if ([bool]$Bind -ne [bool]$Network) { throw 'Use -Bind and -Network together.' }
    if ($Mode -eq 'VerifyScope') {
        if (!$Bind -or !$Network -or !$ExpectedScope -or !$PythonPath -or $Peer) {
            throw 'The approved IPv4 address, subnet, scope, and Python process are required.'
        }
        $prefix = [int]($Network.Split('/')[-1])
        $assigned = @(Get-NetIPAddress -AddressFamily IPv4 -IPAddress $Bind |
            Where-Object { $_.AddressState -eq 'Preferred' -and !$_.SkipAsSource -and $_.PrefixLength -eq $prefix })
        if ($assigned.Count -ne 1) { throw 'The approved IPv4 address and subnet are no longer available.' }
        $selection = @{ bind = $Bind; network = $Network; index = $assigned[0].InterfaceIndex; adapter = $assigned[0].InterfaceAlias }
        $verified = Get-TabletNetwork $selection
        if (!$verified) { throw 'The approved Windows network is no longer available.' }
        $context = Get-TabletContext @{ process = (Resolve-Path -LiteralPath $PythonPath).ProviderPath } $verified
        Confirm-Scope $context
        Write-Output $context.scope
        exit 0
    }
    if ($RenewCertificate) { throw 'Use -RenewCertificate only with -Mode PrepareCertificate.' }
    $useBetaCampaign = $Mode -in 'Launch', 'ListCampaigns' -and
        !$env:CAMP_ATLAS_DATA_DIR -and !$env:CAMP_ATLAS_PROFILES -and !$env:CAMP_ATLAS_SNAPSHOT
    if (!$PythonPath -or $useBetaCampaign) {
        $configDir = if ($env:CAMP_ATLAS_CONFIG_DIR) { [IO.Path]::GetFullPath($env:CAMP_ATLAS_CONFIG_DIR) } else {
            Join-Path $env:LOCALAPPDATA 'CampAtlas'
        }
        $settingsFile = Join-Path $configDir 'beta-settings.json'
        if (Test-Path -LiteralPath $settingsFile -PathType Leaf) {
            $settings = Get-Content -LiteralPath $settingsFile -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($settings.version -ne 1) { throw 'Unknown local settings version. Run Setup Camp Atlas.cmd again.' }
            if (!$PythonPath -and $settings.python) { $PythonPath = $settings.python }
            if ($useBetaCampaign -and $settings.dataDir) {
                $defaults = @{
                    CAMP_ATLAS_DATA_DIR = $settings.dataDir
                    CAMP_ATLAS_ASSETS = $settings.assetDir
                    CAMP_ATLAS_ATLAS = Join-Path $settings.dataDir 'atlas'
                    CAMP_ATLAS_GAME_DATA = $settings.gameData
                    CAMP_ATLAS_LSLIB = $settings.lslib
                    CAMP_ATLAS_SNAPSHOT = Join-Path $settings.dataDir 'current-game\snapshot.json'
                    DOTNET_ROLL_FORWARD = $settings.rollForward
                }
                if (!$env:DOTNET_ROOT_X64 -and !$env:DOTNET_ROOT) {
                    $defaults.DOTNET_ROOT_X64 = $settings.dotnetRoot
                    $defaults.DOTNET_ROOT = $settings.dotnetRoot
                }
                if ($settings.campaign -and (!$settings.currentGameFirst -or $Campaign)) {
                    $defaults.CAMP_ATLAS_PROFILES = $settings.profiles
                    $defaults.CAMP_ATLAS_SNAPSHOT = $settings.snapshot
                    $defaults.CAMP_ATLAS_ACTIVE_CAMPAIGN = $settings.campaign
                }
                foreach ($entry in $defaults.GetEnumerator()) {
                    if ($entry.Value -and ![Environment]::GetEnvironmentVariable($entry.Key)) {
                        [Environment]::SetEnvironmentVariable($entry.Key, [string]$entry.Value)
                        $configuredEnvironment += $entry.Key
                    }
                }
            }
        }
    }
    $runtime = Get-TabletPython
    if ($Mode -in 'Launch', 'ListCampaigns') {
        $options = Get-TabletCampaigns $runtime
        if ($Mode -eq 'ListCampaigns') {
            $options | ConvertTo-Json -Depth 3 -Compress
            exit 0
        }
        $sharedCampaign = Select-TabletCampaign $options
        if (!$sharedCampaign) { exit 0 }
    }
    if ($Background) {
        if ($Bind) {
            $validatedNetwork = Get-ExplicitTabletNetwork $runtime $Bind $Network
        } else {
            $networks = @(Get-BackgroundNetworks $runtime)
            $withGateway = @($networks | Where-Object hasGateway)
            if (!$networks.Count) { throw 'Connect this PC to a trusted Wi-Fi or Ethernet network with a private IPv4 address and try sharing again.' }
            if ($withGateway.Count -ne 1) {
                if ($Resume) { throw 'Camp Atlas could not identify the previously approved Windows network. Use Screens to choose a network.' }
                @{
                    status = 'choose-network'
                    networks = @($networks | Select-Object bind, network, networkName, adapter, profile)
                } | ConvertTo-Json -Depth 4 -Compress
                exit 2
            }
            $validatedNetwork = $withGateway[0]
        }
        $launch = Select-BackgroundRuntime $runtime $validatedNetwork
        $runtime = $launch.runtime
        $context = $launch.context
        $firewall = $launch.firewall
    } else {
        $context = Get-TabletContext $runtime
    }
    if ($Mode -eq 'Preflight') {
        $firewall = Get-LaunchFirewall $context
        $context | Add-Member -NotePropertyName firewallReady -NotePropertyValue $firewall.firewallReady
        $context | Add-Member -NotePropertyName ruleStatus -NotePropertyValue $firewall.ruleStatus
        $context | ConvertTo-Json -Depth 3 -Compress
        exit 0
    }
    if ($Mode -in 'Install', 'Disable') {
        Confirm-Scope $context
        if (!(Test-Administrator)) {
            if ($Mode -eq 'Install') { throw 'Run the explicitly authorized install through an administrator shell.' }
            Invoke-RuleSetup $context 'Disable'
            $status = (Get-LaunchFirewall $context).ruleStatus
            if ($status -eq 'administrator-read-required') { $status = 'disabled-or-missing' }
        } elseif ($Mode -eq 'Install') {
            Enable-TabletRule $context
            $status = Get-RuleStatus $context
        } else {
            $status = Disable-TabletRule $context
        }
        $context | Add-Member -NotePropertyName ruleStatus -NotePropertyValue $status
        $context | ConvertTo-Json -Depth 3 -Compress
        exit 0
    }

    if (!$Background) { $firewall = Get-LaunchFirewall $context }
    if ($firewall.firewallReady -eq $false) { throw 'This Windows firewall profile is disabled or blocks local rules.' }
    if ($firewall.ruleStatus -eq 'inactive') { throw 'Windows did not activate the existing scoped rule. Check Windows Firewall policy.' }
    if ($context.peer) {
        if ($firewall.ruleStatus -ne 'ready') {
            throw 'The verified iPhone firewall rule is required. Run Preflight and the exact peer Install, then launch with -Peer.'
        }
        $certificate = Get-TabletCertificate $context.bind $false
        if ((Get-TabletContext).scope -cne $context.scope -or (Get-LaunchFirewall $context).ruleStatus -ne 'ready') {
            throw 'The selected network or firewall scope changed during certificate preparation.'
        }
        Write-Host "PC CA SHA-256: $($certificate.caSha256)"
        Write-Host "Public certificate for $($context.peer): http://$($context.bind):$($context.bootstrapPort)/camp-atlas.cer"
        Write-Host "Viewer: $($certificate.serverAddress)"
        & $runtime.launch -Xutf8 -B $TabletScript --open --campaign $sharedCampaign --bind $context.bind --network $context.network --peer $context.peer --tls-dir $certificate.tlsDir
        exit $LASTEXITCODE
    }
    if ($firewall.ruleStatus -ne 'ready') {
        if (!(Confirm-TabletNetworkSharing $context)) {
            @{ status = 'declined' } | ConvertTo-Json -Compress
            exit 3
        }
        Invoke-RuleSetup $context 'Install'
        $verifiedNetwork = Get-ExplicitTabletNetwork $runtime $context.bind $context.network
        $verified = Get-TabletContext $runtime $verifiedNetwork
        $firewall = Get-LaunchFirewall $verified
        if ($verified.scope -cne $context.scope -or $firewall.firewallReady -eq $false -or
            $firewall.ruleStatus -notin 'ready', 'administrator-read-required') {
            throw 'The network or firewall policy changed during setup. Start again on the trusted network.'
        }
    }
    if ($Background) {
        $arguments = @('-Xutf8', '-B', '-I', ('"{0}"' -f $TabletScript), '--campaign', $sharedCampaign,
            '--bind', $context.bind, '--network', $context.network, '--network-scope', $context.scope)
        if ($OpenAdmin) { $arguments += '--open' }
        $listener = Start-Process -FilePath $runtime.launch -ArgumentList $arguments -WindowStyle Hidden -PassThru
        if ($listener.HasExited -and $listener.ExitCode -ne 0) { throw 'Camp Atlas could not start the shared screen listener. Reopen Camp Atlas and try sharing again.' }
        @{
            status = 'started'; scope = $context.scope; bind = $context.bind; network = $context.network
            networkName = $context.networkName; adapter = $context.adapter; port = $context.port; pid = $listener.Id
        } | ConvertTo-Json -Compress
        exit 0
    }
    & $runtime.launch -Xutf8 -B $TabletScript --open --campaign $sharedCampaign --bind $context.bind --network $context.network
    exit $LASTEXITCODE
} catch {
    $cause = $_.Exception.GetBaseException()
    if ($cause -is [ComponentModel.Win32Exception] -and $cause.NativeErrorCode -eq 1223) {
        @{ status = 'declined' } | ConvertTo-Json -Compress
        exit 3
    }
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
} finally {
    foreach ($key in $configuredEnvironment) { [Environment]::SetEnvironmentVariable($key, $null) }
    [Console]::OutputEncoding = $previousEncoding
}
