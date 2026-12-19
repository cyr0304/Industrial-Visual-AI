"""Preserve attested stationary CAD placements that Blender glTF TRS cannot serialize accurately."""
import json
import math
import struct

from common import (
    GLTF_TO_SOURCE, IDENTITY, SOURCE_TO_GLTF, multiply, translation_scale,
)

# Do not loosen acceptance. These bounds classify known exporter losses before
# encoding a high-precision matrix; glb_validator always revalidates the result.
QA_COMPONENT = 2e-7
BLENDER_TRANSLATION_ZERO_CLAMP_M = 2e-6
RAW_ROTATION_ERROR_LIMIT = 1e-6
SOURCE_RIGID_ERROR = 1e-10


def _need(test, msg):
    if not test:
        raise ValueError("CAD export pose: " + msg)


def _error(a, b):
    return max(abs(x - y) for ar, br in zip(a, b, strict=True) for x, y in zip(ar, br, strict=True))


def _rigid(a):
    _need(len(a) == 4 and all(len(r) == 4 and all(math.isfinite(x) for x in r) for r in a)
          and list(a[3]) == [0, 0, 0, 1], "invalid source affine matrix")
    r = [[a[i][j] for j in range(3)] for i in range(3)]
    det = sum(r[0][i] * (r[1][(i + 1) % 3] * r[2][(i + 2) % 3]
                         - r[1][(i + 2) % 3] * r[2][(i + 1) % 3]) for i in range(3))
    _need(abs(det - 1) <= SOURCE_RIGID_ERROR and all(
        abs(sum(r[k][i] * r[k][j] for k in range(3)) - (i == j)) <= SOURCE_RIGID_ERROR
        for i in range(3) for j in range(3)), "reflection, shear or scale is not a source rigid placement")


def _gltf(m):
    return multiply(multiply(SOURCE_TO_GLTF, m), GLTF_TO_SOURCE)


def preserve_rigid_cad_poses(glb, manifest, proof_path, node_matrix):
    proof = json.loads(proof_path.read_text(encoding="utf-8"))
    _need(proof["input_sha256"] == manifest["input_sha256"], "reopened scene source mismatch")
    source_rows = manifest["nodes"]
    by_id = {row["id"]: row for row in source_rows}
    _need(len(by_id) == len(source_rows) and set(by_id) == set(proof["objects"]), "scene identity not unique")
    data = glb.read_bytes()
    magic, version, total, json_size, kind = struct.unpack_from("<4sIII4s", data)
    _need((magic, version, total, kind) == (b"glTF", 2, len(data), b"JSON"), "invalid GLB header")
    document = json.loads(data[20:20 + json_size])
    _need(not document.get("animations") and not document.get("skins"), "only static rigid models are supported")
    glb_nodes = document["nodes"]
    _need(len(by_id) == len(glb_nodes), "exported node count does not match attested scene")
    identity = set()
    examined = []

    def visit(index, cad_parent_id, source_parent, raw_parent, trail):
        _need(type(index) is int and 0 <= index < len(glb_nodes), "invalid child index")
        _need(index not in trail, "circular child chain")
        node = glb_nodes[index]
        ex = node.get("extras", {})
        key = ex.get("cad_node_id")
        _need(key in by_id and key not in identity, "orphaned or duplicate exporter identity")
        identity.add(key)
        row, scene = by_id[key], proof["objects"][key]
        _need(cad_parent_id == row["parent_id"] == scene["parent"], "source/scene/export parent mismatch")
        _need("mesh" in node if row["mesh_id"] else "mesh" not in node, "source mesh role differs")
        occ = row["source_occurrence"]
        _need(ex.get("cad_step_occurrence") == (occ["step_entity"] if occ else None)
              and ex.get("cad_solid_id") == row["solid_id"]
              and ex.get("cad_definition_id") == row["definition_id"]
              and ex.get("cad_kind") == row["kind"], "rendered node provenance differs")
        local = translation_scale(row["local_transform_mm"], .001)
        world = translation_scale(row["world_transform_mm"], .001)
        _rigid(local)
        _need(_error(multiply(source_parent, local), world) <= SOURCE_RIGID_ERROR, "source local/world composition differs")
        for actual, want in [(scene["local"], local), (scene["basis"], local), (scene["world"], world),
                             (scene["parent_inverse"], IDENTITY)]:
            _need(_error(actual, want) <= QA_COMPONENT, "reopened Blender scene did not preserve the trusted placement")
        actual = node_matrix(node)
        target_local = _gltf(local)
        target_world = _gltf(world)
        true_raw_world = multiply(raw_parent, actual)
        for axis in range(3):
            got, want = actual[axis][3], target_local[axis][3]
            _need(abs(want - got) <= QA_COMPONENT or (got == 0 and
                  abs(want) <= BLENDER_TRANSLATION_ZERO_CLAMP_M), "unexpected translation (not known near-zero clamp)")
            _need(all(abs(actual[axis][j] - target_local[axis][j]) <= RAW_ROTATION_ERROR_LIMIT
                      for j in range(3)), "exporter rotation differs beyond a bounded numerical loss")
        examined.append((node, key, target_local, _error(actual, target_local), _error(true_raw_world, target_world)))
        for child in node.get("children", []):
            visit(child, key, world, true_raw_world, trail | {index})

    for root in document["scenes"][document.get("scene", 0)]["nodes"]:
        visit(root, None, IDENTITY, IDENTITY, set())
    _need(identity == set(by_id), "exported scene does not include every CAD node")
    if not any(max(local, world) > QA_COMPONENT for _, _, _, local, world in examined):
        return []
    # Use one representation consistently for the entire validated rigid chain.
    # Otherwise multiple locally small TRS errors can still sum above the
    # same world's QA limit. Binary geometry and all provenance stay intact.
    notes = []
    for node, key, target, local, world in examined:
        encoded = [target[i][j] for j in range(4) for i in range(4)]
        if _error(node_matrix(node), target) == 0:
            continue
        for field in ("rotation", "translation", "scale"):
            node.pop(field, None)
        node["matrix"] = encoded
        notes.append({"id": key, "raw_local_max_error": local, "raw_world_max_error": world})
    raw = json.dumps(document, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    raw += b" " * (-len(raw) % 4)
    tail = data[20 + json_size:]
    temporary = glb.with_name(glb.name + ".pose-tmp")
    temporary.write_bytes(struct.pack("<4sIII4s", b"glTF", 2, 20 + len(raw) + len(tail), len(raw), b"JSON")
                          + raw + tail)
    temporary.replace(glb)
    return notes
