"""Run the original 1.2 and 1.3 suites against the current release ZIP."""
import argparse
from pathlib import Path
import sys
import tempfile
import zipfile

here = Path(__file__).resolve().parent
sys.path.insert(0, str(here.parent))
import package


def suite(lighting):
    name = 'verify_v13.py' if lighting else 'run_v12_regr.py'
    src = here.parent/'v13'/name
    code = src.read_text(encoding='utf8')
    # The v12 adapter relaxes its original equality tests. Pin both to this build.
    if lighting:
        code = code.replace('(1, 3, 0)', repr(package.VERSION))
    else:
        code = code.replace('>= (1, 2, 0)', f'== {package.VERSION}')
    code = code.replace('str(Path(__file__).resolve()), "--", "--standalone-check"',
                        f'r"{src}", "--", "--standalone-check"')
    exec(compile(code,str(src),'exec'),{'__file__':str(here/name),'__name__':'__main__'})


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--lighting', action='store_true')
    parser.add_argument('--installed', action='store_true')
    package.add_arguments(parser)
    args = parser.parse_args(sys.argv[sys.argv.index('--')+1:] if '--' in sys.argv else [])
    if args.installed:
        suite(args.lighting)
    else:
        target = package.candidate(args)
        with tempfile.TemporaryDirectory() as tmp:
            with zipfile.ZipFile(target.archive) as z:
                z.extractall(tmp)
            # Preload the candidate before the old suites add the source tree to sys.path.
            sys.path.insert(0,tmp)
            import aurelia_clouds as a
            assert Path(a.__file__).resolve().is_relative_to(Path(tmp).resolve())
            package.require_version(a.bl_info['version'], a.__file__)
            print('LEGACY TARGET',target.report(),flush=True)
            suite(args.lighting)
