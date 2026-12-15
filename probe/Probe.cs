using System.Threading.Tasks;
using Colossal.Logging;
using Game.AssetPipeline;
using Colossal.AssetPipeline;
using Game.Prefabs;
using Game.UI.Editor;
using Unity.Entities;

public static class Probe
{
    public static async Task<AssetImportPanel.PrefabFactory> Run(string root, string dir, ILog log)
    {
        World world = World.DefaultGameObjectInjectionWorld;
        return await AssetImportPanel.ImportAssets(root, dir, null,
            AssetImportPanel.Preset.None, null, world, log);
    }

    public static async Task<Unity.Entities.World> RunPipeline(string root, string[] rel)
    {
        AssetImportPipeline.targetDatabase = Colossal.IO.AssetDatabase.AssetDatabase.user;
        var factory = new AssetImportPanel.PrefabFactory();
        await AssetImportPipeline.ImportPath(root, rel, ImportMode.All, false, null, factory);
        return World.DefaultGameObjectInjectionWorld;
    }

    public static async Task<AssetImportPanel.Preset> RunPackage()
    {
        var collector = new DependencyCollector();
        var pkg = await PackageHelper.CreatePackage(collector);
        return AssetImportPanel.Preset.ExistingPrefab;
    }
}
