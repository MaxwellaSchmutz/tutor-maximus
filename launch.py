"""Open the local workspace, starting its service in the background if needed."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.request
import webbrowser

from tutor.config import DATA, ROOT

port=int(os.environ.get('TUTOR_PORT','8765'))
url=f'http://127.0.0.1:{port}'

def ready():
    try:
        with urllib.request.urlopen(url+'/health',timeout=1) as r:
            return json.load(r).get('app')=='tutor-maximus'
    except Exception:
        return False

if not ready():
    DATA.mkdir(parents=True,exist_ok=True)
    with (DATA/'service.log').open('a',encoding='utf-8') as log:
        child=subprocess.Popen([sys.executable,str(ROOT/'app.py')],cwd=ROOT,stdout=log,stderr=log,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    for _ in range(100):
        if ready():break
        if child.poll() is not None:break
        time.sleep(.15)
if ready():
    webbrowser.open_new_tab(url)
else:
    raise SystemExit('Tutor Maximus could not start. Check data/service.log or run python app.py for details.')
