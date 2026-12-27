"""Which libraries guest/shims.sh preloads on each kind of kernel."""
import os
import subprocess

import pytest

from modal_ubuntu_xfce_example.images import GUEST


@pytest.mark.parametrize("probe_exit, shims", [
    (0, "/opt/pipefix.so"),  # a real kernel: trapfix would kill Wine
    (1, "/opt/trapfix.so:/opt/pipefix.so"),  # gVisor
])
def test_trapfix_only_where_the_kernel_needs_it(tmp_path, probe_exit, shims):
    python = tmp_path / "python3"
    python.write_text(f"#!/bin/sh\nexit {probe_exit}\n")
    python.chmod(0o755)
    out = subprocess.run(["bash", GUEST / "shims.sh"], capture_output=True, text=True,
                         check=True, env={"PATH": f"{tmp_path}:{os.environ['PATH']}"}).stdout
    assert out.strip() == shims
