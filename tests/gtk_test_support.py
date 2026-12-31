"""Initialize the requested Layer Shell harness before GTK is imported."""

import os

shell = None
if os.environ.get("FILESORT_TEST_LAYER") == "1":
    from filesort.ui.zone import load_layer_shell

    shell = load_layer_shell()
    if shell is None:
        raise RuntimeError("GTK4 Layer Shell required for layer test")
