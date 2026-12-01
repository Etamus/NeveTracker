import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from sqlalchemy import create_engine

from services.backend_instance import claim_database


class BackendInstanceTests(unittest.TestCase):
    def test_database_ownership_is_cross_process_and_released_on_exit(self):
        with tempfile.TemporaryDirectory() as folder:
            db_url = 'sqlite:///' + (Path(folder) / 'instance.db').as_posix()
            engine = create_engine(db_url)
            program = ('from services.backend_instance import claim_database; '
                       'from sqlalchemy import create_engine; import sys; '
                       'lock = claim_database(create_engine(sys.argv[1])); print("ready", flush=True); sys.stdin.readline()')
            process = subprocess.Popen([sys.executable, '-c', program, db_url],
                                       cwd=Path(__file__).resolve().parents[1], stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, text=True, env={**os.environ, 'PYTHONIOENCODING':'utf-8'})
            with process:
                try:
                    self.assertEqual(process.stdout.readline().strip(), 'ready')
                    with self.assertRaises(BlockingIOError):
                        claim_database(engine)
                finally:
                    process.communicate(input='exit\n', timeout=10)
            self.assertEqual(process.returncode, 0)
            with claim_database(engine):
                pass
            engine.dispose()
