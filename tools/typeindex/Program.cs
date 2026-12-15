// Dumps the CS1 type metadata that the .crp body format depends on.
//
// The .crp payload is reflection-driven. For every serializable field the writer
// emits a header naming the field's runtime type, then writes the value according
// to these rules (ColossalFramework.Packaging.PackageSerializer, decompiled):
//
//   Serialize(package, obj, writer):
//       fields = GetFields(Instance|Public|NonPublic) | where IsSerializable(field)
//       write(fields.Count()); for each: AssetSerializer.SerializeHeader(name,value)
//                                        then the value (or nothing if null)
//
//   SerializeSingleObject(package, name, type, value, writer):
//       type is ScriptableObject        -> Asset checksum string
//       type is GameObject              -> Asset checksum string
//       PackageSerializer.IsUnityType() -> inline bytes (PackageWriter.WriteUnityType)
//       otherwise                       -> NOTHING, and it logs
//                                          "Unsupported type for serialization: [X] name"
//
//   IsUnityType(t) is: t.IsEnum, or t is one of bool/byte/int/uint/long/ulong/
//   float/string, their arrays, DateTime, Package.Asset, GameObject, Vector2/3/4,
//   Color, Color32, Texture2D, Matrix4x4, Quaternion, and arrays of those.
//
//   IsSerializable(FieldInfo f) is: (not f.IsNotSerialized) and
//   (f.IsPublic or [SerializeField]) and  -- IsUnitySerialized
//   IsSerializable(f.FieldType), where IsSerializable(Type) recurses through
//   arrays and otherwise returns IsUnityType(t) || t.IsSerializable.
//
// So a field's on-disk value is one of: an enum's underlying width, a known Unity
// layout, a checksum string, or ZERO bytes for a [Serializable] data class that
// the serializer refuses. The stream itself cannot tell the last case from a
// missing value, which is exactly why this index is needed: without it a reader
// meets `ItemClass` and cannot know whether 0 or 4 bytes follow.
//
// Reads IL metadata only (Mono.Cecil). Nothing from the game is loaded or run.
//
//   typeindex <managed-dir> <output.json>

using System.Text.Json;
using Mono.Cecil;

if (args.Length < 2)
{
    Console.Error.WriteLine("usage: typeindex <managed-dir> <output.json>");
    return 2;
}

var managedDir = Path.GetFullPath(args[0]);
var outputPath = Path.GetFullPath(args[1]);

// PackageSerializer.IsUnityType, exactly (nested types written with '+').
var unityTypes = new HashSet<string>(StringComparer.Ordinal)
{
    "System.Boolean", "System.Byte", "System.Int32", "System.UInt32",
    "System.Int64", "System.UInt64", "System.Single", "System.String",
    "System.Boolean[]", "System.Byte[]", "System.Int32[]", "System.Single[]",
    "System.String[]",
    "System.DateTime",
    "ColossalFramework.Packaging.Package+Asset",
    "UnityEngine.GameObject",
    "UnityEngine.Vector2", "UnityEngine.Vector3", "UnityEngine.Vector4",
    "UnityEngine.Color", "UnityEngine.Color32", "UnityEngine.Texture2D",
    "UnityEngine.Matrix4x4", "UnityEngine.Quaternion",
    "UnityEngine.Vector2[]", "UnityEngine.Vector3[]", "UnityEngine.Vector4[]",
    "UnityEngine.Color[]", "UnityEngine.Matrix4x4[]", "UnityEngine.Quaternion[]",
};

var resolver = new DefaultAssemblyResolver();
resolver.AddSearchDirectory(managedDir);

var modules = new List<ModuleDefinition>();
var assembliesLoaded = new List<string>();
var warnings = new List<string>();

foreach (var file in Directory.GetFiles(managedDir, "*.dll")
             .Concat(Directory.GetFiles(managedDir, "*.exe"))
             .OrderBy(f => f, StringComparer.OrdinalIgnoreCase))
{
    try
    {
        var m = ModuleDefinition.ReadModule(file, new ReaderParameters
        {
            AssemblyResolver = resolver,
            InMemory = true,
            ReadSymbols = false,
            ReadingMode = ReadingMode.Deferred,
        });
        modules.Add(m);
        assembliesLoaded.Add(m.Assembly.Name.Name);
    }
    catch (Exception e)
    {
        warnings.Add($"open {Path.GetFileName(file)}: {e.GetType().Name}");
    }
}

// ---- pass 1: every type definition, flattened ------------------------------
var defs = new Dictionary<string, TypeDefinition>(StringComparer.Ordinal);
foreach (var m in modules)
{
    foreach (var t in m.GetTypes())
    {
        var key = Normalize(t.FullName);
        defs.TryAdd(key, t);
    }
}

// ---- the results -----------------------------------------------------------
var types = new Dictionary<string, object?>(StringComparer.Ordinal);

foreach (var (key, t) in defs)
{
    try
    {
        if (t.IsEnum)
        {
            types[key] = new
            {
                kind = "enum",
                @enum = new
                {
                    underlying = EnumWidth(t),
                    values = t.Fields.Where(f => f.IsLiteral).Select(f => f.Name).ToArray(),
                },
            };
            continue;
        }
        if (t.IsInterface) continue;

        var isUnityObject = InheritsUnityObject(t, defs);

        var serialized = new List<object>();
        foreach (var f in t.Fields)
        {
            if (f.IsStatic) continue;
            if (!IsSerializableField(f, defs)) continue;

            var (category, detail) = ClassifyValue(f.FieldType, defs);
            serialized.Add(new
            {
                name = f.Name,
                type = Normalize(f.FieldType.FullName),
                value = category,
                detail,
                array = f.FieldType is ArrayType,
            });
        }

        types[key] = new
        {
            kind = "class",
            unityObject = isUnityObject,
            serializable = HasSerializableAttribute(t),
            fields = serialized.ToArray(),
        };
    }
    catch (Exception e)
    {
        warnings.Add($"describe {key}: {e.GetType().Name}: {e.Message}");
    }
}

File.WriteAllText(outputPath, JsonSerializer.Serialize(new
{
    source = managedDir,
    generatedUtc = DateTime.UtcNow.ToString("O"),
    assemblies = assembliesLoaded,
    warningCount = warnings.Count,
    warnings = warnings.Take(200).ToArray(),
    types,
}, new JsonSerializerOptions { WriteIndented = false }));

Console.WriteLine(
    $"wrote {types.Count} types from {assembliesLoaded.Count} assemblies -> {outputPath}");
Console.WriteLine($"warnings: {warnings.Count}");
foreach (var w in warnings.Take(10)) Console.WriteLine("  " + w);
return 0;

// ---------------------------------------------------------------------------
// helpers
// ---------------------------------------------------------------------------

string Normalize(string name) => name.Replace('/', '+');

string? SafeBase(TypeReference? b) => b is null ? null : Normalize(b.FullName);

bool InheritsUnityObject(TypeDefinition t, Dictionary<string, TypeDefinition> defs)
{
    var seen = new HashSet<string>(StringComparer.Ordinal);
    for (var b = t.BaseType; b is not null;)
    {
        var bn = Normalize(b.FullName);
        if (bn is "UnityEngine.Object" or "UnityEngine.ScriptableObject"
            or "UnityEngine.MonoBehaviour" or "UnityEngine.Component"
            or "UnityEngine.Behaviour")
            return true;
        if (!seen.Add(bn)) break;
        b = defs.TryGetValue(bn, out var d) ? d.BaseType : null;
    }
    return false;
}

bool HasSerializableAttribute(TypeDefinition t) =>
    t.CustomAttributes.Any(a => a.AttributeType.Name == "SerializableAttribute");

bool HasSerializeFieldAttribute(FieldDefinition f) =>
    f.CustomAttributes.Any(a => a.AttributeType.Name is "SerializeField" or "SerializeReference");

bool IsNotSerialized(FieldDefinition f) =>
    f.CustomAttributes.Any(a => a.AttributeType.Name == "NonSerializedAttribute");

// PackageSerializer.IsSerializable(Type)
bool IsSerializableType(TypeReference t, Dictionary<string, TypeDefinition> defs)
{
    if (t is ArrayType arr) return IsSerializableType(arr.ElementType, defs);
    if (IsUnityType(t, defs)) return true;
    var n = Normalize(t.FullName);
    return defs.TryGetValue(n, out var d) && HasSerializableAttribute(d);
}

// PackageSerializer.IsUnityType(Type)
bool IsUnityType(TypeReference t, Dictionary<string, TypeDefinition> defs)
{
    var n = Normalize(t.FullName);
    if (defs.TryGetValue(n, out var d) && d.IsEnum) return true;
    return unityTypes.Contains(n);
}

// PackageSerializer.IsSerializable(FieldInfo)
bool IsSerializableField(FieldDefinition f, Dictionary<string, TypeDefinition> defs)
{
    if (IsNotSerialized(f)) return false;
    if (!f.IsPublic && !HasSerializeFieldAttribute(f)) return false;
    if (f.FieldType is ArrayType arr)
        return IsSerializableType(arr.ElementType, defs);
    return IsSerializableType(f.FieldType, defs);
}

// What SerializeSingleObject does with a value of this type.
(string category, string? detail) ClassifyValue(
    TypeReference t, Dictionary<string, TypeDefinition> defs)
{
    var n = Normalize(t.FullName);

    if (t is ArrayType arr)
    {
        var elem = arr.ElementType;
        var (elemCat, elemDetail) = ClassifyValue(elem, defs);
        return ($"array:{elemCat}", elemDetail);
    }

    if (defs.TryGetValue(n, out var d))
    {
        if (d.IsEnum) return ("enum", EnumWidth(d));
        if (InheritsUnityObject(d, defs)) return ("assetref", null);
    }

    if (n is "UnityEngine.GameObject" or "UnityEngine.Texture2D") return ("inline", n);
    if (n == "ColossalFramework.Packaging.Package+Asset") return ("inline", "AssetChecksum");

    if (unityTypes.Contains(n)) return ("inline", n);

    // ScriptableObject / GameObject types that live in an assembly we did not load
    // (UnityEngine.dll is normally loaded, but be defensive rather than wrong).
    if (n.StartsWith("UnityEngine.") && !defs.ContainsKey(n))
    {
        warnings.Add($"unresolved UnityEngine type {n}");
        return ("unknown", n);
    }

    // [Serializable] data class the serializer silently drops
    return ("none", n);
}

string EnumWidth(TypeDefinition d) =>
    EnumUnderlying(d) switch
    {
        "System.Byte" => "U8",
        "System.SByte" => "I8",
        "System.Int16" => "I16",
        "System.UInt16" => "U16",
        "System.Int32" => "I32",
        "System.UInt32" => "U32",
        "System.Int64" => "I64",
        "System.UInt64" => "U64",
        var other => "?" + other,
    };

// Cecil has no GetEnumUnderlyingType on TypeDefinition: the layout is the type of
// the compiler-generated `value__` instance field.
string EnumUnderlying(TypeDefinition d)
{
    var valueField = d.Fields.FirstOrDefault(f => f.Name == "value__");
    if (valueField is null) return "System.Int32";
    return Normalize(valueField.FieldType.FullName);
}
