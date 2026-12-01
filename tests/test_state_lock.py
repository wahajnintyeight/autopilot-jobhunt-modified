import os
import subprocess
import sys
from pathlib import Path

from job_hunt.state_lock import state_lock


def test_lock_is_reentrant_and_excludes_another_process(tmp_path):
    state_dir = tmp_path / "state"
    project = Path(__file__).resolve().parents[1]
    env = dict(os.environ, PYTHONPATH=str(project))
    code = (
        "import sys\n"
        "from pathlib import Path\n"
        "from job_hunt.state_lock import state_lock\n"
        "try:\n"
        "    with state_lock(Path(sys.argv[1])): pass\n"
        "except RuntimeError: sys.exit(7)\n"
    )
    with state_lock(state_dir):
        with state_lock(state_dir):
            blocked = subprocess.run([sys.executable, "-c", code, str(state_dir)], env=env, timeout=10)
            assert blocked.returncode == 7
    available = subprocess.run([sys.executable, "-c", code, str(state_dir)], env=env, timeout=10)
    assert available.returncode == 0
