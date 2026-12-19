"""Bounds certificates must keep the exact body, never replace it with its mesh."""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

PHASE = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(PHASE / 'cad-parser'),
               str(PHASE / 'outputs/phase3-1-r1/tools/cad-pipeline')]
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
from OCP.BRepBndLib import BRepBndLib
from OCP.Bnd import Bnd_Box
from OCP.Geom import Geom_BezierCurve, Geom_Circle, Geom_CylindricalSurface, Geom_SurfaceOfRevolution
from OCP.collections import Array1_gp_Pnt
from OCP.gp import gp_Ax1, gp_Ax2, gp_Ax3, gp_Dir, gp_Pnt, gp_Trsf
from OCP.TopLoc import TopLoc_Location
try:
    import revolution_bounds as proof
except ModuleNotFoundError:
    proof = None


def conservative(shape):
    box = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, box, False, False)
    return box.CornerMin().Coord(), box.CornerMax().Coord()


def arc_surface():
    circle = Geom_Circle(gp_Ax2(gp_Pnt(5, 0, 0), gp_Dir(0, 1, 0)), 2.)
    return Geom_SurfaceOfRevolution(circle, gp_Ax1(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1)))


class Certificate(unittest.TestCase):
    def wrapped(self, face, axis, sign):
        # Before the implementation the unchanged OCCT path has no certificate.
        return None if proof is None else proof.certify_face_extreme(face, axis, sign)

    def test_unsupported_cylinder_produces_no_certificate(self):
        cylinder = Geom_CylindricalSurface(gp_Ax3(), 2)
        face = BRepBuilderAPI_MakeFace(cylinder, .2, 2., .3, 3., 1e-8).Face()
        self.assertIsNone(self.wrapped(face, 1, 1))

    def test_revolved_unsupported_bezier_is_not_decided_by_numeric_samples(self):
        points = Array1_gp_Pnt(1, 4)
        for i, p in enumerate(((5.,0.,0.),(8.,0.,1.),(2.,0.,2.),(5.,0.,3.)), 1):
            points.SetValue(i, gp_Pnt(*p))
        surface = Geom_SurfaceOfRevolution(Geom_BezierCurve(points), gp_Ax1(gp_Pnt(0,0,0),gp_Dir(0,0,1)))
        face = BRepBuilderAPI_MakeFace(surface, .2, 2.4, .1, .9, 1e-8).Face()
        self.assertIsNone(self.wrapped(face, 1, 1))

    def test_unbounded_face_produces_no_certificate(self):
        cylinder = Geom_CylindricalSurface(gp_Ax3(), 2)
        face = BRepBuilderAPI_MakeFace(cylinder, 1e-8).Face()
        self.assertIsNone(self.wrapped(face, 1, 1))

    def test_trim_excludes_unconstrained_spin_maximum(self):
        face = BRepBuilderAPI_MakeFace(arc_surface(), .1, .3, 1., 2., 1e-8).Face()
        self.assertIsNone(self.wrapped(face, 1, 1))

    def test_certified_support_has_independently_reachable_interior(self):
        # The circle gp_Ax2 basis in the XZ plane has the +X radial maximum
        # at a fixed param; cover a complete turn with non-cardinal boundaries.
        face = BRepBuilderAPI_MakeFace(arc_surface(), .2, 2.4, .1, 6.3, 1e-8).Face()
        cert = self.wrapped(face, 1, 1)
        self.assertIsNotNone(cert)
        self.assertAlmostEqual(cert.point[1], 7.0, places=7)
        self.assertGreaterEqual(cert.upper_support, cert.point[1])
        self.assertLess(cert.upper_support-cert.point[1], 1e-6)

    @unittest.skipIf(proof is None, "no certificate implementation at baseline")
    def test_explicitly_falsified_interior_never_yields_certificate(self):
        face = BRepBuilderAPI_MakeFace(arc_surface(), .2, 2.4, .1, 6.3, 1e-8).Face()
        with patch.object(proof, '_interior_point_is_accepted', return_value=False):
            self.assertIsNone(self.wrapped(face, 1, 1))

    @unittest.skipIf(proof is None, "no certificate implementation at baseline")
    def test_not_a_closed_solid_keeps_raw_box(self):
        face = BRepBuilderAPI_MakeFace(arc_surface(), .2, 2.4, .1, 6.3, 1e-8).Face()
        low, high = conservative(face)
        self.assertEqual(proof.tighten_closed_solid_bounds(face, low, high), (low, high))


@unittest.skipUnless(os.getenv('IVA_REAR_STEP'), 'set IVA_REAR_STEP to run actual STEP case')
class ReadOnlyRear(unittest.TestCase):
    def test_analytic_world_bounds_preserve_conservative_negative_control(self):
        from OCP.STEPCAFControl import STEPCAFControl_Reader
        from OCP.STEPConstruct import STEPConstruct
        from OCP.TDocStd import TDocStd_Document
        from OCP.TCollection import TCollection_ExtendedString
        from cad_reader import physical_records
        path = Path(os.environ['IVA_REAR_STEP'])
        reader = STEPCAFControl_Reader()
        reader.ReadFile(str(path))
        step = reader.ChangeReader()
        step.SetSystemLengthUnit(1.)
        doc = TDocStd_Document(TCollection_ExtendedString('XmlXCAF'))
        self.assertTrue(reader.Transfer(doc))
        m = step.StepModel()
        records = physical_records(path.read_bytes(), m)
        solid = STEPConstruct.FindShape_s(step.WS().TransferReader().TransientProcess(),
            m.Value(next(i for i, (n, _) in enumerate(records, 1) if n == 376760)))
        world = gp_Trsf()
        # The previously chained source/world transform for occurrence #424780.
        world.SetValues(
            -0.9997829232592149, 0.0005908303982494756,-0.020826840343639325,-747.355126323842,
            0.0072966475552348935,0.946224284838393,-0.3234290675194895,-212.5914281067685,
            0.019515770384835516,-0.3235108247053139,-0.9460231926357694,338.810677810106)
        solid = solid.Located(TopLoc_Location(world))
        low, high = conservative(solid)
        self.assertAlmostEqual(high[1], -192.18774714572817, places=7)
        result = (low, high) if proof is None else proof.tighten_closed_solid_bounds(solid, low, high)
        self.assertAlmostEqual(result[1][1], -195.2657132464809, places=5)
        self.assertEqual(conservative(solid), (low, high), 'exact source geometry unchanged')
        if proof is not None:
            # If trim / interior cannot be validated, keep the actual pre-fix
            # conservative solid result, not a sampled substitute.
            with patch.object(proof, '_interior_point_is_accepted', return_value=False):
                self.assertEqual(proof.tighten_closed_solid_bounds(solid,low,high),(low,high))

if __name__ == '__main__':
    unittest.main()
