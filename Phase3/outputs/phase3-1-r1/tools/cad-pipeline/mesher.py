"""按 OCCT 面的绕序和方向离散闭合实体，保留逐面颜色索引。"""

import math
from collections import Counter

from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepTools import BRepTools
from OCP.GeomAbs import GeomAbs_Cone

from OCP.BRep import BRep_Tool
from OCP.BRepLib import BRepLib_ToolTriangulatedShape
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.TopAbs import TopAbs_FACE, TopAbs_FORWARD, TopAbs_REVERSED
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS

from common import cross, dot, require, sub
from occt_reader import shape_items


class _ConeChordConflict(ValueError):
    def __init__(self, faces, triangles, total):
        super().__init__(f"Conical-face chord normals oppose analytic normals on {triangles} triangles.")
        self.faces, self.triangles, self.total = faces, triangles, total


def _verify_refined_closure(mesh):
    # Topological boundary vertices are duplicated per face in the export format.
    # This diagnostic neither welds the deliverable nor changes edge geometry.
    require(len(mesh["triangles"]) <= 250_000, "Refined solid exceeds the topology probe budget.")
    points = [tuple(round(coord, 7) for coord in v) for v in mesh["vertices_mm"]]
    edges = Counter()
    for a, b, c in mesh["triangles"]:
        for i, j in ((a,b),(b,c),(c,a)):
            edge = (points[i], points[j])
            require(edge[0] != edge[1], "Refined solid contains a collapsed edge.")
            edges[edge] += 1
    require(all(count == 1 and edges[end,start] == 1 for (start,end),count in edges.items()),
            "Refined mesh does not form a consistently oriented closed two-manifold.")


def tessellate(solid, settings, face_style):
    try:
        return _mesh_once(solid, settings, face_style, allow_cone_retry=True)
    except _ConeChordConflict as conflict:
        # One bounded retry on the SAME B-rep solid, at tighter deflection; never
        # flip individual faces, drop triangles, relax acceptance, or stitch cracks.
        if conflict.total > 50_000:
            raise ValueError("Refinement blocked: initial mesh exceeds retry budget.") from conflict
        finer = {**settings, "linear_mm": settings["linear_mm"] / 2,
                 "angular_rad": settings["angular_rad"] / 2}
        # OCCT caches triangulations per face/edge. Clear those derived caches
        # on this in-memory import, not the STEP bytes or the analytic surfaces.
        BRepTools.Clean_s(solid)
        mesh = _mesh_once(solid, finer, face_style, allow_cone_retry=False)
        _verify_refined_closure(mesh)
        mesh["refinement"] = {"reason": "conical_chord_normal_conflict", "attempts": 1,
                              "initial_face_indices": conflict.faces,
                              "initial_opposing": conflict.triangles,
                              "initial_triangles": conflict.total,
                              "effective_linear_mm": finer["linear_mm"],
                              "effective_angular_rad": finer["angular_rad"],
                              "closed_oriented_edges_verified": True}
        return mesh


def _mesh_once(solid, settings, face_style, *, allow_cone_retry):
    mesher = BRepMesh_IncrementalMesh(solid, settings["linear_mm"], False, settings["angular_rad"], False)
    require(mesher.IsDone(), "OCCT 三角剖分失败。")
    vertices, normals, triangles, faces = [], [], [], []
    degenerate = 0
    opposing = 0
    conflicts = {}
    volume = 0.0
    for index, item in enumerate(shape_items(solid, TopAbs_FACE), 1):
        location = TopLoc_Location()
        face = TopoDS.Face(item)
        mesh = BRep_Tool.Triangulation_s(face, location)
        require(mesh is not None and mesh.NbTriangles() > 0, f"B-rep 面 {index} 没有三角网格。")
        forward_face = TopoDS.Face(face.Oriented(TopAbs_FORWARD))
        BRepLib_ToolTriangulatedShape.ComputeNormals_s(forward_face, mesh)
        placement = location.Transformation()
        reverse = face.Orientation() == TopAbs_REVERSED
        face_points = [mesh.Node(i).Transformed(placement).Coord() for i in range(1, mesh.NbNodes() + 1)]
        face_normals = [mesh.Normal(i).Transformed(placement).Coord() for i in range(1, mesh.NbNodes() + 1)]
        if reverse:
            face_normals = [tuple(-x for x in normal) for normal in face_normals]
        require(all(math.isfinite(v) for row in (*face_points, *face_normals) for v in row), "网格含非有限数值。")
        offset = len(vertices)
        vertices.extend(face_points)
        normals.extend(face_normals)
        start = len(triangles)
        for triangle_index in range(1, mesh.NbTriangles() + 1):
            a, b, c = (value - 1 for value in mesh.Triangle(triangle_index).Get())
            if reverse:
                b, c = c, b
            u, v, w = face_points[a], face_points[b], face_points[c]
            normal = cross(sub(v, u), sub(w, u))
            if math.hypot(*normal) <= 1e-12:
                degenerate += 1
                continue
            if sum(dot(normal, face_normals[j]) for j in (a, b, c)) <= 0:
                opposing += 1
                if index not in conflicts:
                    conflicts[index] = BRepAdaptor_Surface(face).GetType() == GeomAbs_Cone
            volume += dot(u, cross(v, w)) / 6
            triangles.append((a + offset, b + offset, c + offset))
        require(len(triangles) > start, f"B-rep 面 {index} 没有有效三角形。")
        faces.append({"face_index": index, "start": start, "count": len(triangles) - start, **face_style(face)})
    require(volume > 0 and math.isfinite(volume), "实体三角网格的有向体积无效。")
    if opposing and allow_cone_retry and all(conflicts.values()):
        raise _ConeChordConflict(sorted(conflicts), opposing, len(triangles))
    require(opposing == 0, f"有 {opposing} 个三角形的绕序与面法线相反。")
    used = sorted({i for triangle in triangles for i in triangle})
    remap = {old: new for new, old in enumerate(used)}
    return {"vertices_mm": [vertices[i] for i in used], "normals": [normals[i] for i in used],
            "triangles": [[remap[i] for i in triangle] for triangle in triangles], "faces": faces,
            "mesh_signed_volume_mm3": volume, "zero_area_triangles_omitted": degenerate,
            "opposing_normal_triangles": opposing}
