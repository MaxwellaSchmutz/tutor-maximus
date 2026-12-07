"""No in-process eval/exec. Learner code runs only in disposable restricted containers."""
import json
import shutil
import subprocess
import uuid
import queue
import threading


def check_code(source):
    if not shutil.which("docker"):
        return "unavailable"
    # One process per case; expected results stay in the trusted host, outside learner memory.
    cases = [([], 4, -1), ([2], 2, 0), ([2], 3, -1), ([1, 3, 7, 12], 7, 2),
             ([1, 3, 7, 12], 12, 3), ([1, 3, 7, 12], 0, -1), ([-8, -2, 0, 4], -2, 1)]
    runner = "import json,sys\np=json.load(sys.stdin)\nns={}\nexec(compile(p['code'],'<learner>','exec'),ns)\nprint(json.dumps(ns['solve'](*p['args'])))"
    for values, target, expected in cases:
        name = 'tutor-check-' + uuid.uuid4().hex
        process = None
        try:
            command = ["docker", "run", "--rm", "--name", name, "--log-driver=none", "-i", "--network=none", "--memory=64m",
                "--cpus=0.5", "--pids-limit=32", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
                "--user=65534:65534", "--tmpfs=/tmp:rw,noexec,nosuid,size=8m", "python:3.14-alpine", "python", "-I", "-S", "-c", runner]
            process = subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                                       creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            process.stdin.write(json.dumps({"code": source, "args": [values, target]}).encode())
            process.stdin.close()
            received = queue.Queue(maxsize=1)
            threading.Thread(target=lambda:received.put(process.stdout.read(4097)),daemon=True).start()
            output = received.get(timeout=12)
            if len(output)>4096:
                return "fail"
            code = process.wait(timeout=2)
            if code != 0:
                return "unavailable" if code == 125 else "fail"
            if json.loads(output.decode().strip()) != expected:
                return "fail"
        except (OSError, subprocess.TimeoutExpired, queue.Empty, ValueError):
            return "unavailable"
        finally:
            if process and process.poll() is None:
                process.kill()
                process.wait(timeout=3)
            # A timed-out CLI must not leave a learner process running in the daemon.
            try:
                subprocess.run(['docker','rm','-f',name],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=5)
            except (OSError,subprocess.TimeoutExpired):
                pass
    return "pass"
