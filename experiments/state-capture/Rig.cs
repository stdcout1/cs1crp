using System;
using System.Collections.Generic;
using System.Linq;
using System.Reflection;
using System.Security.Cryptography;
using Colossal.Mathematics;
using Colossal.UI;
using Game.Common;
using Game.Objects;
using Game.Prefabs;
using Game.Rendering;
using Game.Rendering.Thumbnails;
using Game.Simulation;
using Game.Tools;
using Game.Vehicles;
using Unity.Entities;
using Unity.Mathematics;
using UnityEngine;
using UnityEngine.Rendering;
using UnityEngine.Rendering.HighDefinition;
using Object = UnityEngine.Object;
using TransformData = Game.Objects.Transform;
using Spike = Game.Rendering.Thumbnails.ThumbnailCaptureSpike;
using static Cs1crpStateCapture.CaptureSystem;

namespace Cs1crpStateCapture
{
    // Capture(Entity) itself has uncancellable awaits and overwrites user's Thumbnails/*.png.
    // Call its synchronous implementation pieces only; each frame returns to the load/subject gate.
    // These are deliberately version-sensitive: if unavailable, fail BEFORE touching the world.
    internal sealed class Rig
    {
        const int Settle = 16, Refine = 6;
        readonly int Size; // from the validated preset, never an arbitrary allocation from the inbox
        const float Pitch = 12, Fov = 10, Ev = 14;
        readonly Dictionary<string, MethodInfo> helper = new Dictionary<string, MethodInfo>();
        readonly World world;
        readonly EntityManager em;
        readonly Entity entity;
        readonly Request request;
        readonly string dir;
        readonly List<Action> worldUndo = new List<Action>();
        CameraUpdateSystem cameras;
        Camera camera;
        PlanetarySystem planet;
        ClimateSystem climate;
        RenderingSystem rendering;
        BatchMeshSystem batches;
        TransformData pose;
        Bounds3 bounds;
        object framing;
        Volume volume;
        GameObject maskObject;
        ThumbnailMaskPass pass;
        Texture2D color, mask;
        float[] visibleDepth;
        Vector3 visibleEye;
        Quaternion visibleRotation;
        int view, since, frameWith;
        bool hidden;
        int[] visibleGrid; // actual HDRP dimensions immediately after rendering, not the destination size
        string firstImage;
        float Yaw => view == 0 ? -90 : 90;
        float TargetYaw => Mathf.Repeat(((Quaternion)pose.m_Rotation).eulerAngles.y + 180 + Yaw, 360);

        internal Rig(World w, Request r, string path)
        {
            world = w; em = w.EntityManager; request = r; dir = path; Size = r.Size;
            entity = new Entity { Index = r.entityIndex, Version = r.entityVersion };
        }
        object Nested(string name, params object[] args)
        {
            var type = typeof(Spike).GetNestedType(name, BindingFlags.NonPublic) ?? throw new MissingMemberException(name);
            return Activator.CreateInstance(type, BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic,
                                            null, args, null);
        }
        object Stock(string name, params object[] args) => helper[name].Invoke(null, args);
        void Snapshot(string name, params object[] args)
        {
            var snapshot = Nested(name, args);
            var restore = snapshot.GetType().GetMethod("Restore") ?? throw new MissingMethodException(name + ".Restore");
            worldUndo.Add(() => restore.Invoke(snapshot, args));
        }
        // The stock helpers consult a mutable static Settings. Borrow it synchronously ONLY.
        void WithSettings(Action action)
        {
            var s = Spike.settings; var fields = s.GetType().GetFields(BindingFlags.Instance | BindingFlags.Public);
            var values = fields.Select(f => f.GetValue(s)).ToArray();
            try
            {
                s.pitch = Pitch; s.yawOffset = Yaw; s.fieldOfView = Fov; s.useFixedExposure = true; s.fixedExposure = Ev;
                s.timeOfDay = 14.5f; s.dayOfYear = 0.5f; s.sunFollowsCamera = true; s.sunElevation = s.sunYawOffset = 45;
                s.disableLodModels = true; s.depthThreshold = 0.25f;
                action();
            }
            finally { for (int i = 0; i < fields.Length; i++) fields[i].SetValue(s, values[i]); }
        }
        Entity Subject()
        {
            Require(em.Exists(entity) && em.HasComponent<Vehicle>(entity) && em.HasComponent<TransformData>(entity) &&
                    em.HasComponent<PrefabRef>(entity) && !em.HasComponent<Deleted>(entity) && !em.HasComponent<Temp>(entity),
                    "stale entity/version or not a placed vehicle");
            var p = em.GetComponentData<PrefabRef>(entity).m_Prefab;
            Require(em.HasComponent<ObjectGeometryData>(p) && world.GetExistingSystemManaged<PrefabSystem>().TryGetPrefab<VehiclePrefab>(p, out var prefab)
                    && prefab != null && prefab.name == request.prefab, "wrong prefab or missing object geometry");
            Require(em.HasComponent<Hidden>(entity) == hidden, "subject visibility changed outside capture");
            return p;
        }
        internal void Start()
        {
            var p = Subject();
            Require(!Spike.isCapturing && !Spike.isPreviewingHiddenOwnedElements, "stock thumbnail capture/preview busy");
            foreach (var name in new[] { "CreateThumbnailVolume", "CreateMaskPass", "ApplyEnvironment", "ApplyCamera", "Render", "BuildMask" })
                helper.Add(name, typeof(Spike).GetMethod(name, BindingFlags.NonPublic | BindingFlags.Static) ?? throw new MissingMethodException(name));
            pose = em.GetComponentData<TransformData>(entity); bounds = em.GetComponentData<ObjectGeometryData>(p).m_Bounds;
            Require(math.all(math.isfinite(bounds.min) & math.isfinite(bounds.max)) && math.all(bounds.max > bounds.min), "invalid prefab bounds");
            camera = Camera.main; Require(camera != null && SystemInfo.supportsComputeShaders, "GPU camera/compute unavailable");
            cameras = world.GetExistingSystemManaged<CameraUpdateSystem>(); batches = world.GetExistingSystemManaged<BatchMeshSystem>();
            planet = world.GetExistingSystemManaged<PlanetarySystem>(); climate = world.GetExistingSystemManaged<ClimateSystem>();
            rendering = world.GetExistingSystemManaged<RenderingSystem>();
            framing = Nested("Framing"); framing.GetType().GetField("distanceScale").SetValue(framing, 1f);
            Snapshot("EnvironmentState", planet, climate, rendering); Snapshot("CameraState", cameras);
            var sub = world.GetExistingSystemManaged<SubObjectHiddenSystem>(); var subEnabled = sub.Enabled;
            worldUndo.Add(() => sub.Enabled = subEnabled); sub.Enabled = false;
            var tools = world.GetExistingSystemManaged<ToolRaycastSystem>(); var flags = tools.raycastFlags;
            worldUndo.Add(() => tools.raycastFlags = flags); tools.raycastFlags |= RaycastFlags.DebugDisable;
            var gizmos = world.GetExistingSystemManaged<EditorGizmoSystem>(); var gizmoEnabled = gizmos.Enabled;
            worldUndo.Add(() => gizmos.Enabled = gizmoEnabled); gizmos.Enabled = false;
            var culling = camera.cullingMask; worldUndo.Add(() => camera.cullingMask = culling);
            int marker = LayerMask.NameToLayer("Marker"); if (marker >= 0) camera.cullingMask &= ~(1 << marker);
            foreach (var v in Object.FindObjectsOfType<CustomPassVolume>(true))
                foreach (var outline in v.customPasses.Where(x => x is OutlinesWorldUIPass || x?.name == "Outlines Pass"))
                {
                    bool enabled = outline.enabled; worldUndo.Add(() => outline.enabled = enabled); outline.enabled = false;
                }
            WithSettings(() => volume = (Volume)Stock("CreateThumbnailVolume"));
            var args = new object[] { null }; maskObject = (GameObject)Stock("CreateMaskPass", args);
            pass = (ThumbnailMaskPass)args[0]; pass.AllocateDepth(Size, Size);
            BeginView();
        }
        void BeginView()
        {
            WithSettings(() => { Stock("ApplyEnvironment", planet, climate, rendering, pose); Stock("ApplyCamera", cameras, pose, bounds, framing); });
            since = Time.frameCount;
        }
        void Visibility(bool hide)
        {
            if (hide) { em.AddComponent<Hidden>(entity); hidden = true; }
            else { em.RemoveComponent<Hidden>(entity); hidden = false; }
            em.AddComponent<BatchesUpdated>(entity);
        }
        void Render(out Texture2D rgb, out float[] depth, out int[] grid)
        {
            // Stock ScreenCaptureHelper restores defaults rather than previous UI/overlay/outline states.
            var ui = UIManager.defaultUISystem; bool uiEnabled = ui.enabled, overlay = rendering.hideOverlay;
            var active = RenderTexture.active; var target = camera.targetTexture; bool force = camera.forceIntoRenderTexture;
            var hd = camera.GetComponent<HDAdditionalCameraData>(); var aa = hd.antialiasing; bool dyn = hd.allowDynamicResolution;
            object[] args = { camera, pass, Size, null, null };
            try
            {
                // Stock only disables dynamic resolution when DLSS is also enabled. Keep the old
                // profile untouched; detail must render natively, not upscale into a 2048 destination.
                bool detail = request.preset == Request.Detail;
                if (detail) hd.allowDynamicResolution = false;
                Stock("Render", args); rgb = (Texture2D)args[3]; depth = (float[])args[4];
                var rendered = HDCamera.GetOrCreate(camera);
                grid = new[] { rendered.actualWidth, rendered.actualHeight };
                if (rgb == null || rgb.width != Size || rgb.height != Size || pass.depthTexture == null ||
                    pass.depthTexture.width != Size || pass.depthTexture.height != Size || depth == null || depth.Length != Size * Size ||
                    (detail && (grid[0] != Size || grid[1] != Size || hd.allowDynamicResolution)))
                {
                    if (rgb != null) Object.Destroy(rgb);
                    rgb = null;
                    throw new InvalidOperationException($"offscreen grid mismatch: HDRP {grid[0]}x{grid[1]}, expected {Size}x{Size}");
                }
            }
            finally
            {
                ui.enabled = uiEnabled; rendering.hideOverlay = overlay; camera.targetTexture = target; camera.forceIntoRenderTexture = force;
                RenderTexture.active = active; hd.antialiasing = aa; hd.allowDynamicResolution = dyn;
            }
        }
        void CheckState()
        {
            Require(camera == Camera.main && ReferenceEquals(cameras.activeCameraController, cameras.cinematicCameraController) &&
                    Mathf.Abs(Mathf.DeltaAngle(camera.transform.eulerAngles.y, TargetYaw)) < 1 &&
                    Mathf.Abs(Mathf.DeltaAngle(camera.transform.eulerAngles.x, Pitch)) < 1 && Mathf.Abs(camera.fieldOfView - Fov) < 1,
                    $"camera not settled: actual {camera.transform.eulerAngles}, FOV {camera.fieldOfView}; target {TargetYaw}/{Pitch}/{Fov}");
            Require(rendering.disableLodModels && planet.overrideSunDirection && planet.overrideTime && planet.overrideDate &&
                    Mathf.Abs(planet.time - 14.5f) < 0.01f && Mathf.Abs(planet.normalizedDateOverride - 0.5f) < 0.001f,
                    "thumbnail LOD/time/sun overrides not active");
            var expectedSun = Quaternion.Euler(-45, TargetYaw + 180 + 45, 0) * Vector3.forward;
            Require(Vector3.Distance(expectedSun, planet.sunDirectionOverride) < 0.01f, "sun direction differs from requested view");
            Require((float)climate.cloudiness == 0 && (float)climate.fog == 0 && (float)climate.precipitation == 0 &&
                    (float)climate.aurora == 0 && (float)climate.thunder == 0, "not clear thumbnail weather");
            var exp = HDCamera.GetOrCreate(camera).volumeStack.GetComponent<Exposure>();
            Require(exp.mode.value == ExposureMode.Fixed && Mathf.Abs(exp.fixedExposure.value - Ev) < 0.01f, "camera exposure not fixed at declared EV");
        }
        internal object Tick()
        {
            Subject(); var live = em.GetComponentData<TransformData>(entity);
            Require(math.distance(live.m_Position, pose.m_Position) < 0.01f && Quaternion.Angle(live.m_Rotation, pose.m_Rotation) < 0.1f,
                    "subject moved; static appearance only");
            Require(!Spike.isCapturing && !Spike.isPreviewingHiddenOwnedElements, "stock thumbnail capture/preview started");
            if (Time.frameCount - since < (hidden ? Refine : Settle) || batches.loadingRemaining != 0) return null;
            CheckState();
            if (!hidden)
            {
                visibleEye = camera.transform.position; visibleRotation = camera.transform.rotation;
                Render(out color, out visibleDepth, out visibleGrid); frameWith = Time.frameCount;
                Visibility(true); since = frameWith; return null;
            }
            Require(Vector3.Distance(visibleEye, camera.transform.position) < 0.01f && Quaternion.Angle(visibleRotation, camera.transform.rotation) < 0.1f,
                    "camera moved between visible and absent depth passes");
            Render(out var discarded, out var absentDepth, out var absentGrid); Object.Destroy(discarded); Visibility(false);
            float distance = (float)framing.GetType().GetField("distance").GetValue(framing);
            float radius = math.length(bounds.max - bounds.min) * 0.5f;
            WithSettings(() => mask = (Texture2D)Stock("BuildMask", visibleDepth, absentDepth, Size, distance - radius, distance + radius));
            var result = SavePair(distance, absentGrid);
            Object.Destroy(color); color = null; Object.Destroy(mask); mask = null; visibleDepth = null;
            if (++view < Ids.Length) BeginView();
            return result;
        }
        static string Digest(byte[] b) { using (var sha = SHA256.Create()) return BitConverter.ToString(sha.ComputeHash(b)).Replace("-", "").ToLowerInvariant(); }
        object SavePair(float distance, int[] absentGrid)
        {
            // Same pixel grid; NOT stock Compose (which crops/scales independently from its debug mask).
            Require(mask != null && mask.width == Size && mask.height == Size, "wrong matte grid");
            var pixels = color.GetPixels32(); var matte = mask.GetPixels32(); int count = 0;
            var palette = new HashSet<int>(); int x0 = Size, y0 = Size, x1 = -1, y1 = -1;
            for (int i = 0; i < pixels.Length; i++)
            {
                if (matte[i].a == 0) { pixels[i] = new Color32(0, 0, 0, 0); continue; }
                int x = i % Size, y = i / Size; x0 = Math.Min(x0, x); y0 = Math.Min(y0, y); x1 = Math.Max(x1, x); y1 = Math.Max(y1, y);
                var c = pixels[i]; c.a = 255; pixels[i] = c; count++; palette.Add(c.r << 16 | c.g << 8 | c.b);
            }
            Require(count >= 128 * (Size / 512) * (Size / 512) && count <= Size * Size * 0.8 && x0 > 0 && y0 > 0 && x1 < Size - 1 && y1 < Size - 1,
                    $"empty/tiny/edge-clipped/whole-frame depth mask: {count} pixels, ({x0},{y0})..({x1},{y1})");
            Require(palette.Count >= 16, "foreground lacks visible colour detail");
            color.SetPixels32(pixels); color.Apply(); byte[] png = color.EncodeToPNG(), m = mask.EncodeToPNG();
            string id = Ids[view], image = id + ".png", maskFile = id + "-mask.png", imageSha256 = Digest(png);
            Require(imageSha256 != firstImage, "duplicate opposite-view image"); firstImage = imageSha256;
            WriteNew(dir, image, png); WriteNew(dir, maskFile, m);
            var angles = camera.transform.eulerAngles; var sun = planet.sunDirectionOverride;
            var exp = HDCamera.GetOrCreate(camera).volumeStack.GetComponent<Exposure>();
            return new { id, image, mask = maskFile, imageSha256, maskSha256 = Digest(m), imageBytes = png.Length, maskBytes = m.Length,
                width = color.width, height = color.height, hdrpGridWith = visibleGrid, hdrpGridWithout = absentGrid,
                maskPixels = count, foregroundColors = palette.Count,
                yawOffset = Yaw, subjectYaw = ((Quaternion)pose.m_Rotation).eulerAngles.y, cameraYaw = angles.y, cameraPitch = angles.x,
                cameraPosition = new[] { visibleEye.x, visibleEye.y, visibleEye.z }, fov = camera.fieldOfView, distance, disableLodModels = rendering.disableLodModels,
                lod = "stock single-LOD branch; numerical drawn mesh LOD not measured", timeOfDay = planet.time,
                dayOfYear = planet.normalizedDateOverride, fixedExposure = exp.fixedExposure.value, sunDirection = new[] { sun.x, sun.y, sun.z },
                cloudiness = (float)climate.cloudiness, fog = (float)climate.fog, precipitation = (float)climate.precipitation,
                entityPosition = new[] { pose.m_Position.x, pose.m_Position.y, pose.m_Position.z }, frameWith, frameWithout = Time.frameCount };
        }
        internal void Restore(bool sameWorld)
        {
            var errors = new List<string>();
            void Try(Action a) { try { a(); } catch (Exception e) { errors.Add(e.GetBaseException().Message); } }
            if (sameWorld && hidden && em.Exists(entity)) Try(() => Visibility(false));
            if (color != null) Try(() => Object.Destroy(color));
            if (mask != null) Try(() => Object.Destroy(mask));
            if (maskObject != null) Try(() => Object.Destroy(maskObject));
            if (volume != null) Try(() => VolumeHelper.DestroyVolume(volume));
            for (int i = worldUndo.Count - 1; i >= 0; --i)
                if (sameWorld) Try(worldUndo[i]);
            worldUndo.Clear();
            Require(errors.Count == 0, string.Join("; ", errors));
        }
    }
}
