"""python -m retrieval."""

from retrieval.download import _quiet_broken_pipe, main

if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except BrokenPipeError:
        _quiet_broken_pipe()
        raise SystemExit(0)
