# iPhone notifications on a Windows PC, via the BirdThing ANCS gateway.
# Notifications need no Bluetooth on the PC: the gateway (see ../ancs) holds the
# link to the phone and this tray app reads its LAN feed. Replying to iMessage/SMS
# does need the PC paired with the iPhone (used only while sending).
# Needs only what ships with Windows 10/11 (Windows PowerShell 5.1).
#
#   -Install     start at logon (Startup shortcut) and launch now
#   -Uninstall   remove the shortcut
param(
  [string]$Gateway = 'http://192.168.1.250:8099',
  [switch]$Install,
  [switch]$Uninstall,
  [string]$Activate
)

# a click on a notification lands here (birdnotify: protocol): just hand the id
# to the running tray app and leave. Nothing else from the URL is used.
if ($Activate) {
  if ($Activate -match 'uid=(\d{1,19})') {
    $dir = Join-Path $env:LOCALAPPDATA 'BirdThingNotify\open'
    New-Item -ItemType Directory -Force $dir | Out-Null
    New-Item -ItemType File -Force (Join-Path $dir $Matches[1]) | Out-Null
  }
  return
}

$AppId    = 'BirdThing.PhoneNotify'
$Link     = Join-Path ([Environment]::GetFolderPath('Startup')) 'iPhone Notifications.lnk'
$DataDir  = Join-Path $env:LOCALAPPDATA 'BirdThingNotify'
$SeenFile = Join-Path $DataDir 'seen.json'
$SetFile  = Join-Path $DataDir 'settings.json'
$LogFile  = Join-Path $DataDir 'app.log'
$RunArgs  = "--headless powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Gateway $Gateway"

if ($Uninstall) { Remove-Item $Link -ErrorAction SilentlyContinue; 'Removed from startup.'; return }
if ($Install) {
  $s = (New-Object -ComObject WScript.Shell).CreateShortcut($Link)
  $s.TargetPath = "$env:SystemRoot\System32\conhost.exe"
  $s.Arguments = $RunArgs
  $s.Save()
  Start-Process "$env:SystemRoot\System32\conhost.exe" -ArgumentList $RunArgs
  "Installed: $Link"
  return
}

$created = $false
$mutex = New-Object System.Threading.Mutex($true, 'Local\BirdThingPhoneNotify', [ref]$created)
if (-not $created) { return }

Add-Type -AssemblyName System.Windows.Forms, System.Drawing
$null = [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
$null = [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime]

New-Item -ItemType Directory -Force $DataDir | Out-Null
function Write-Log($msg) {
  if ((Test-Path $LogFile) -and (Get-Item $LogFile).Length -gt 200kb) { Remove-Item $LogFile }
  Add-Content $LogFile "$(Get-Date -Format s) $msg" -Encoding UTF8
}

. (Join-Path $PSScriptRoot 'PhoneExtras.ps1')

# clicking a notification runs this script again with -Activate
$proto = 'HKCU:\Software\Classes\birdnotify'
New-Item "$proto\shell\open\command" -Force | Out-Null
Set-ItemProperty $proto -Name '(default)' -Value 'URL:iPhone notification'
Set-ItemProperty $proto -Name 'URL Protocol' -Value ''
Set-ItemProperty "$proto\shell\open\command" -Name '(default)' -Value "`"$env:SystemRoot\System32\conhost.exe`" --headless powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Activate `"%1`""

# the name and icon Windows shows on the notifications
$reg = "HKCU:\Software\Classes\AppUserModelId\$AppId"
if (-not (Test-Path $reg)) { New-Item $reg -Force | Out-Null }
Set-ItemProperty $reg -Name DisplayName -Value 'iPhone'
Set-ItemProperty $reg -Name IconUri -Value $PhoneIcon
$Notifier = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($AppId)

# --- settings and the already-shown list -----------------------------------
$Set = @{ popups = $true; text = $true }
if (Test-Path $SetFile) {
  $j = Get-Content $SetFile -Raw | ConvertFrom-Json
  foreach ($k in @($Set.Keys)) { if ($null -ne $j.$k) { $Set[$k] = [bool]$j.$k } }
}
function Save-Settings { $Set | ConvertTo-Json | Set-Content $SetFile -Encoding UTF8 }

$Seen = @{}
if (Test-Path $SeenFile) {
  $j = Get-Content $SeenFile -Raw | ConvertFrom-Json
  if ($j) { foreach ($p in $j.PSObject.Properties) { $Seen[$p.Name] = [long]$p.Value } }
}
$script:ColdStart = ($Seen.Count -eq 0)
function Save-Seen {
  $cut = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds() - 86400
  foreach ($k in @($Seen.Keys)) { if ($Seen[$k] -lt $cut) { $Seen.Remove($k) } }
  $Seen | ConvertTo-Json -Compress | Set-Content $SeenFile -Encoding UTF8
}

# --- gateway ----------------------------------------------------------------
# read as UTF-8 by hand: Invoke-RestMethod in 5.1 mangles emoji and apostrophes
function Get-Json($path) {
  $req = [Net.WebRequest]::Create("$Gateway$path")
  $req.Timeout = 3000
  $req.Proxy = $null
  $res = $req.GetResponse()
  try { (New-Object IO.StreamReader($res.GetResponseStream(), [Text.Encoding]::UTF8)).ReadToEnd() | ConvertFrom-Json }
  finally { $res.Close() }
}

# --- notifications ----------------------------------------------------------
function ConvertTo-XmlText($s) {
  $clean = [regex]::Replace([string]$s, '[^\x09\x0A\x0D\x20-\uD7FF\uD800-\uDFFF\uE000-\uFFFD]', '')
  [Security.SecurityElement]::Escape($clean)
}

function Show-Toast($n, [bool]$quiet) {
  $who = if ($n.title) { $n.title } elseif ($n.app) { $n.app } else { 'Notification' }
  $body = if ($Set.text) { if ($n.message) { $n.message } else { $n.subtitle } } else { '' }
  $from = if ($n.call) { 'Incoming call' } else { $n.app }
  $open = "birdnotify:open?uid=$($n.uid)"
  $attr = " activationType=`"protocol`" launch=`"$open`""; $extra = ''
  $icon = ([Uri](Get-AppIcon $n)).AbsoluteUri
  if (-not $n.call -and (Get-AppId $n) -match $(if ($script:CanSms) { '^(com\.apple\.MobileSMS|net\.whatsapp\.)' } else { '^net\.whatsapp\.' })) {
    $extra = "<actions><action content=`"Reply`" activationType=`"protocol`" arguments=`"$open`"/></actions>"
  }
  if ($n.call) {
    # stays on screen and rings until the call ends or it is dismissed
    $attr += ' scenario="incomingCall"'
    $extra = '<audio src="ms-winsoundevent:Notification.Looping.Call" loop="true"/>' +
             '<actions><action activationType="system" arguments="dismiss" content="Dismiss"/></actions>'
    if (-not $body) { $body = 'Answer on your iPhone' }
  }
  $xml = New-Object Windows.Data.Xml.Dom.XmlDocument
  $xml.LoadXml("<toast$attr><visual><binding template=`"ToastGeneric`">" +
    "<image placement=`"appLogoOverride`" src=`"$(ConvertTo-XmlText $icon)`"/>" +
    "<text>$(ConvertTo-XmlText $who)</text><text>$(ConvertTo-XmlText $body)</text>" +
    "<text placement=`"attribution`">$(ConvertTo-XmlText $from)</text>" +
    "</binding></visual>$extra</toast>")
  $t = New-Object Windows.UI.Notifications.ToastNotification $xml
  $t.Tag = [string]$n.uid
  $t.Group = 'ancs'
  $t.SuppressPopup = $quiet
  $Notifier.Show($t)
  Write-Log "toast uid=$($n.uid) app=$($n.app) call=$($n.call) quiet=$quiet windows=$($Notifier.Setting)"
}

function Remove-Toast($uid) {
  [Windows.UI.Notifications.ToastNotificationManager]::History.Remove([string]$uid, 'ancs', $AppId)
}

# --- tray -------------------------------------------------------------------
function New-TrayIcon([bool]$on) {
  $bmp = New-Object Drawing.Bitmap 32, 32
  $g = [Drawing.Graphics]::FromImage($bmp)
  $g.SmoothingMode = 'AntiAlias'
  $fill = if ($on) { [Drawing.Color]::FromArgb(48, 209, 88) } else { [Drawing.Color]::Gray }
  $g.FillRectangle((New-Object Drawing.SolidBrush $fill), 7, 1, 18, 30)
  $g.FillRectangle([Drawing.Brushes]::Black, 10, 5, 12, 20)
  if (-not $on) { $g.DrawLine((New-Object Drawing.Pen ([Drawing.Color]::Red), 4), 3, 29, 29, 3) }
  $g.Dispose()
  [Drawing.Icon]::FromHandle($bmp.GetHicon())
}
$IconOn = New-TrayIcon $true
$IconOff = New-TrayIcon $false

$Tray = New-Object Windows.Forms.NotifyIcon
$Tray.Icon = $IconOff
$Tray.Text = 'iPhone notifications: starting'
$Menu = New-Object Windows.Forms.ContextMenuStrip
$miStatus = $Menu.Items.Add('Starting...'); $miStatus.Enabled = $false
$miRecent = $Menu.Items.Add('Recent')
[void]$Menu.Items.Add('-')
$miPop = $Menu.Items.Add('Show pop-ups'); $miPop.Checked = $Set.popups
$miText = $Menu.Items.Add('Show message text'); $miText.Checked = $Set.text
$miClear = $Menu.Items.Add('Clear on all screens')
$miSync = $Menu.Items.Add('Refresh contacts')
$miTest = $Menu.Items.Add('Send test notification')
$miBoot = $Menu.Items.Add('Start with Windows'); $miBoot.Checked = Test-Path $Link
[void]$Menu.Items.Add('-')
$miExit = $Menu.Items.Add('Exit')
$Tray.ContextMenuStrip = $Menu
$Tray.Visible = $true

$miPop.add_Click({ $Set.popups = -not $Set.popups; $miPop.Checked = $Set.popups; Save-Settings })
$miText.add_Click({ $Set.text = -not $Set.text; $miText.Checked = $Set.text; Save-Settings })
$miClear.add_Click({
  try { $null = Get-Json '/api/dismiss' } catch { Write-Log "clear failed: $_" }
  [Windows.UI.Notifications.ToastNotificationManager]::History.Clear($AppId)
})
$miTest.add_Click({ try { $null = Get-Json '/api/test?app=Test&title=Windows+PC&message=Hello+from+the+tray' } catch { Write-Log "test failed: $_" } })
$miBoot.add_Click({
  if ($miBoot.Checked) { Remove-Item $Link -ErrorAction SilentlyContinue }
  else {
    $s = (New-Object -ComObject WScript.Shell).CreateShortcut($Link)
    $s.TargetPath = "$env:SystemRoot\System32\conhost.exe"; $s.Arguments = $RunArgs; $s.Save()
  }
  $miBoot.Checked = Test-Path $Link
})
$miSync.add_Click({ Start-ContactSync })
$miExit.add_Click({ $Tray.Visible = $false; [Windows.Forms.Application]::Exit() })

# --- poll loop --------------------------------------------------------------
$script:Fails = 0
$script:Skip = 0
$script:Calls = @{}
$script:Items = @{}
$script:RecentKey = ''
$script:State = ''

function Set-State([bool]$on, [string]$text) {
  if ($script:State -eq $text) { return }
  $script:State = $text
  $Tray.Icon = if ($on) { $IconOn } else { $IconOff }
  $Tray.Text = "iPhone notifications: $text"
  $miStatus.Text = $text
  Write-Log "state: $text"
}

function Update-Feed {
  # when the gateway is unreachable (PC away from home) ask only every ~15 s
  if ($script:Skip -gt 0) { $script:Skip--; return }
  try { $d = Get-Json '/api/notifications' }
  catch {
    $script:Fails++
    if ($script:Fails -ge 3) { Set-State $false 'Bird Pi not reachable'; $script:Skip = 5 }
    return
  }
  $script:Fails = 0
  if (-not $d.ok) { return }
  if ($d.linked) { Set-State $true 'Phone connected' } else { Set-State $false 'Phone not connected' }

  $now = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
  $items = @($d.items)
  [array]::Reverse($items)   # oldest first, so the newest ends up on top
  $changed = $false
  foreach ($n in $items) {
    if ($null -eq $n) { continue }
    $id = [string]$n.uid
    $script:Items[$id] = $n
    $gone = ($n.active -eq $false) -or $n.dismissed_ts
    if (-not $Seen.ContainsKey($id)) {
      # attributes (sender, text) arrive a moment after the event itself
      if (($n.complete -eq $false) -and ($n.age -lt 6)) { continue }
      $Seen[$id] = $now; $changed = $true
      if ($gone) { continue }
      try {
        if ($n.fresh -and ((-not $script:ColdStart) -or $n.age -lt 30)) {
          Show-Toast $n (-not $Set.popups)
          if ($n.call) { $script:Calls[$id] = $true }
        } elseif ((-not $script:ColdStart) -and (-not $n.removed_ts)) {
          Show-Toast $n $true   # missed while asleep/off: list it, no pop-up
        }
      } catch { Write-Log "toast failed: $_" }
    } elseif ($gone) {
      Remove-Toast $id
      $script:Calls.Remove($id)
    }
  }
  # a call that vanished from the feed must not keep ringing
  $live = @($items | ForEach-Object { [string]$_.uid })
  foreach ($id in @($script:Calls.Keys)) {
    if ($live -notcontains $id) { Remove-Toast $id; $script:Calls.Remove($id) }
  }
  $script:ColdStart = $false
  if ($changed) { Save-Seen }

  $recent = @($items | Where-Object { $_ -and -not $_.dismissed_ts })
  [array]::Reverse($recent)
  $recent = @($recent | Select-Object -First 10)
  $key = "$($Set.text):" + (($recent | ForEach-Object { "$($_.uid)$($_.title)" }) -join ',')
  if ($key -ne $script:RecentKey) {
    $script:RecentKey = $key
    $miRecent.DropDownItems.Clear()
    foreach ($n in $recent) {
      $line = "$($n.app): $($n.title)"
      if ($Set.text -and $n.message) { $line += " - $($n.message)" }
      $line = $line -replace '\s+', ' ' -replace '&', '&&'
      if ($line.Length -gt 90) { $line = $line.Substring(0, 87) + '...' }
      $mi = $miRecent.DropDownItems.Add($line)
      $mi.Tag = $n
      $mi.add_Click({ param($src) Show-ReplyWindow $src.Tag })
    }
    if (-not $recent.Count) { $miRecent.DropDownItems.Add('Nothing yet').Enabled = $false }
  }
}

$timer = New-Object Windows.Forms.Timer
$timer.Interval = 2500
$timer.add_Tick({ try { Update-Feed } catch { Write-Log "poll error: $_" } })
$timer.Start()
Import-ContactCache
$OpenDir = Join-Path $DataDir 'open'
New-Item -ItemType Directory -Force $OpenDir | Out-Null
$script:NextSync = Get-Date
$quick = New-Object Windows.Forms.Timer
$quick.Interval = 300
$quick.add_Tick({
  try {
    foreach ($file in @(Get-ChildItem $OpenDir -File)) {
      $id = $file.Name
      Remove-Item $file.FullName
      if ($script:Items.ContainsKey($id)) { Show-ReplyWindow $script:Items[$id] }
    }
    Complete-Sends
    Complete-ContactSync
    if ((Get-Date) -ge $script:NextSync) { $script:NextSync = (Get-Date).AddHours(6); Start-ContactSync }
  } catch { Write-Log "ui error: $_" }
})
$quick.Start()
Write-Log "started, gateway $Gateway"
# SMS replies exist only if this PC happens to be paired with the iPhone
$script:CanSms = [bool](Get-PhoneAddress)
try { Update-Feed } catch { Write-Log "poll error: $_" }
[Windows.Forms.Application]::Run()
$mutex.ReleaseMutex()
