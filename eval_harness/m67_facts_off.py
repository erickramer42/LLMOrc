"""M-67's and M-75's runner with both arms read with the pack's computed facts off, as registered, since the local reader has them on by default since M-81 (m67_ui_copy.py keeps its registered bytes for M-83; the combined setting keeps its own facts)."""

from typing import Optional

from eval_harness import m67_ui_copy
from llmorch import pack_facts
from llmorch.debate import run_round1_review


def facts_off_review(*args, **kwargs) -> dict:
    """run_round1_review with the pack's computed facts off whatever LLMORCH_PACK_FACTS says."""
    return run_round1_review(*args, **{**kwargs, "facts": False})


def registered_measure():
    """The read M-67 and M-75 registered: facts off, or the combined setting's own read unchanged under
    LLMORCH_LOCAL_READER_COMBINED=1, so its pack and fingerprint stay as measured."""
    return run_round1_review if pack_facts.LEAN else facts_off_review


def main(argv=None, measure: Optional[m67_ui_copy.Measure] = None, **kwargs) -> int:
    """m67_ui_copy.main with the registered read and the live-run frame it takes for its own default."""
    if measure is None:
        from llmorch.gpu_run import live_run
        measure, kwargs["frame"] = registered_measure(), kwargs.get("frame") or live_run
    return m67_ui_copy.main(argv, measure=measure, **kwargs)


if __name__ == "__main__":
    raise SystemExit(main())
