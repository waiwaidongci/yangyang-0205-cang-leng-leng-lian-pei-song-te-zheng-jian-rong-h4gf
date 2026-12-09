"""每个测试使用经过播种的真实 SQLite 文件。"""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from domain.seed import samples, seed
from runtime.errors import BusinessError
from runtime.storage import connect

class Scenario(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "case.sqlite3"
        self.conn = connect(self.path)
        self.addCleanup(self.conn.close)
        self.data = samples()
        seed(self.conn)
        self.conn.commit()

    def rejects(self, handler, payload, status, role="admin"):
        with self.assertRaises(BusinessError) as raised:
            handler(self.conn, payload, role)
        self.assertEqual(raised.exception.status, status)
        return raised.exception.code
