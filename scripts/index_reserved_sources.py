"""Build the private held-out question index without creating learner attempts."""
import sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from tutor import config
from tutor.ai import DeepSeek
from tutor.db import Store
from tutor.sources import Sources
from tutor.reserved import ReservedProblems

store=Store(config.DATA);guard=ReservedProblems(store,DeepSeek(store),Sources(store))
count=guard.scan_sources('math290');catalog=guard.catalog('math290')
print('Scanned pages read:',count,flush=True)
print('Reserved question/reference entries:',len(catalog['problems']),flush=True)
