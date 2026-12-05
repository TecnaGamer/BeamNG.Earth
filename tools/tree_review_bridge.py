"""Local file transport for an explicitly selected isolated review profile."""
import json
import time


def lua(current, code, timeout=60):
    tag=str(time.time_ns())
    tmp=current/'tree_review_command.tmp'
    tmp.write_text('-- '+tag+'\n'+code,encoding='utf-8')
    for attempt in range(40):
        try:
            tmp.replace(current/'tree_review_command.lua')
            break
        except PermissionError:
            if attempt == 39: raise
            time.sleep(.05)
    end=time.monotonic()+timeout
    while time.monotonic()<end:
        try:
            r=json.loads((current/'tree_review_result.json').read_text(encoding='utf-8'))
            if r.get('n')==tag:
                if not r['ok']:raise RuntimeError(r.get('result'))
                return r.get('result')
        except (OSError,ValueError):pass
        time.sleep(.2)
    raise TimeoutError('No response from explicitly selected review profile')
