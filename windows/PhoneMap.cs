// Minimal OBEX client for the two iPhone Bluetooth profiles PhoneNotify needs:
// MAP (send an SMS/iMessage) and PBAP (contact names -> numbers).
// It connects only for the length of one operation. C# 5 (PowerShell 5.1 Add-Type).
using System;
using System.Collections.Generic;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Threading.Tasks;

namespace BirdThing
{
    // SOCKADDR_BTH with port 0 + a service class makes Windows do a live SDP lookup
    public class BthEndPoint : EndPoint
    {
        readonly ulong address; readonly Guid service;
        public BthEndPoint(ulong address, Guid service) { this.address = address; this.service = service; }
        public override AddressFamily AddressFamily { get { return (AddressFamily)32; } }
        public override SocketAddress Serialize()
        {
            var sa = new SocketAddress(AddressFamily, 30);
            byte[] a = BitConverter.GetBytes(address), g = service.ToByteArray();
            for (int i = 0; i < 8; i++) sa[2 + i] = a[i];
            for (int i = 0; i < 16; i++) sa[10 + i] = g[i];
            return sa;
        }
    }

    public class Obex
    {
        readonly Stream s;
        byte[] connId = new byte[0];
        int maxPacket = 255;
        public Obex(Stream stream) { s = stream; }

        static byte[] Join(params byte[][] parts)
        {
            var m = new MemoryStream();
            foreach (var p in parts) m.Write(p, 0, p.Length);
            return m.ToArray();
        }
        static byte[] Header(byte id, byte[] value)
        {
            int len = value.Length + 3;
            return Join(new byte[] { id, (byte)(len >> 8), (byte)len }, value);
        }
        static byte[] NameHeader(string name)
        {
            return Header(0x01, name.Length == 0 ? new byte[0] : Encoding.BigEndianUnicode.GetBytes(name + "\0"));
        }
        static byte[] TypeHeader(string type) { return Header(0x42, Encoding.ASCII.GetBytes(type + "\0")); }

        byte[] ReadExact(int n)
        {
            var b = new byte[n];
            for (int got = 0; got < n; )
            {
                int r = s.Read(b, got, n - got);
                if (r <= 0) throw new IOException("the phone closed the connection");
                got += r;
            }
            return b;
        }

        // returns the response code; 'rest' is everything after the 3-byte prefix
        byte Exchange(byte opcode, byte[] payload, out byte[] rest)
        {
            var packet = Join(new byte[] { opcode, (byte)((payload.Length + 3) >> 8), (byte)(payload.Length + 3) }, payload);
            s.Write(packet, 0, packet.Length);
            var head = ReadExact(3);
            rest = ReadExact(((head[1] << 8) | head[2]) - 3);
            return head[0];
        }

        static void Expect(byte code, byte wanted, string step)
        {
            if (code == wanted) return;
            string why = code == 0xC3 || code == 0xC1
                ? "the iPhone refused. Check Settings > Bluetooth > (i) next to this PC: Show Message Notifications and Sync Contacts."
                : "OBEX error 0x" + code.ToString("X2");
            throw new IOException(step + ": " + why);
        }

        static IEnumerable<KeyValuePair<byte, byte[]>> Headers(byte[] d, int i)
        {
            while (i < d.Length)
            {
                byte id = d[i];
                int start, len, next;
                switch (id & 0xC0)
                {
                    case 0x00: case 0x40: next = i + ((d[i + 1] << 8) | d[i + 2]); start = i + 3; break;
                    case 0x80: next = i + 2; start = i + 1; break;
                    default: next = i + 5; start = i + 1; break;
                }
                len = next - start;
                var v = new byte[len];
                Array.Copy(d, start, v, 0, len);
                yield return new KeyValuePair<byte, byte[]>(id, v);
                i = next;
            }
        }

        public void Connect(string targetHex)
        {
            var target = new byte[targetHex.Length / 2];
            for (int i = 0; i < target.Length; i++) target[i] = Convert.ToByte(targetHex.Substring(i * 2, 2), 16);
            byte[] rest;
            var code = Exchange(0x80, Join(new byte[] { 0x10, 0x00, 0xFF, 0xFF }, Header(0x46, target)), out rest);
            Expect(code, 0xA0, "connect");
            maxPacket = Math.Min((rest[2] << 8) | rest[3], 4096);
            foreach (var h in Headers(rest, 4))
                if (h.Key == 0xCB) connId = Join(new byte[] { 0xCB }, h.Value);
        }

        public void SetPath(string folder)
        {
            byte[] rest;
            Expect(Exchange(0x85, Join(new byte[] { 0x02, 0x00 }, connId, NameHeader(folder)), out rest), 0xA0, "open " + folder);
        }

        public static byte[] BuildMessage(string number, string text)
        {
            string msg = "BEGIN:MSG\r\n" + text.Replace("\r\n", "\n").Replace("\n", "\r\n") + "\r\nEND:MSG\r\n";
            string all = "BEGIN:BMSG\r\nVERSION:1.0\r\nSTATUS:UNREAD\r\nTYPE:SMS_GSM\r\nFOLDER:telecom/msg/outbox\r\n" +
                "BEGIN:BENV\r\nBEGIN:VCARD\r\nVERSION:2.1\r\nN:\r\nTEL:" + number + "\r\nEND:VCARD\r\n" +
                "BEGIN:BBODY\r\nCHARSET:UTF-8\r\nLENGTH:" + Encoding.UTF8.GetByteCount(msg) + "\r\n" +
                msg + "END:BBODY\r\nEND:BENV\r\nEND:BMSG\r\n";
            return Encoding.UTF8.GetBytes(all);
        }

        public void PushMessage(string number, string text)
        {
            var body = BuildMessage(number, text);
            // Name "outbox", type x-bt/message, app parameter Charset = UTF-8
            var head = Join(connId, NameHeader("outbox"), TypeHeader("x-bt/message"), Header(0x4C, new byte[] { 0x14, 0x01, 0x01 }));
            int pos = 0;
            while (true)
            {
                int room = maxPacket - 3 - 3 - head.Length;
                int n = Math.Min(room, body.Length - pos);
                var chunk = new byte[n];
                Array.Copy(body, pos, chunk, 0, n);
                pos += n;
                bool last = pos >= body.Length;
                byte[] rest;
                var code = Exchange((byte)(last ? 0x82 : 0x02), Join(head, Header((byte)(last ? 0x49 : 0x48), chunk)), out rest);
                Expect(code, (byte)(last ? 0xA0 : 0x90), "send");
                if (last) return;
                head = connId;
            }
        }

        public string PullPhonebook()
        {
            // MaxListCount = all, Format = vCard 3.0, fields = N, FN, TEL
            var app = new byte[] { 0x04, 2, 0xFF, 0xFF, 0x07, 1, 1, 0x06, 8, 0, 0, 0, 0, 0, 0, 0, 0x86 };
            var request = Join(connId, NameHeader("telecom/pb.vcf"), TypeHeader("x-bt/phonebook"), Header(0x4C, app));
            var data = new MemoryStream();
            while (true)
            {
                byte[] rest;
                var code = Exchange(0x83, request, out rest);
                if (code != 0x90) Expect(code, 0xA0, "read contacts");
                foreach (var h in Headers(rest, 0))
                    if (h.Key == 0x48 || h.Key == 0x49) data.Write(h.Value, 0, h.Value.Length);
                if (code == 0xA0) return Encoding.UTF8.GetString(data.ToArray());
                request = connId;
            }
        }
    }

    public static class Phone
    {
        const string MasTarget = "bb582b40420c11dbb0de0800200c9a66";
        const string PbapTarget = "796135f0f0c511d809660800200c9a66";

        static T Run<T>(ulong address, string uuid16, string target, Func<Obex, T> work)
        {
            using (var sock = new Socket((AddressFamily)32, SocketType.Stream, (ProtocolType)3))
            {
                sock.ReceiveTimeout = 30000;
                sock.SendTimeout = 30000;
                sock.Connect(new BthEndPoint(address, new Guid("0000" + uuid16 + "-0000-1000-8000-00805f9b34fb")));
                using (var stream = new NetworkStream(sock))
                {
                    var obex = new Obex(stream);
                    obex.Connect(target);
                    return work(obex);
                }
            }
        }

        public static Task<string> SendAsync(ulong address, string number, string text)
        {
            return Task.Factory.StartNew(() => Run(address, "1132", MasTarget, o =>
            {
                o.SetPath("telecom");
                o.SetPath("msg");
                o.PushMessage(number, text);
                return "sent";
            }));
        }

        public static Task<string> ContactsAsync(ulong address)
        {
            return Task.Factory.StartNew(() => Run(address, "112f", PbapTarget, o => o.PullPhonebook()));
        }
    }
}
