"""The same process-wide native gate serves foreground and background jobs."""
import fast

fast.require(703, "urgent terrain work")
if getattr(fast._ef, "URGENCY_ABI", None) != 1:
    raise fast.NativeMissing(f"urgent terrain work needs URGENCY_ABI 1: {fast.REBUILD}")
gate = fast._ef.urgency
ON = gate.ON
MAX_HOLD_S = gate.MAX_HOLD_S
busy = gate.busy
urgent = gate.urgent
wait_turn = gate.wait_turn


def __getattr__(name):
    if name == "held_s":
        return gate.held_s
    raise AttributeError(name)
