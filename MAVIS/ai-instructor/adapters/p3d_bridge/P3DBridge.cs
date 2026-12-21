// P3DBridge -- tiny console bridge between MAVIS (Python) and Prepar3D v6.
//
// Why it exists: the P3D v6 SDK ships SimConnect only as a static .lib and a
// managed .NET assembly -- there is no SimConnect.dll for Python's ctypes to
// load (the MSFS adapter's `pysimconnect` can't talk to P3D). So this program
// uses the SDK's managed assembly and speaks a line protocol with Python over
// stdin / stdout. sim_p3d.py compiles it on first use (csc.exe ships with
// Windows' .NET Framework 4 -- no Visual Studio needed).
//
// Written for the C# 5 compiler (no string interpolation, no ?.).
//
// stdout lines:   T|{json}      telemetry frame (keys = _Telem fields)
//                 I|{json}      aircraft title / atc model / atc type
//                 O|text        connected
//                 E|text        a SimConnect exception or bridge error
// stdin lines ('|' separated):
//                 event|NAME|value
//                 setvar|NAME|UNITS|value
//                 initpos|lat|lon|alt_ft|pitch|bank|hdg|onground|airspeed
//                 lock|1or0|EVENT,EVENT,...
//                 theme|NAME
//                 ident
//                 quit
using System;
using System.Collections.Generic;
using System.Globalization;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using LockheedMartin.Prepar3D.SimConnect;

enum DEF { Telem = 1, Ident = 2, InitPos = 3, SetBase = 100 }
enum REQ { Telem = 1, Ident = 2 }
enum EV { Base = 1000 }
enum GRP { Lock = 77 }

// Field order == the order the definition is registered in.
[StructLayout(LayoutKind.Sequential, Pack = 1)]
struct _Telem
{
    public double lat, lon, alt_msl, alt_agl, ias, hdg, bank, pitch, flaps_deg, on_ground,
        rpm, n1, aileron, elevator, rudder, throttle, brake_left, brake_right, local_time_s,
        flaps_handle_pct, elev_trim, rudder_trim, ail_trim, nose_gnd, gs,
        frz_pos, frz_alt, frz_att, zulu_s;
}

[StructLayout(LayoutKind.Sequential, CharSet = CharSet.Ansi, Pack = 1)]
struct _Ident
{
    [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 256)] public string title;
    [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 256)] public string atc_model;
    [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 256)] public string atc_type;
}

[StructLayout(LayoutKind.Sequential, Pack = 1)]
struct _D1 { public double v; }

static class Bridge
{
    static SimConnect sc;
    static readonly object outLock = new object();
    static readonly Queue<string> cmds = new Queue<string>();
    static readonly Dictionary<string, int> evIds = new Dictionary<string, int>();
    static readonly Dictionary<string, int> setDefs = new Dictionary<string, int>();
    static readonly List<string> lockEvents = new List<string>();
    static bool initPosDefined, locked;
    static int nextEv = 0, nextSetDef = 0;
    static DateTime lastT = DateTime.MinValue;
    static readonly CultureInfo IC = CultureInfo.InvariantCulture;

    static void Out(string s) { lock (outLock) { Console.Out.WriteLine(s); Console.Out.Flush(); } }
    static string Esc(string s) { return (s ?? "").Replace("\\", "\\\\").Replace("\"", "\\\"").Replace("\r", " ").Replace("\n", " "); }

    static void Main(string[] args)
    {
        uint cfgIndex = args.Length > 0 ? uint.Parse(args[0]) : 0;
        var wake = new AutoResetEvent(false);
        try { sc = new SimConnect("MAVIS", IntPtr.Zero, 0, wake, cfgIndex); }
        catch (Exception e) { Out("E|open failed: " + Esc(e.Message)); Environment.Exit(2); }

        sc.OnRecvOpen += delegate (SimConnect s, SIMCONNECT_RECV_OPEN d) { Out("O|" + Esc(d.szApplicationName)); };
        sc.OnRecvQuit += delegate (SimConnect s, SIMCONNECT_RECV d) { Out("E|sim quit"); Environment.Exit(3); };
        sc.OnRecvException += delegate (SimConnect s, SIMCONNECT_RECV_EXCEPTION d)
        {
            Out("E|SimConnect exception " + ((SIMCONNECT_EXCEPTION)d.dwException) + " (send " + d.dwSendID + " index " + d.dwIndex + ")");
        };
        sc.OnRecvSimobjectData += OnData;

        try { DefineTelemetry(); }
        catch (Exception e) { Out("E|define failed: " + Esc(e.Message)); Environment.Exit(4); }

        var t = new Thread(delegate ()
        {
            string line;
            while ((line = Console.In.ReadLine()) != null) { lock (cmds) { cmds.Enqueue(line); } wake.Set(); }
            lock (cmds) { cmds.Enqueue("quit"); }
            wake.Set();
        });
        t.IsBackground = true; t.Start();

        while (true)
        {
            wake.WaitOne(25);
            try { sc.ReceiveMessage(); } catch (Exception e) { Out("E|receive: " + Esc(e.Message)); }
            while (true)
            {
                string c;
                lock (cmds) { if (cmds.Count == 0) break; c = cmds.Dequeue(); }
                try { if (!Handle(c)) { try { sc.Close(); } catch { } return; } }
                catch (Exception e) { Out("E|" + Esc(c.Split('|')[0]) + ": " + Esc(e.Message)); }
            }
        }
    }

    static void Add(string name, string units)
    {
        sc.AddToDataDefinition(DEF.Telem, name, units, SIMCONNECT_DATATYPE.FLOAT64, 0.0f, 0xFFFFFFFF);
    }

    static void DefineTelemetry()
    {
        // MUST match _Telem's field order.
        Add("PLANE LATITUDE", "degrees");
        Add("PLANE LONGITUDE", "degrees");
        Add("PLANE ALTITUDE", "feet");
        Add("PLANE ALT ABOVE GROUND", "feet");
        Add("AIRSPEED INDICATED", "knots");
        Add("PLANE HEADING DEGREES TRUE", "degrees");
        Add("PLANE BANK DEGREES", "degrees");
        Add("PLANE PITCH DEGREES", "degrees");
        Add("TRAILING EDGE FLAPS LEFT ANGLE", "degrees");
        Add("SIM ON GROUND", "bool");
        Add("GENERAL ENG RPM:1", "Rpm");
        Add("TURB ENG N1:1", "Percent");
        Add("AILERON POSITION", "Position");
        Add("ELEVATOR POSITION", "Position");
        Add("RUDDER POSITION", "Position");
        Add("GENERAL ENG THROTTLE LEVER POSITION:1", "Percent");
        Add("BRAKE LEFT POSITION", "Position");
        Add("BRAKE RIGHT POSITION", "Position");
        Add("LOCAL TIME", "seconds");
        Add("FLAPS HANDLE PERCENT", "Percent");
        Add("ELEVATOR TRIM PCT", "Percent");
        Add("RUDDER TRIM PCT", "Percent");
        Add("AILERON TRIM PCT", "Percent");
        Add("GEAR IS ON GROUND:0", "Bool");
        Add("GROUND VELOCITY", "Knots");
        Add("IS LATITUDE LONGITUDE FREEZE ON", "Bool");
        Add("IS ALTITUDE FREEZE ON", "Bool");
        Add("IS ATTITUDE FREEZE ON", "Bool");
        Add("ZULU TIME", "seconds");
        sc.RegisterDataDefineStruct<_Telem>(DEF.Telem);
        // every 2nd visual frame -> ~30 Hz at 60 fps; output is further capped below
        sc.RequestDataOnSimObject(REQ.Telem, DEF.Telem, 0, SIMCONNECT_PERIOD.VISUAL_FRAME,
                                  SIMCONNECT_DATA_REQUEST_FLAG.DEFAULT, 0, 2, 0);

        sc.AddToDataDefinition(DEF.Ident, "TITLE", null, SIMCONNECT_DATATYPE.STRING256, 0.0f, 0xFFFFFFFF);
        sc.AddToDataDefinition(DEF.Ident, "ATC MODEL", null, SIMCONNECT_DATATYPE.STRING256, 0.0f, 0xFFFFFFFF);
        sc.AddToDataDefinition(DEF.Ident, "ATC TYPE", null, SIMCONNECT_DATATYPE.STRING256, 0.0f, 0xFFFFFFFF);
        sc.RegisterDataDefineStruct<_Ident>(DEF.Ident);
    }

    static void OnData(SimConnect s, SIMCONNECT_RECV_SIMOBJECT_DATA d)
    {
        if (d.dwData == null || d.dwData.Length == 0) return;
        if (d.dwRequestID == (uint)REQ.Telem)
        {
            var now = DateTime.UtcNow;
            if ((now - lastT).TotalMilliseconds < 30) return;
            lastT = now;
            var t = (_Telem)d.dwData[0];
            var sb = new StringBuilder("T|{");
            bool first = true;
            foreach (FieldInfo f in typeof(_Telem).GetFields())
            {
                if (!first) sb.Append(','); first = false;
                double v = (double)f.GetValue(t);
                if (double.IsNaN(v) || double.IsInfinity(v)) v = 0;
                sb.Append('"').Append(f.Name).Append("\":").Append(v.ToString("R", IC));
            }
            sb.Append('}');
            Out(sb.ToString());
        }
        else if (d.dwRequestID == (uint)REQ.Ident)
        {
            var i = (_Ident)d.dwData[0];
            Out("I|{\"title\":\"" + Esc(i.title) + "\",\"atc_model\":\"" + Esc(i.atc_model) + "\",\"atc_type\":\"" + Esc(i.atc_type) + "\"}");
        }
    }

    static EV EventId(string name)
    {
        int id;
        if (!evIds.TryGetValue(name, out id))
        {
            id = (int)EV.Base + nextEv++;
            sc.MapClientEventToSimEvent((EV)id, name);
            evIds[name] = id;
        }
        return (EV)id;
    }

    static bool Handle(string line)
    {
        string[] p = line.Split('|');
        switch (p[0])
        {
            case "quit":
                return false;
            case "ident":
                sc.RequestDataOnSimObject(REQ.Ident, DEF.Ident, 0, SIMCONNECT_PERIOD.ONCE,
                                          SIMCONNECT_DATA_REQUEST_FLAG.DEFAULT, 0, 0, 0);
                break;
            case "event":
                // group id is a priority here (GROUPID_IS_PRIORITY): 1 = highest
                sc.TransmitClientEvent(0, EventId(p[1]), p.Length > 2 ? (uint)(long.Parse(p[2], IC) & 0xFFFFFFFF) : 0u,
                                       (GRP)1, SIMCONNECT_EVENT_FLAG.GROUPID_IS_PRIORITY);
                break;
            case "setvar":
            {
                string key = p[1] + "|" + p[2];
                int def;
                if (!setDefs.TryGetValue(key, out def))
                {
                    def = (int)DEF.SetBase + nextSetDef++;
                    sc.AddToDataDefinition((DEF)def, p[1], p[2], SIMCONNECT_DATATYPE.FLOAT64, 0.0f, 0xFFFFFFFF);
                    sc.RegisterDataDefineStruct<_D1>((DEF)def);
                    setDefs[key] = def;
                }
                var d1 = new _D1(); d1.v = double.Parse(p[3], IC);
                sc.SetDataOnSimObject((DEF)def, 0, SIMCONNECT_DATA_SET_FLAG.DEFAULT, d1);
                break;
            }
            case "initpos":
            {
                if (!initPosDefined)
                {
                    sc.AddToDataDefinition(DEF.InitPos, "Initial Position", "", SIMCONNECT_DATATYPE.INITPOSITION, 0.0f, 0xFFFFFFFF);
                    sc.RegisterDataDefineStruct<SIMCONNECT_DATA_INITPOSITION>(DEF.InitPos);
                    initPosDefined = true;
                }
                var ip = new SIMCONNECT_DATA_INITPOSITION();
                ip.Latitude = double.Parse(p[1], IC); ip.Longitude = double.Parse(p[2], IC);
                ip.Altitude = double.Parse(p[3], IC); ip.Pitch = double.Parse(p[4], IC);
                ip.Bank = double.Parse(p[5], IC); ip.Heading = double.Parse(p[6], IC);
                ip.OnGround = uint.Parse(p[7], IC); ip.Airspeed = uint.Parse(p[8], IC);
                sc.SetDataOnSimObject(DEF.InitPos, 0, SIMCONNECT_DATA_SET_FLAG.DEFAULT, ip);
                break;
            }
            case "lock":
            {
                bool on = p[1] == "1";
                if (on && !locked)
                {
                    foreach (string n in p[2].Split(','))
                    {
                        if (n.Length == 0) continue;
                        try { sc.AddClientEventToNotificationGroup(GRP.Lock, EventId(n), true); } catch { }
                    }
                    sc.SetNotificationGroupPriority(GRP.Lock, 10000000u);   // highest maskable
                    locked = true;
                }
                else if (!on && locked)
                {
                    sc.ClearNotificationGroup(GRP.Lock);
                    locked = false;
                }
                break;
            }
            case "theme":
                sc.WeatherSetModeTheme(p[1]);
                break;
            default:
                Out("E|unknown command " + Esc(p[0]));
                break;
        }
        return true;
    }
}
