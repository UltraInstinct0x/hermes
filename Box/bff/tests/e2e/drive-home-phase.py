# Drives the REAL plugin board (Tools/hermes-bot-push/core.py) in wall time and posts its running.state the way
# the plugin sender does (on a phase flip: 1 s coalesce, no min gap). Prints one JSON line per hook it fired.
import json, sys, time, urllib.request, importlib.util, pathlib
root = pathlib.Path(__file__).resolve().parents[4] / "Tools" / "hermes-bot-push" / "core.py"
spec = importlib.util.spec_from_file_location("core", root); core = importlib.util.module_from_spec(spec); spec.loader.exec_module(core)
url, secret, header = sys.argv[1], sys.argv[2], sys.argv[3]
board = core.RunningBoard()
def post(wait=0.15):
    time.sleep(wait)  # RUNNING_FLIP_S for a phase flip; a new turn waits the 1 s coalesce
    ev = core.build_running(board.rows(time.time()), "hermesbot", "hermesbot:1")
    req = urllib.request.Request(url, data=json.dumps(ev).encode(), headers={"content-type": "application/json", header: secret})
    urllib.request.urlopen(req).read()
def mark(name): print(json.dumps({"hook": name, "at": time.time()}), flush=True)
mark("turn start"); board.turn_started("s1", time.time()); post(1.0)
time.sleep(3)
mark("first token"); board.text_delta("s1", time.time()); post()
def burst(seconds):
    end = time.time() + seconds
    while time.time() < end:
        board.text_delta("s1", time.time()); time.sleep(0.05)  # a token every 50 ms
for i, pause in enumerate([3.5, 4.0, 2.0]):  # paragraph pauses up to 4 s inside one reply
    burst(1.5); mark(f"pause {pause} s"); time.sleep(pause)
burst(1.5)
mark("last delta")
mark("stream end"); board.stream_ended("s1", time.time()); post()
time.sleep(1.0); mark("turn end"); board.turn_ended("s1"); post()
time.sleep(3); mark("done")
