# Checks the transcriber's repair ladder with stubs: restart the capture twice per stream, then the built-in mic fallback for the call audio, then give up with a notice.
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import transcriber as t

events = []
t.stop_tap = lambda sd: events.append("kill")
t.fallback_to_builtin = lambda sd, w: events.append("fallback") or {"from": {"name": "Headset"}}


class W:
    def system(self, text):
        events.append("system: " + text[:30])


def run(spk, rounds, bad=True):
    t.HEALTH.clear()
    sup = t.Supervisor(Path("."), W())
    sup.started_at = time.time() - 60
    for _ in range(rounds):
        now = time.time()
        t.HEALTH[spk] = {"bad": 2, "last": now} if bad else {"bad": 0, "last": now - 30}
        sup.check()
    return sup


t.CFG["fallback_builtin_mic"] = True
events.clear()
run("them", 6)
print("them:", events)
ok = events == ["kill", "kill", "fallback", "kill", "kill", "system: The call audio is not arriving"]
events.clear()
run("me", 4, bad=False)
print("me:  ", events)
ok = ok and events == ["kill", "kill", "system: Your microphone audio is not a"]
events.clear()
t.CFG["fallback_builtin_mic"] = False
run("them", 3)
print("them, fallback off:", events)
ok = ok and events == ["kill", "kill", "system: The call audio is not arriving"]
events.clear()
sup = t.Supervisor(Path("."), W())
t.HEALTH["them"] = {"bad": 5, "last": time.time()}
sup.check()
print("first 20 s after a start:", events)
ok = ok and events == []
print("PASS" if ok else "FAIL")
sys.exit(0 if ok else 1)
