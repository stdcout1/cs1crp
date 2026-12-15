using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;
using Colossal.Logging;
using Colossal.Serialization.Entities;
using Game;
using Game.Modding;
using Game.SceneFlow;
using Game.Serialization;
using Newtonsoft.Json;
using Unity.Entities;
using UnityEngine;

namespace Cs1crpStateCapture
{
    public class Mod : IMod
    {
        static readonly Lazy<ILog> Logger = new Lazy<ILog>(() => LogManager.GetLogger("Cs1crpStateCapture").SetShowsErrorsInUI(false));
        internal static ILog Log => Logger.Value;
        public void OnLoad(UpdateSystem updates)
        {
            // No system, polling, directory creation or game edits without a session opt-in.
            if (Environment.GetEnvironmentVariable("CS1CRP_STATE_CAPTURE") != "1" &&
                !(GameManager.instance.cmdLine ?? Array.Empty<string>()).Contains("-cs1crpStateCapture")) return;
            updates.UpdateAt<CaptureSystem>(SystemUpdatePhase.MainLoop);
            Log.Info("Opted in; awaiting a fresh PID-bound request for the pinned test save");
        }
        public void OnDispose() { CaptureSystem.Stop(); }
    }

    internal sealed class Request
    {
        internal const string Default = "default-512", Detail = "detail-2048";
        public string runId, prefab, preset = Default; // missing in pre-preset requests
        internal int Size => preset == Default ? 512 : preset == Detail ? 2048 : 0;
        internal string Profile => Size == 0 ? null : $"stock-spike-{Size}-pitch12-fov10-ev14-singleLod";
        public int pid, entityIndex, entityVersion;
        public long issuedUtcMs;
    }

    [DisableAutoCreation]
    public partial class CaptureSystem : GameSystemBase
    {
        internal const string Pin = "c51c00000000000000000000000000a1";
        internal static readonly string[] Ids = { "parked-yaw-minus90", "parked-yaw-plus90" };
        static readonly int Pid = System.Diagnostics.Process.GetCurrentProcess().Id;
        static CaptureSystem instance;
        static long Now => DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
        static string Root => Path.Combine(Application.persistentDataPath, "Mods", "Cs1crpStateCapture");
        long loadCompleteMs, startMs;
        bool loaded;
        float nextPoll, deadline;
        Request request;
        string dir, guidAtClaim;
        Rig rig;
        readonly List<object> views = new List<object>();

        protected override void OnCreate() { base.OnCreate(); instance = this; }
        internal static void Stop() { if (instance != null) { instance.Finish("mod disposed"); instance.Enabled = false; } }
        protected override void OnDestroy() { Finish("system destroyed"); instance = null; base.OnDestroy(); }
        // GameManager.LoadSimulationData calls preload BEFORE replacing the context/deserializing.
        protected override void OnGamePreload(Purpose purpose, GameMode mode) { Finish("world changed"); loaded = false; }
        protected override void OnGameLoadingComplete(Purpose purpose, GameMode mode)
        {
            loaded = purpose == Purpose.LoadGame && mode == GameMode.Game;
            loadCompleteMs = Now;
        }
        string LiveGuid()
        {
            if (!World.IsCreated || World != World.DefaultGameObjectInjectionWorld) return null;
            var loader = World.GetExistingSystemManaged<LoadGameSystem>();
            if (loader == null || loader.context.purpose != Purpose.LoadGame) return null;
            return loader.context.instigatorGuid.ToString().ToLowerInvariant();
        }
        internal static void Require(bool condition, string error) { if (!condition) throw new InvalidOperationException(error); }
        static void Local(string path)
        {
            Require((File.GetAttributes(path) & FileAttributes.ReparsePoint) == 0, "refusing filesystem redirect: " + path);
        }
        static void SafeDir(string runDir)
        {
            Local(Path.GetDirectoryName(Root)); Local(Root); Local(Path.GetDirectoryName(runDir)); Local(runDir);
        }
        internal static void WriteNew(string dir, string constantLeaf, byte[] bytes)
        {
            SafeDir(dir);
            using (var f = new FileStream(Path.Combine(dir, constantLeaf), FileMode.CreateNew, FileAccess.Write, FileShare.None))
                f.Write(bytes, 0, bytes.Length);
        }
        protected override void OnUpdate()
        {
            try
            {
                if (request == null)
                {
                    if (UnityEngine.Time.realtimeSinceStartup < nextPoll) return;
                    nextPoll = UnityEngine.Time.realtimeSinceStartup + 0.25f;
                    var inbox = Path.Combine(Root, "request.json");
                    if (!File.Exists(inbox)) return;
                    Local(Root); Local(inbox);
                    Require(new FileInfo(inbox).Length <= 4096, "oversize request");
                    var bytes = File.ReadAllBytes(inbox);
                    var r = JsonConvert.DeserializeObject<Request>(Encoding.UTF8.GetString(bytes));
                    Require(r != null && Guid.TryParseExact(r.runId, "N", out var id) && id.ToString("N") == r.runId, "invalid run id");
                    var runDir = Path.Combine(Root, "runs", r.runId);
                    SafeDir(runDir); // CLI creates an exclusive fresh run dir; never adopt a previous output.
                    var intent = Path.Combine(runDir, "intent.json"); Local(intent);
                    Require(Directory.GetFileSystemEntries(runDir).Length == 1 && File.ReadAllBytes(intent).SequenceEqual(bytes), "not a fresh matching intent");
                    var claimed = Path.Combine(runDir, "claimed.json");
                    File.Move(inbox, claimed); // atomic one-shot; never overwrite a claim
                    request = r; dir = runDir; startMs = Now; deadline = UnityEngine.Time.realtimeSinceStartup + 45; views.Clear(); guidAtClaim = null;
                    Require(File.ReadAllBytes(claimed).SequenceEqual(bytes), "request changed during claim");
                    guidAtClaim = LiveGuid();
                    Require(r.pid == Pid && startMs >= r.issuedUtcMs && startMs - r.issuedUtcMs <= 60000, "stale request or wrong PID");
                    Require(loaded && r.issuedUtcMs >= loadCompleteMs, "request not from this loaded world");
                    Gate();
                    Require(r.Size != 0, "unknown capture preset");
                    Require(!string.IsNullOrWhiteSpace(r.prefab) && r.prefab.Length <= 128 && r.entityIndex > 0 && r.entityVersion > 0, "invalid subject");
                    rig = new Rig(World, r, dir);
                    rig.Start();
                }
                Gate();
                Require(UnityEngine.Time.realtimeSinceStartup < deadline, "capture timeout (45 s)");
                var state = rig.Tick();
                Gate();
                Require(UnityEngine.Time.realtimeSinceStartup < deadline, "capture exceeded 45 s");
                if (state != null) views.Add(state);
                if (views.Count == Ids.Length) Finish(null);
            }
            catch (Exception ex)
            {
                if (request != null) Finish(ex.GetBaseException().Message);
                else { nextPoll = UnityEngine.Time.realtimeSinceStartup + 5; Mod.Log.Warn("Rejected inbox: " + ex.GetBaseException().Message); }
            }
        }
        void Gate()
        {
            Require(loaded && GameManager.instance.gameMode == GameMode.Game && !GameManager.instance.isGameLoading &&
                    LiveGuid() == Pin, "wrong world: expected the live pinned SaveGameMetadata GUID");
        }
        void Finish(string error)
        {
            if (request == null) return;
            if (rig != null)
            {
                // Still release our own GPU resources when the old world has already gone away.
                bool sameWorld = false;
                try { sameWorld = LiveGuid() == Pin; }
                catch (Exception ex) { error = (error + " world identity lost: " + ex.GetBaseException().Message).Trim(); }
                try { rig.Restore(sameWorld); }
                catch (Exception ex) { error = (error + " restore: " + ex.GetBaseException().Message).Trim(); }
            }
            try
            {
                var receipt = new { schema = 2, preset = request.preset, profile = request.Profile,
                    runId = request.runId, pid = Pid, issuedUtcMs = request.issuedUtcMs,
                    startedUtcMs = startMs, finishedUtcMs = Now, saveGuid = guidAtClaim, prefab = request.prefab,
                    entityIndex = request.entityIndex, entityVersion = request.entityVersion,
                    expectedStateIds = Ids, views, status = error == null ? "captured" : "failed",
                    errors = error == null ? Array.Empty<string>() : new[] { error } };
                WriteNew(dir, "receipt.tmp", Encoding.UTF8.GetBytes(JsonConvert.SerializeObject(receipt, Formatting.Indented)));
                File.Move(Path.Combine(dir, "receipt.tmp"), Path.Combine(dir, "receipt.json"));
                Mod.Log.Info("Run " + request.runId + ": " + (error ?? "captured (verify pixels)"));
            }
            catch (Exception ex) { Mod.Log.Error(ex, "No receipt; run FAILED"); }
            finally { rig = null; request = null; dir = null; }
        }
    }
}
