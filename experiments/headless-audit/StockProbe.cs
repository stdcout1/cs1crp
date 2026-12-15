// Retail libraries, no Player/World/UI/bridge. One controlled fixture, not a replacement importer.
using System.Diagnostics;
using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;
using System.Runtime.Loader;
using System.Security.Cryptography;
using System.Text.Json;
using Colossal.AssetPipeline.Importers;
using Colossal.AssetPipeline.Native;
using Mono.Options;
using UnityEngine.Rendering;

internal static class StockProbe
{
    static readonly string[] Names = ["GOMP36PH", "GOMP36PH_LOD1", "GOMP36PH_LOD2"];
    static string Hash(byte[] bytes) => Convert.ToHexStringLower(SHA256.HashData(bytes));

    public static int Main(string[] args)
    {
        if (args.Length is < 2 or > 3 || !OperatingSystem.IsWindows() || !Environment.Is64BitProcess) {
            Console.Error.WriteLine("Windows x64: StockProbe <installed Cities2_Data/Managed> <ProjectFiles/GOMP36PH> [request-uuid]");
            return 2;
        }
        try {
            var managed = Path.GetFullPath(args[0]);
            var plugin = Path.GetFullPath(Path.Combine(managed, "../Plugins/x86_64/PipelinePlugin.dll"));
            var libs = new Dictionary<string, string>();
            foreach (var file in new[] { "Game.dll", "Colossal.Core.dll", "Colossal.AssetPipeline.dll", "Colossal.AssetPipeline.Native.dll" })
                libs[file] = Hash(File.ReadAllBytes(Path.Combine(managed, file)));
            libs["PipelinePlugin.dll"] = Hash(File.ReadAllBytes(plugin));
            // Version-lock this experiment: undocumented native ABI + parser callbacks below.
            if (libs["Game.dll"] != "7e90cbafeccca140f70e91fd7f57c5c4bda5c1a7797187eb01bc05f6593b2760" ||
                libs["PipelinePlugin.dll"] != "a5393b364aeacff6d34f596e02fe230801846ae5c984177d4d16a86ed51e1a84" ||
                libs["Colossal.Core.dll"] != "566f5dfdf0f99c670c40e1db3c303074fa080c49116d26e7134ca084b79f35ba" ||
                libs["Colossal.AssetPipeline.Native.dll"] != "9a4c7d93d12faec5e2f2fc45d5ede0aeed0d58c4b8e7b07238ce3188476fae77" ||
                libs["Colossal.AssetPipeline.dll"] != "2e7ed9ffc6ecdfd41144880e79e0c3d2d7744aa96a80d88331371672eca61a36")
                throw new InvalidDataException("Untested assembly/plugin build; compare signatures and re-pin intentionally.");
            AssemblyLoadContext.Default.Resolving += (context, name) => {
                // Only resolve stock dependencies of this narrowly scoped probe, never Game.dll or a code mod.
                if (!(name.Name?.StartsWith("Colossal.") == true || name.Name?.StartsWith("Unity") == true)) return null;
                string f = Path.Combine(managed, name.Name + ".dll");
                return File.Exists(f) ? context.LoadFromAssemblyPath(f) : null;
            };
            return Run(Path.GetFullPath(args[1]), plugin, libs, args.Length == 3 ? Guid.Parse(args[2]) : Guid.NewGuid());
        } catch (Exception e) {
            Console.Error.WriteLine(e);
            return 1;
        }
    }

    // JIT only after installing the resolving callback in Main.
    [MethodImpl(MethodImplOptions.NoInlining)]
    static int Run(string assetDir, string plugin, Dictionary<string, string> libs, Guid requestId)
    {
        var handle = NativeLibrary.Load(plugin);  // one process-lifetime handle
        NativeLibrary.SetDllImportResolver(typeof(NativeModelImport).Assembly,
            (name, _, _) => name == "PipelinePlugin" ? handle : IntPtr.Zero);
        var rows = new List<object>();
        foreach (var name in Names) {
            var bytes = File.ReadAllBytes(Path.Combine(assetDir, name + ".fbx"));
            var watch = Stopwatch.StartNew();
            var summary = Decode(bytes);
            watch.Stop();
            rows.Add(new { file = name + ".fbx", sourceSHA256 = Hash(bytes), bytes = bytes.Length,
                           decodeMilliseconds = watch.Elapsed.TotalMilliseconds, meshes = summary });
        }

        var cases = new[] {
            (new[] { "--disableModding", "--disableCodeModding-" }, new[] { true, false, false }),
            (new[] { "--disableModding" }, new[] { true, true, false }),
            (new[] { "--disableCodeModding-", "--disableModding" }, new[] { true, true, false }),
            (new[] { "--disableModding", "--disableCodeModding=false" }, new[] { true, true, false }),
            (new[] { "--disablePdxSdk" }, new[] { false, false, true })
        };
        var options = new List<object>();
        foreach (var (argv, expected) in cases) {
            // Real OptionSet, callbacks corresponding to GameManager.ParseOptions only (not executed here).
            bool mods = false, code = false, sdk = false;
            var parser = new OptionSet()
                .Add("disableModding", (string v) => mods = code = v != null)
                .Add("disableCodeModding", (string v) => code = v != null)
                .Add("disablePdxSdk", (string v) => sdk = v != null);
            if (parser.Parse(argv).Count != 0 || !new[] { mods, code, sdk }.SequenceEqual(expected))
                throw new InvalidDataException("Unexpected flags: " + string.Join(' ', argv));
            options.Add(new { argv, disableModding = mods, disableCodeModding = code, disablePDXSDK = sdk });
        }
        // Process-local observation, not a claim about every process on the workstation.
        using var me = Process.GetCurrentProcess();
        string[] watchList = ["UnityPlayer.dll", "d3d11.dll", "d3d12.dll", "dxgi.dll", "vulkan-1.dll", "opengl32.dll"];
        var loaded = me.Modules.Cast<ProcessModule>().Select(m => m.ModuleName).ToHashSet(StringComparer.OrdinalIgnoreCase);
        var graphicsModulesAtSample = watchList.Where(loaded.Contains).ToArray();
        var gameAssemblyLoaded = AppDomain.CurrentDomain.GetAssemblies().Any(a => a.GetName().Name == "Game");
        if (!loaded.Contains("PipelinePlugin.dll") || gameAssemblyLoaded || graphicsModulesAtSample.Length != 0)
            throw new InvalidOperationException("Not the expected isolated codec process.");
        var runtime = new { host = RuntimeInformation.FrameworkDescription, pluginLoaded = true, gameAssemblyLoaded,
                            watchedModules = watchList, graphicsModulesAtSample };
        Console.WriteLine(JsonSerializer.Serialize(new { tier = "retail-native-fbx-decode-only", requestId, libs, runtime, rows, options },
            new JsonSerializerOptions { WriteIndented = true }));
        return 0;
    }

    static List<object> Decode(byte[] bytes)
    {
        if (bytes.Length == 0) throw new InvalidDataException("Empty model (FBXImporter.Import also rejects it).");
        // The managed importer's real defaults; fields passed to LoadFromMemory as in FBXImporter.Import.
        var d = FBXImporter.ImportSettings.GetDefault();
        var settings = new NativeModelImport.ImportSettings { Scale = d.scale, CalculateTangents = d.calculateTangents,
            OptimizeForGpu = d.optimizeForGPU, VertexColorsSRGB = false, CharacterImport = d.characterImport,
            AnimSampleRate = d.animationSampleRate };
        var pin = GCHandle.Alloc(bytes, GCHandleType.Pinned);
        IntPtr scene = IntPtr.Zero;
        try {
            scene = NativeModelImport.LoadFromMemory(pin.AddrOfPinnedObject(), bytes.LongLength, ref settings);
            if (scene == IntPtr.Zero) throw new InvalidDataException("Stock loader returned no scene.");
            var error = Marshal.PtrToStringAnsi(NativeModelImport.GetErrorMessage(scene));
            if (!string.IsNullOrWhiteSpace(error)) throw new InvalidDataException("Stock FBX: " + error);
            var count = NativeModelImport.GetMeshCount(scene);
            if (count != 1) throw new InvalidDataException($"GO fixture needs exactly 1 mesh, got {count}.");
            var meshes = new List<object>();
            for (int i = 0; i < count; ++i) {
                var mesh = NativeModelImport.GetMeshPtr(scene, i);
                NativeModelImport.GetMeshDesc(mesh, out var desc);
                if (desc.vertexCount <= 0 || desc.indexCount <= 0 || desc.indexCount % 3 != 0 || desc.boneCount <= 0)
                    throw new InvalidDataException("Empty geometry or rig.");
                var bones = Enumerable.Range(0, desc.boneCount).Select(b => Marshal.PtrToStringAnsi(NativeModelImport.GetMeshBoneName(mesh, b))).ToArray();
                // Same index-referenced float3 position range as FBXImporter.ImportMesh (one submesh here).
                if (desc.subMeshCount != 1 || desc.attributesCount <= 0)
                    throw new InvalidDataException("Expected one submesh with vertex attributes.");
                NativeModelImport.GetMeshSubMesh(mesh, 0, out var part);
                NativeModelImport.GetMeshVertexAttribute(mesh, 0, out var positions);
                if (part.indexStart != 0 || part.indexCount != desc.indexCount || positions.data == IntPtr.Zero ||
                    positions.attribute != VertexAttribute.Position || positions.format != VertexAttributeFormat.Float32 || positions.dimension != 3)
                    throw new InvalidDataException("Expected one full-range submesh with float3 positions.");
                var indices = new int[desc.indexCount];
                var coords = new float[checked(desc.vertexCount * 3)];
                Marshal.Copy(NativeModelImport.GetMeshIndexBufferPtr(mesh), indices, 0, indices.Length);
                Marshal.Copy(positions.data, coords, 0, coords.Length);
                float[] min = [float.MaxValue, float.MaxValue, float.MaxValue], max = [-float.MaxValue, -float.MaxValue, -float.MaxValue];
                foreach (var v in indices) {
                    if ((uint)v >= desc.vertexCount) throw new InvalidDataException("Index outside vertex array.");
                    for (int axis = 0; axis < 3; ++axis) {
                        float value = coords[v * 3 + axis];
                        min[axis] = Math.Min(value, min[axis]); max[axis] = Math.Max(value, max[axis]);
                    }
                }
                meshes.Add(new { name = desc.Name, desc.vertexCount, desc.indexCount, desc.subMeshCount,
                                 triangles = desc.indexCount / 3, bones, min, max });
            }
            return meshes;
        } finally {
            if (scene != IntPtr.Zero) NativeModelImport.Free(scene);
            pin.Free();
        }
    }
}
