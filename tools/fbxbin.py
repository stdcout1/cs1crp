"""Minimal binary-FBX (7.x) reader: enough to audit what CS2's importer will see.

Why it exists: Blender's FBX importer re-applies axis conversion and node
transforms, so re-importing an export into Blender cannot show the raw numbers
CS2 reads (cm-baked vertices, Y-up, which end is +Z, whether a Skin deformer
with clusters exists). This reads the file itself.

    from fbxbin import FbxFile
    f = FbxFile.load(path)
    f.mesh_bounds()        # raw vertex AABB of every Geometry (file units)
    f.bones()              # LimbNode model names
    f.skin_clusters()      # [(cluster bone name, n indexes)]
"""
from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass, field


@dataclass
class Node:
    name: str
    props: list
    children: list = field(default_factory=list)

    def find(self, name):
        return [c for c in self.children if c.name == name]

    def first(self, name):
        for c in self.children:
            if c.name == name:
                return c
        return None


_ARR = {b"f": ("f", 4), b"d": ("d", 8), b"l": ("q", 8), b"i": ("i", 4), b"b": ("?", 1)}


def _read_prop(data, o):
    t = data[o:o + 1]; o += 1
    if t == b"Y": return struct.unpack_from("<h", data, o)[0], o + 2
    if t == b"C": return bool(data[o]), o + 1
    if t == b"I": return struct.unpack_from("<i", data, o)[0], o + 4
    if t == b"F": return struct.unpack_from("<f", data, o)[0], o + 4
    if t == b"D": return struct.unpack_from("<d", data, o)[0], o + 8
    if t == b"L": return struct.unpack_from("<q", data, o)[0], o + 8
    if t in (b"S", b"R"):
        n = struct.unpack_from("<I", data, o)[0]; o += 4
        raw = data[o:o + n]
        return (raw.decode("utf-8", "replace") if t == b"S" else raw), o + n
    if t.lower() in _ARR:
        fmt, size = _ARR[t.lower()]
        count, enc, clen = struct.unpack_from("<III", data, o); o += 12
        raw = data[o:o + clen]; o += clen
        if enc == 1:
            raw = zlib.decompress(raw)
        return list(struct.unpack(f"<{count}{fmt}", raw[:count * size])), o
    raise ValueError(f"unknown FBX property type {t!r} at {o - 1}")


def _read_node(data, o, wide):
    if wide:
        end, nprops, _plen = struct.unpack_from("<QQQ", data, o); o += 24
    else:
        end, nprops, _plen = struct.unpack_from("<III", data, o); o += 12
    nlen = data[o]; o += 1
    if end == 0:
        return None, o
    name = data[o:o + nlen].decode("ascii", "replace"); o += nlen
    props = []
    for _ in range(nprops):
        v, o = _read_prop(data, o)
        props.append(v)
    node = Node(name, props)
    sentinel = 25 if wide else 13
    while o < end - sentinel or (o < end and data[o:o + sentinel] != b"\0" * sentinel):
        child, o = _read_node(data, o, wide)
        if child is None:
            break
        node.children.append(child)
    return node, end


class FbxFile:
    def __init__(self, roots, version):
        self.roots = roots
        self.version = version

    @classmethod
    def load(cls, path):
        data = open(path, "rb").read()
        if not data.startswith(b"Kaydara FBX Binary  \x00"):
            raise ValueError(f"{path}: not a binary FBX")
        version = struct.unpack_from("<I", data, 23)[0]
        wide = version >= 7500
        o, roots = 27, []
        while o < len(data):
            node, o = _read_node(data, o, wide)
            if node is None:
                break
            roots.append(node)
        return cls(roots, version)

    def section(self, name):
        for r in self.roots:
            if r.name == name:
                return r
        return None

    def objects(self, kind=None):
        objs = self.section("Objects")
        return [c for c in (objs.children if objs else []) if kind is None or c.name == kind]

    @staticmethod
    def obj_name(node):
        return node.props[1].split("\x00")[0] if len(node.props) > 1 else ""

    def global_setting(self, key):
        gs = self.section("GlobalSettings")
        p70 = gs.first("Properties70") if gs else None
        for p in (p70.children if p70 else []):
            if p.props and p.props[0] == key:
                return p.props[-1]
        return None

    def geometries(self):
        return [g for g in self.objects("Geometry") if len(g.props) > 2 and g.props[2] == "Mesh"]

    def mesh_bounds(self):
        """Raw vertex AABB over every mesh Geometry, in file units (no node transform)."""
        lo = [float("inf")] * 3; hi = [float("-inf")] * 3
        for g in self.geometries():
            v = g.first("Vertices").props[0]
            for i in range(0, len(v), 3):
                for k in range(3):
                    lo[k] = min(lo[k], v[i + k]); hi[k] = max(hi[k], v[i + k])
        return lo, hi

    def models(self, kind=None):
        return [m for m in self.objects("Model") if kind is None or (len(m.props) > 2 and m.props[2] == kind)]

    def model_transform(self, model):
        out = {}
        p70 = model.first("Properties70")
        for p in (p70.children if p70 else []):
            if p.props and p.props[0] in ("Lcl Translation", "Lcl Rotation", "Lcl Scaling",
                                          "PreRotation", "PostRotation"):
                out[p.props[0]] = tuple(p.props[-3:])
        return out

    def bones(self):
        return [self.obj_name(m) for m in self.models("LimbNode")]

    def deformers(self, kind):
        return [d for d in self.objects("Deformer") if len(d.props) > 2 and d.props[2] == kind]

    def skin_clusters(self):
        """[(cluster name, vertex-index count, weights all 1.0?)] for every Cluster."""
        out = []
        for c in self.deformers("Cluster"):
            idx = c.first("Indexes"); w = c.first("Weights")
            n = len(idx.props[0]) if idx else 0
            rigid = all(abs(x - 1.0) < 1e-6 for x in (w.props[0] if w else []))
            out.append((self.obj_name(c), n, rigid))
        return out

    def connections(self):
        con = self.section("Connections")
        return [tuple(c.props) for c in (con.children if con else [])]

    def id_names(self):
        return {o.props[0]: (o.name, self.obj_name(o)) for o in self.objects()}

    def cluster_bones(self):
        """cluster name -> bone (LimbNode) name, resolved through Connections."""
        ids = self.id_names(); out = {}
        for c in self.connections():
            if len(c) >= 3 and c[0] == "OO":
                child, parent = ids.get(c[1]), ids.get(c[2])
                if child and parent and child[0] == "Model" and parent[0] == "Deformer":
                    out[parent[1]] = child[1]
        return out

    def vertices(self):
        out = []
        for g in self.geometries():
            v = g.first("Vertices").props[0]
            out.extend(tuple(v[i:i + 3]) for i in range(0, len(v), 3))
        return out

    def cluster_vertex_sets(self):
        """bone name -> set of vertex indexes, through cluster->bone connections."""
        cb = self.cluster_bones(); out = {}
        for c in self.deformers("Cluster"):
            idx = c.first("Indexes")
            out[cb.get(self.obj_name(c), self.obj_name(c))] = set(idx.props[0]) if idx else set()
        return out

    def corner_arrays(self, geometry=0):
        """De-indexed per-corner mesh arrays for one Geometry, in file space.

        Every corner of every polygon gets its own entry, so `uvs[i]` and
        `verts[i]` describe the same corner and a caller never has to resolve
        IndexToDirect mapping itself. That is exactly the form a UV audit wants:
        `tools/uvaudit.py` reads these arrays, solves each triangle's UV basis and
        measures its handedness.

        Returns {"verts": [(x,y,z)], "uvs": [(u,v)], "normals": [(x,y,z)],
                 "tris": [(i,j,k)], "polygons": [[i,j,k,...]]} where the first
        four are per-corner and `tris`/`polygons` hold corner indexes.

        Raises ValueError if the layers are not the ByPolygonVertex/IndexToDirect
        shape Blender writes -- callers should hear about a surprise, not guess.
        """
        g = self.geometries()[geometry]
        V = g.first("Vertices").props[0]
        P = g.first("PolygonVertexIndex").props[0]
        n_corners = len(P)

        def layer(name):
            node = g.first(name)
            if node is None:
                return None, None
            if (_field(node, "MappingInformationType") or "") != "ByPolygonVertex":
                return None, None
            data = node.first({"LayerElementUV": "UV", "LayerElementNormal": "Normals"}[name])
            ref = _field(node, "ReferenceInformationType") or ""
            if data is None or ref != "IndexToDirect":
                return None, None
            idx = node.first("UVIndex" if name == "LayerElementUV" else "NormalsIndex")
            if idx is None:
                return None, None
            return list(data.props[0]), list(idx.props[0])

        uv_flat, uv_idx = layer("LayerElementUV")
        n_flat, n_idx = layer("LayerElementNormal")
        if uv_flat is None:
            raise ValueError("geometry has no ByPolygonVertex/IndexToDirect UV layer")
        if len(uv_idx) != n_corners:
            raise ValueError(f"UVIndex has {len(uv_idx)} entries for {n_corners} corners")
        if n_flat is None or len(n_idx) != n_corners:
            raise ValueError("geometry has no matching per-corner normal layer")

        verts, uvs, normals = [], [], []
        for c in range(n_corners):
            vi = P[c] if P[c] >= 0 else ~P[c]
            verts.append((V[3 * vi], V[3 * vi + 1], V[3 * vi + 2]))
            u = uv_idx[c]
            uvs.append((uv_flat[2 * u], uv_flat[2 * u + 1]))
            n = n_idx[c]
            normals.append((n_flat[3 * n], n_flat[3 * n + 1], n_flat[3 * n + 2]))

        polygons, start = [], 0
        for c in range(n_corners):
            if P[c] < 0:
                polygons.append(list(range(start, c + 1)))
                start = c + 1
        tris = []
        for poly in polygons:
            for k in range(1, len(poly) - 1):          # fan triangulation
                tris.append((poly[0], poly[k], poly[k + 1]))
        return {"verts": verts, "uvs": uvs, "normals": normals,
                "tris": tris, "polygons": polygons}


def _field(node, name):
    child = node.first(name)
    return child.props[0] if child is not None and child.props else None
