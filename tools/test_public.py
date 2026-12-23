"""Run Python 2.7 tests which require no client or exported catalog."""
import os
import sys
import unittest

if sys.version_info[:2] != (2, 7):
    sys.exit('Use Python 2.7.18 or run tests/test_public_math.py with Python 3.')

root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(root, 'tests'))
suite = unittest.defaultTestLoader.loadTestsFromNames([
    'test_public_math', 'test_public_air', 'test_public_air_coast', 'test_native_arms_race_ui',
    'test_native_opening_view', 'test_native_priority',
])
sys.exit(0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1)
