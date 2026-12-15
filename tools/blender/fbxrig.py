"""Shared FBX-writing pieces of the train rig tools (imported by rig_train.py and collapse_lod.py).

Everything is in FBX *file* space: centimetres, Y up, +Z = the train's front. The
mesh and the armature objects get matrix_world = CONV^-1, so Blender's export
conversion cancels and every node in the written FBX is identity. CS2 reads bone
localPosition straight from the node and bind poses from the cluster; a -90 deg /
x100 Armature node would leave the two disagreeing.

Run inside Blender; scripts add this directory to sys.path before importing it.
"""
import bpy
from mathutils import Vector, Matrix
from bpy_extras.io_utils import axis_conversion

CM = 100.0

# Blender world (Z up, -Y fwd per exporter) -> FBX file space, in cm.
CONV = Matrix.Scale(CM, 4) @ axis_conversion(to_forward="-Z", to_up="Y").to_4x4()


def export_params(fp):
    return dict(filepath=fp, use_selection=True, object_types={"MESH", "ARMATURE"},
                apply_scale_options="FBX_SCALE_NONE", global_scale=1.0, apply_unit_scale=True,
                bake_space_transform=False, axis_forward="-Z", axis_up="Y",
                mesh_smooth_type="FACE", use_mesh_modifiers=False, use_triangles=True,
                use_mesh_edges=False, path_mode="STRIP", embed_textures=False, use_metadata=False,
                add_leaf_bones=False, primary_bone_axis="Y", secondary_bone_axis="X",
                use_armature_deform_only=False, armature_nodetype="NULL", bake_anim=False)


def build_armature(name, bones):
    """Create the armature object. A bone is a +Y tail with roll 0, i.e. an identity
    local rotation.

    bones = [(bone name, z_cm, y_cm, parent bone name | None)] on the centreline, or
    [(bone name, z_cm, y_cm, x_cm, parent bone name | None)] when a bone sits off the
    centreline. Parents listed before children. The two forms can be mixed in one
    list, so a train's centred bogies and a bus's outboard tyres can share a call.

    Why the x matters: CS2's steering reads the bone's x
    (ObjectInterpolateSystem.CalculateSteeringRadius). A tyre bone left at x=0 with
    geometry weighted to it swings the wheel through the body on a turn. That is why
    this used to be centreline-only: it was written for trains, whose bogie bones all
    sit on the centreline. Two independent bus lanes hit the limit on 2026-12-14 and
    each built a local armature instead of touching shared code.
    """

    def _split(bone):
        if len(bone) == 4:
            bone_name, z, y, parent = bone
            return bone_name, z, y, 0.0, parent
        bone_name, z, y, x, parent = bone
        return bone_name, z, y, x, parent
    arm_data = bpy.data.armatures.new(name)
    arm = bpy.data.objects.new(name, arm_data)
    bpy.context.collection.objects.link(arm)
    bpy.context.view_layer.objects.active = arm
    bpy.ops.object.mode_set(mode="EDIT")
    made = {}
    for bone in bones:
        bone_name, z, y, x, parent = _split(bone)
        b = arm_data.edit_bones.new(bone_name)
        h = Vector((x, y, z))
        b.head = h
        b.tail = h + Vector((0, 50, 0))
        b.roll = 0.0
        if parent:
            b.parent = made[parent]
        made[bone_name] = b
    bpy.ops.object.mode_set(mode="OBJECT")
    return arm


def export_rigged(mesh, arm, filepath):
    """Bind mesh to arm (Armature modifier, identity parent inverse) and write the FBX."""
    for m in list(mesh.modifiers):
        mesh.modifiers.remove(m)
    mod = mesh.modifiers.new("Armature", "ARMATURE"); mod.object = arm
    arm.matrix_world = CONV.inverted()
    mesh.parent = arm
    mesh.matrix_parent_inverse = Matrix.Identity(4)
    mesh.matrix_basis = Matrix.Identity(4)
    bpy.context.view_layer.update()

    bpy.ops.object.select_all(action="DESELECT")
    mesh.select_set(True); arm.select_set(True)
    bpy.context.view_layer.objects.active = arm
    bpy.ops.export_scene.fbx(**export_params(filepath))
