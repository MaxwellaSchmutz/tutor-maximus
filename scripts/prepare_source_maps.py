"""Prepare existing local sources; cached parts survive interruption and retry."""
import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tutor.ai import DeepSeek
from tutor import config
from tutor.db import Store
from tutor.source_digest import SourceDigests

parser = argparse.ArgumentParser()
parser.add_argument('--data', type=Path, default=Path('data'))
parser.add_argument('--course', default='math290')
args = parser.parse_args()
store=Store(args.data)
worker=SourceDigests(store,DeepSeek(store,model=getattr(config,'FLASH_MODEL','deepseek-flash')),DeepSeek(store,model=getattr(config,'COORDINATOR_MODEL','deepseek-v4-pro')))
try:
    worker.enqueue_course(args.course,retry=True)
    while True:
        state=worker.status(args.course)
        print(json.dumps({k:v for k,v in state.items() if k!='sources'}),flush=True)
        if not state['waiting']:
            print(json.dumps({'problems':[s for s in state['sources'] if s['status'] in ('failed','unreadable')]}),flush=True)
            break
        time.sleep(8)
finally:
    worker.close()
