"""Start the candidate observer without blocking native goal activation."""
import subprocess
import sys
from pathlib import Path


def launch():
    python = Path(sys.executable)
    pythonw = python.with_name('pythonw.exe') if sys.platform == 'win32' else python
    if not pythonw.exists():
        return False
    try:
        subprocess.Popen([str(pythonw), str(Path(__file__).with_name('loop_monitor.py'))],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         close_fds=True)
        return True
    except OSError:
        return False


if __name__ == '__main__':
    # Launch failure is informational; it must not prevent native goal work.
    print('Monitor launch requested.' if launch() else 'Monitor unavailable; continue native goal work.')
