# Icons, contacts and replies for PhoneNotify.ps1 (dot-sourced by it).
Add-Type -Path (Join-Path $PSScriptRoot 'PhoneMap.cs')
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

$IconDir = Join-Path $DataDir 'icons'
New-Item -ItemType Directory -Force $IconDir | Out-Null

# --- icons -------------------------------------------------------------------
# a white Fluent glyph (ships with Windows) on a rounded gradient tile
function New-TileIcon($name, [int]$glyph, $top, $bottom) {
  $path = Join-Path $IconDir "$name.png"
  if (Test-Path $path) { return $path }
  $bmp = New-Object Drawing.Bitmap 128, 128
  $g = [Drawing.Graphics]::FromImage($bmp)
  $g.SmoothingMode = 'AntiAlias'; $g.TextRenderingHint = 'AntiAliasGridFit'
  $r = New-Object Drawing.Drawing2D.GraphicsPath
  $r.AddArc(4, 4, 56, 56, 180, 90); $r.AddArc(68, 4, 56, 56, 270, 90)
  $r.AddArc(68, 68, 56, 56, 0, 90); $r.AddArc(4, 68, 56, 56, 90, 90); $r.CloseFigure()
  $brush = New-Object Drawing.Drawing2D.LinearGradientBrush(
    (New-Object Drawing.Point 0, 0), (New-Object Drawing.Point 0, 128),
    [Drawing.ColorTranslator]::FromHtml($top), [Drawing.ColorTranslator]::FromHtml($bottom))
  $g.FillPath($brush, $r)
  $font = New-Object Drawing.Font('Segoe MDL2 Assets', 66, [Drawing.GraphicsUnit]::Pixel)
  $fmt = New-Object Drawing.StringFormat
  $fmt.Alignment = 'Center'; $fmt.LineAlignment = 'Center'
  $g.DrawString([string][char]$glyph, $font, [Drawing.Brushes]::White, (New-Object Drawing.RectangleF 0, 4, 128, 128), $fmt)
  $g.Dispose(); $bmp.Save($path, [Drawing.Imaging.ImageFormat]::Png); $bmp.Dispose()
  $path
}
$PhoneIcon = New-TileIcon 'phone-app' 0xE8EA '#3AA0F3' '#0F5FC4'

# /api/test items carry no real bundle id, so map by name too
$NameToApp = @{ 'WhatsApp' = 'net.whatsapp.WhatsApp'; 'Gmail' = 'com.google.Gmail'; 'Messages' = 'com.apple.MobileSMS' }
function Get-AppId($n) {
  if ($n.appid -and $n.appid -ne 'test') { return [string]$n.appid }
  if ($NameToApp.ContainsKey([string]$n.app)) { return $NameToApp[[string]$n.app] }
  [string]$n.appid
}

# Apple's own apps are not in the store lookup, so they get drawn tiles; every
# other app gets its real artwork from Apple's public lookup, cached on disk.
function Get-AppIcon($n) {
  $id = Get-AppId $n
  if ($n.call -or $id -eq 'com.apple.mobilephone') { return New-TileIcon 'call' 0xE717 '#5BE06A' '#1DA836' }
  switch ($id) {
    'com.apple.MobileSMS'  { return New-TileIcon 'messages' 0xE8BD '#63E26E' '#14B52F' }
    'com.apple.mobilemail' { return New-TileIcon 'mail' 0xE715 '#3DB8FF' '#1668E3' }
    'com.apple.facetime'   { return New-TileIcon 'facetime' 0xE714 '#5BE06A' '#1DA836' }
    'com.apple.mobilecal'  { return New-TileIcon 'calendar' 0xE787 '#FF6B61' '#D8342A' }
  }
  $safe = $id -replace '[^A-Za-z0-9._-]', ''
  if ($safe -and $safe -notlike 'com.apple.*' -and $safe -ne 'test') {
    $path = Join-Path $IconDir "$safe.jpg"
    $miss = Join-Path $IconDir "$safe.none"
    if (Test-Path $path) { return $path }
    if (-not (Test-Path $miss)) {
      try {
        $wc = New-Object Net.WebClient
        $info = $wc.DownloadString("https://itunes.apple.com/lookup?bundleId=$safe") | ConvertFrom-Json
        if ($info.resultCount -gt 0) { $wc.DownloadFile($info.results[0].artworkUrl100, $path); return $path }
        Set-Content $miss ''
      } catch { Write-Log "icon $safe failed: $_" }
    }
  }
  New-TileIcon 'other' 0xEA8F '#8E8E93' '#636366'
}

# --- the paired iPhone and its contacts --------------------------------------
$ContactFile = Join-Path $DataDir 'contacts.json'
$script:Contacts = @{}
function Import-ContactCache {
  if (Test-Path $ContactFile) {
    $j = Get-Content $ContactFile -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($j) { foreach ($p in $j.PSObject.Properties) { $script:Contacts[$p.Name] = @($p.Value) } }
  }
}

# the Bird Pi knows the phone's address; Windows must be paired with it too
function Get-PhoneAddress {
  try { $path = @((Get-Json '/api/status').bonded)[0].path } catch { return $null }
  if ($path -notmatch 'dev_((?:[0-9A-F]{2}_){5}[0-9A-F]{2})$') { return $null }
  $hex = $Matches[1] -replace '_', ''
  $paired = Get-PnpDevice -Class Bluetooth -ErrorAction SilentlyContinue | Where-Object InstanceId -like "*$hex*"
  if ($paired) { [Convert]::ToUInt64($hex, 16) } else { $null }
}

function Get-CleanName($s) { ([regex]::Replace([string]$s, '\p{Cf}', '')).Trim() }

function ConvertFrom-VCards($text) {
  $map = @{}
  $text = $text -replace "\r?\n[ \t]", ''
  foreach ($card in [regex]::Split($text, '(?m)^BEGIN:VCARD')) {
    if ($card -notmatch '(?m)^FN[^:\r\n]*:(.+?)\r?$') { continue }
    $name = Get-CleanName ($Matches[1] -replace '\\(.)', '$1')
    $tels = @([regex]::Matches($card, '(?m)^(?:item\d+\.)?TEL[^:\r\n]*:(.+?)\r?$') | ForEach-Object { $_.Groups[1].Value.Trim() })
    if ($name -and $tels.Count) { $map[$name] = @(@($map[$name]) + $tels | Where-Object { $_ } | Select-Object -Unique) }
  }
  $map
}

$script:ContactTask = $null
function Start-ContactSync {
  if ($script:ContactTask) { return }
  $addr = Get-PhoneAddress
  if ($addr) { $script:ContactTask = [BirdThing.Phone]::ContactsAsync($addr) }
}
function Complete-ContactSync {
  $t = $script:ContactTask
  if (-not $t -or -not $t.IsCompleted) { return }
  $script:ContactTask = $null
  if ($t.IsFaulted) { Write-Log "contacts failed: $($t.Exception.InnerException.Message)"; return }
  $map = ConvertFrom-VCards $t.Result
  if ($map.Count) {
    $script:Contacts = $map
    $map | ConvertTo-Json -Compress | Set-Content $ContactFile -Encoding UTF8
  }
  Write-Log "contacts: $($map.Count)"
}

function Find-Numbers($title) {
  $name = Get-CleanName $title
  if ($script:Contacts.ContainsKey($name)) { return @($script:Contacts[$name]) }
  if ($name -match '^\+?[\d ().\-]{3,24}$') { return @($name) }
  @()
}

# WhatsApp wants the full international number, digits only
function ConvertTo-WaNumber($number) {
  $d = $number -replace '[^\d+]', ''
  if ($d.StartsWith('+')) { return $d.Substring(1) }
  if ($d.Length -eq 10) { return "1$d" }
  $d
}

# --- reply window ------------------------------------------------------------
$script:Sends = New-Object Collections.ArrayList
$script:Forms = @{}

function Show-ReplyWindow($n) {
  $uid = [string]$n.uid
  if ($script:Forms[$uid] -and -not $script:Forms[$uid].IsDisposed) { $script:Forms[$uid].Activate(); return }
  $id = Get-AppId $n
  $kind = switch ($id) {
    'com.apple.MobileSMS' { 'sms' }
    'net.whatsapp.WhatsApp' { 'wa' }
    'net.whatsapp.WhatsAppSMB' { 'wa' }
    default { 'read' }
  }

  $f = New-Object Windows.Forms.Form
  $f.Text = "$($n.app) - $($n.title)"
  $f.FormBorderStyle = 'FixedDialog'; $f.MaximizeBox = $false; $f.MinimizeBox = $false
  $f.Font = New-Object Drawing.Font('Segoe UI', 10)
  $f.AutoScaleDimensions = New-Object Drawing.SizeF 96, 96; $f.AutoScaleMode = 'Dpi'
  $f.ClientSize = New-Object Drawing.Size 400, 270
  $f.BackColor = [Drawing.Color]::White
  $f.TopMost = $true; $f.ShowInTaskbar = $true
  $f.Icon = [Drawing.Icon]::FromHandle(([Drawing.Bitmap]::FromFile($PhoneIcon)).GetHicon())

  function Add-Control($c, $x, $y, $w, $h) {
    $c.Location = New-Object Drawing.Point $x, $y; $c.Size = New-Object Drawing.Size $w, $h
    $f.Controls.Add($c); $c
  }
  $pic = Add-Control (New-Object Windows.Forms.PictureBox) 16 16 40 40
  $pic.SizeMode = 'Zoom'; $pic.ImageLocation = Get-AppIcon $n
  $who = Add-Control (New-Object Windows.Forms.Label) 66 24 318 26
  $who.Font = New-Object Drawing.Font('Segoe UI Semibold', 11); $who.Text = [string]$n.title; $who.UseMnemonic = $false
  $msg = Add-Control (New-Object Windows.Forms.TextBox) 16 66 368 62
  $msg.Multiline = $true; $msg.ReadOnly = $true; $msg.BorderStyle = 'None'; $msg.BackColor = $f.BackColor
  $msg.ScrollBars = if (([string]$n.message).Length -gt 150) { 'Vertical' } else { 'None' }; $msg.TabStop = $false
  if ($Set.text) { $msg.Text = ([string]$n.message) -replace "`r?`n", "`r`n" }
  $to = Add-Control (New-Object Windows.Forms.ComboBox) 16 136 368 26
  $box = Add-Control (New-Object Windows.Forms.TextBox) 16 170 368 52
  $box.Multiline = $true
  $status = Add-Control (New-Object Windows.Forms.Label) 16 228 262 36
  $status.ForeColor = [Drawing.Color]::DimGray; $status.Font = New-Object Drawing.Font('Segoe UI', 8.5); $status.UseMnemonic = $false
  $btn = Add-Control (New-Object Windows.Forms.Button) 284 228 100 32
  $btn.FlatStyle = 'System'

  if (-not $script:Contacts.Count) { Start-ContactSync }   # e.g. just paired
  $numbers = @(Find-Numbers $n.title)
  foreach ($num in $numbers) { [void]$to.Items.Add($num) }
  if ($numbers.Count) { $to.SelectedIndex = 0 }
  $state = @{ kind = $kind; address = $null; app = $id }

  switch ($kind) {
    'sms' {
      $btn.Text = 'Send'
      $state.address = Get-PhoneAddress
      if (-not $state.address) {
        $status.Text = 'Pair this PC with your iPhone to reply.'
        $btn.Text = 'Bluetooth...'; $box.Enabled = $false; $to.Visible = $false
        $state.kind = 'pair'
      } elseif (-not $numbers.Count) { $status.Text = 'Not in contacts (group chats cannot be replied to). Type a number above.' }
      else { $status.Text = 'Enter sends, Shift+Enter adds a line.' }
    }
    'wa' {
      $btn.Text = 'Open'
      $to.Visible = $numbers.Count -gt 1
      $status.Text = if ($numbers.Count) { 'Opens WhatsApp with your text. Press Enter there to send.' }
                     else { 'Opens WhatsApp with your text. Pick the chat there.' }
    }
    default {
      $to.Visible = $false; $box.Visible = $false
      $btn.Text = if ($id -eq 'com.google.Gmail') { 'Open Gmail' } else { 'Close' }
    }
  }

  # the handlers run later, so they find everything through the form's Tag
  $f.Tag = @{ state = $state; to = $to; box = $box; status = $status; btn = $btn }
  $btn.add_Click({ param($s) Invoke-Reply $s.FindForm() })
  $box.add_KeyDown({ param($s, $e)
    if ($e.KeyCode -eq 'Return' -and -not $e.Shift) { $e.SuppressKeyPress = $true; Invoke-Reply $s.FindForm() } })
  $f.KeyPreview = $true
  $f.add_KeyDown({ param($s, $e) if ($e.KeyCode -eq 'Escape') { $s.Close() } })

  $area = [Windows.Forms.Screen]::PrimaryScreen.WorkingArea
  $f.StartPosition = 'Manual'
  $f.Show()
  $f.Location = New-Object Drawing.Point ($area.Right - $f.Width - 12), ($area.Bottom - $f.Height - 12)
  $f.Activate(); [void]$box.Focus()
  $script:Forms[$uid] = $f
}

function Invoke-Reply($f) {
  $t = $f.Tag
  if (-not $t.btn.Enabled) { return }
  $text = $t.box.Text.Trim()
  switch ($t.state.kind) {
    'pair' { Start-Process 'ms-settings:bluetooth' }
    'read' { if ($t.state.app -eq 'com.google.Gmail') { Start-Process 'https://mail.google.com/' }; $f.Close() }
    'wa' {
      if (-not $text) { return }
      $query = "text=$([Uri]::EscapeDataString($text))"
      if ($t.to.Text) { $query = "phone=$(ConvertTo-WaNumber $t.to.Text)&$query" }
      [Windows.Forms.Clipboard]::SetText($text)
      $url = if (Test-Path 'Registry::HKEY_CLASSES_ROOT\whatsapp') { "whatsapp://send?$query" } else { "https://web.whatsapp.com/send?$query" }
      Start-Process $url
      $f.Close()
    }
    'sms' {
      $number = $t.to.Text.Trim()
      if (-not $text) { return }
      if ($number -notmatch '^(\+?[\d ().\-]{3,24}|[^@\s]+@[^@\s]+)$') { $t.status.Text = 'Enter a phone number first.'; return }
      $t.btn.Enabled = $false; $t.box.ReadOnly = $true
      $t.status.Text = 'Sending...'
      $number = $number -replace '[ ().\-]', ''
      [void]$script:Sends.Add(@{ form = $f; task = [BirdThing.Phone]::SendAsync($t.state.address, $number, $text) })
    }
  }
}

function Complete-Sends {
  foreach ($s in @($script:Sends)) {
    if (-not $s.task.IsCompleted) { continue }
    $script:Sends.Remove($s)
    $f = $s.form
    if ($s.task.IsFaulted) {
      $why = $s.task.Exception.InnerException.Message
      Write-Log "send failed: $why"
      if ($f.IsDisposed) { $Tray.ShowBalloonTip(5000, 'Reply not sent', $why, 'Warning'); continue }
      # never resend by itself: after a timeout the message may already be gone
      $f.Tag.status.Text = "Not confirmed: $why"
      $f.Tag.btn.Enabled = $true; $f.Tag.box.ReadOnly = $false
    } else {
      Write-Log 'reply sent'
      if (-not $f.IsDisposed) { $f.Close() }
    }
  }
}
