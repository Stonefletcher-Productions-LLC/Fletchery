import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

# Before any of the app's other imports: a hidden task is otherwise kept on the slow cores of a CPU with two kinds.
if len(sys.argv) > 1 and sys.argv[1] == "run":
    import machine_queue  # noqa: E402
    machine_queue.use_fast_cores()

from cli import main  # noqa: E402

sys.exit(main())
