"""Compatibility CLI: drain existing requests; never create a new video."""
from worker import main as render_queue

if __name__ == "__main__":
    render_queue(["--drain", "--max-jobs", "3"])
