import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import version


def test_version_shape():
    parts = version.current().split(".")
    assert len(parts) == 3
    assert all(part.isdigit() for part in parts)


if __name__ == "__main__":
    test_version_shape()
