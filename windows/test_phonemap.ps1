# Checks PhoneMap.cs against a fake iPhone over loopback TCP (no Bluetooth).
Add-Type -Path "$PSScriptRoot\PhoneMap.cs"
Add-Type -TypeDefinition @'
using System; using System.Collections.Generic; using System.IO; using System.Net; using System.Net.Sockets; using System.Text; using System.Threading;
public static class FakePhone {
  public static List<byte[]> Seen = new List<byte[]>();
  public static TcpListener Start() {
    var l = new TcpListener(IPAddress.Loopback, 0); l.Start();
    new Thread(() => {
      while (true) {
        TcpClient c; try { c = l.AcceptTcpClient(); } catch { return; }
        new Thread(() => {
        var s = c.GetStream(); int gets = 0;
        while (true) {
          var h = Read(s, 3); if (h == null) break;
          var body = Read(s, ((h[1] << 8) | h[2]) - 3); Seen.Add(Cat(h, body));
          byte[] r;
          if (h[0] == 0x80) r = new byte[] { 0xA0,0,12, 0x10,0, 0,0xFF, 0xCB,0,0,0,7 };   // max packet 255: forces chunking
          else if (h[0] == 0x02) r = new byte[] { 0x90,0,3 };
          else if (h[0] == 0x83) {
            var part = Encoding.UTF8.GetBytes(gets == 0 ? "BEGIN:VCARD\r\nFN:Test Per" : "son\r\nTEL:+15550100\r\nEND:VCARD\r\n");
            r = Cat(new byte[] { (byte)(gets == 0 ? 0x90 : 0xA0), 0, (byte)(part.Length + 6), (byte)(gets == 0 ? 0x48 : 0x49), 0, (byte)(part.Length + 3) }, part); gets++; }
          else r = new byte[] { 0xA0,0,3 };
          s.Write(r, 0, r.Length);
        }
        c.Close();
        }) { IsBackground = true }.Start();
      }
    }) { IsBackground = true }.Start();
    return l;
  }
  static byte[] Read(Stream s, int n) { var b = new byte[n]; for (int g = 0; g < n; ) { int r; try { r = s.Read(b, g, n - g); } catch { return null; } if (r <= 0) return null; g += r; } return b; }
  static byte[] Cat(byte[] a, byte[] b) { var x = new byte[a.Length + b.Length]; a.CopyTo(x, 0); b.CopyTo(x, a.Length); return x; }
}
'@

$fail = 0
function Assert($ok, $what) { if ($ok) { "ok   $what" } else { "FAIL $what"; $script:fail++ } }
$srv = [FakePhone]::Start()
$port = $srv.LocalEndpoint.Port
function New-Client { $c = New-Object Net.Sockets.TcpClient '127.0.0.1', $port; $c.ReceiveTimeout = 5000; New-Object BirdThing.Obex($c.GetStream()) }

$text = ("long message with an apostrophe " + [char]0x2019 + " and lines`nsecond ") * 12
$o = New-Client
$o.Connect('bb582b40420c11dbb0de0800200c9a66')
$o.SetPath('telecom'); $o.SetPath('msg'); $o.PushMessage('+15550100', $text)
$puts = @([FakePhone]::Seen | Where-Object { $_[0] -eq 0x02 -or $_[0] -eq 0x82 })
Assert ($puts.Count -gt 1) "body split into $($puts.Count) packets"
Assert (@($puts | Where-Object { $_.Length -gt 255 }).Count -eq 0) 'no packet over the phone maximum'
$sent = New-Object IO.MemoryStream
foreach ($p in $puts) {
  for ($i = 3; $i -lt $p.Length; ) {
    $id = $p[$i]; $len = if ($id -eq 0xCB) { 5 } else { $p[$i+1] * 256 + $p[$i+2] }
    if ($id -eq 0x48 -or $id -eq 0x49) { $sent.Write($p, $i + 3, $len - 3) }
    $i += $len
  }
}
$want = [BirdThing.Obex]::BuildMessage('+15550100', $text)
Assert ([Convert]::ToBase64String($sent.ToArray()) -eq [Convert]::ToBase64String($want)) 'reassembled body matches'
$bm = [Text.Encoding]::UTF8.GetString($want)
$m = [regex]::Match($bm, '(?s)LENGTH:(\d+)\r\n(BEGIN:MSG\r\n.*END:MSG\r\n)')
Assert ([Text.Encoding]::UTF8.GetByteCount($m.Groups[2].Value) -eq [int]$m.Groups[1].Value) 'LENGTH counts bytes of the MSG block'

$o = New-Client
$o.Connect('796135f0f0c511d809660800200c9a66')
Assert ($o.PullPhonebook() -match "FN:Test Person`r`nTEL:\+15550100") 'contacts joined across two replies'
$srv.Stop()
"$fail failure(s)"
exit $fail
