import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
SRC=Path(__file__).resolve().parents[1]/"src"
sys.path.insert(0,str(SRC))
from resource_guard import DEFAULT,policy

class ProductionPolicyEnvironment(unittest.TestCase):
    def test_empty_child_environment_uses_bundled_policy(self):
        with patch.dict(os.environ,{"IVA_RESOURCE_POLICY":""}):
            self.assertEqual(policy(),policy(DEFAULT))
    def test_pin_is_exact_default(self):
        with patch.dict(os.environ,{"IVA_RESOURCE_POLICY":str(DEFAULT)}):
            self.assertEqual(policy(),policy(DEFAULT))
    def test_explicit_bad_value_is_not_silently_ignored(self):
        impossible=DEFAULT.with_name("missing-locked-policy-test-file.json")
        self.assertFalse(impossible.exists())
        with patch.dict(os.environ,{"IVA_RESOURCE_POLICY":str(impossible)}):
            with self.assertRaises(FileNotFoundError):
                policy()

if __name__=="__main__": unittest.main()
