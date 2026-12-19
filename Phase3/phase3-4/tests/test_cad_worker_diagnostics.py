"""Ensure diagnostic failures never hide the CAD audit disposition."""
import importlib.util
from pathlib import Path
import sys
import tempfile
from types import ModuleType
import unittest
from unittest.mock import Mock, patch

ORCHESTRATOR = Path(__file__).resolve().parents[2] / "tools/orchestrator"

def load_worker():
    with patch.object(sys, "path", [str(ORCHESTRATOR), *sys.path]):
        spec = importlib.util.spec_from_file_location("cad_worker_under_test", ORCHESTRATOR / "cad_worker.py")
        worker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(worker)
    return worker

class CadWorkerDiagnosticTests(unittest.TestCase):
    def run_case(self, failed_diagnostic):
        worker = load_worker()
        reader = ModuleType("occt_reader")
        provenance = ModuleType("occurrence_provenance")
        source = b"verified original STEP bytes"
        disposition = dict(root_geometry=[{"solid_count": 1}], assembly_status="PARTIAL",
                           geometry_status="PASS", source_unit_status="PASS", step_assembly_usage_count=23)
        reader.inspect = Mock(return_value=(disposition, [], []))
        provenance.audit_mapped_items = Mock(return_value={"publish_authorized": False})
        if failed_diagnostic:
            provenance.audit_mapped_items.side_effect = ValueError("unclassified mapping syntax")
        with tempfile.TemporaryDirectory() as dest, patch.dict(sys.modules, {
            "occt_reader": reader, "occurrence_provenance": provenance
        }), patch.object(worker, "verified", return_value=({"sha256": "fixture"}, Path("input.step"), source,
                                                           {"external_reference_signals": []})):
            with self.assertRaises(ValueError):
                worker.audit(Path("stage"), Path(dest), {})
            provenance.audit_mapped_items.assert_called_once_with(source)
            self.assertTrue((Path(dest) / "mapped-item-diagnostic.json").is_file())
            self.assertEqual(worker.load(Path(dest) / "audit.json")["assembly_status"], "PARTIAL")
            diagnostic = worker.load(Path(dest) / "mapped-item-diagnostic.json")
            self.assertIs(diagnostic["publish_authorized"], False)
            if failed_diagnostic:
                self.assertEqual(diagnostic["diagnostic"], "unclassified mapping syntax")

    def test_diagnostic_uses_verified_bytes(self):
        self.run_case(False)

    def test_unrecognized_diagnostic_syntax_does_not_mask_audit_outcome(self):
        self.run_case(True)

if __name__ == "__main__":
    unittest.main()