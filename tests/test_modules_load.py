import importlib
import py_compile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_every_module_compiles():
    for f in ROOT.glob("*.py"):
        py_compile.compile(str(f), doraise=True)


def test_single_instance_lock():
    instance = importlib.import_module("instance")
    lock = instance.single_instance(port=47999)
    try:
        try:
            instance.single_instance(port=47999)
            raise AssertionError("second copy should exit")
        except SystemExit as e:
            assert e.code == instance.ALREADY_RUNNING
    finally:
        lock.close()
