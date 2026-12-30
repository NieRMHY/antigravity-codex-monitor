"""Short-lived coordinator for the current Monitor profile."""
if __name__ == "__main__":
    from pathlib import Path
    import runpy
    runpy.run_path(str(Path(__file__).resolve().with_name("monitor_source.py")))["use_source"]()
    import batch_dispatch
    batch_dispatch.run()
