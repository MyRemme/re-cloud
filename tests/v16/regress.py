"""Run the original 1.2 and 1.3 suites using 1.6's version and isolated output directories."""
from pathlib import Path
import sys

here=Path(__file__).resolve().parent
name='verify_v13.py' if '--lighting' in sys.argv else 'run_v12_regr.py'
src=here.parent/'v13'/name
code=src.read_text(encoding='utf8').replace('(1, 3, 0)','(1, 6, 0)')
code=code.replace('str(Path(__file__).resolve()), "--", "--standalone-check"',f'r"{src}", "--", "--standalone-check"')
exec(compile(code,str(src),'exec'),{'__file__':str(here/name),'__name__':'__main__'})
