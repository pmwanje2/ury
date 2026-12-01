"""Run against a disposable MariaDB 11.8 container with URY_TEST_MARIADB_CONTAINER set."""
import os
import subprocess
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from uuid import uuid4

from frappe import _dict

from ury.ury.hooks import ury_pos_invoice as invoices


@unittest.skipUnless(os.environ.get("URY_TEST_MARIADB_CONTAINER"), "requires disposable MariaDB")
class ConcurrentAllowance(unittest.TestCase):
    def sql(self, statement):
        run = subprocess.run(
            ["docker", "exec", "-i", os.environ["URY_TEST_MARIADB_CONTAINER"],
             "mariadb", "--batch", "--skip-column-names"],
            input=statement, text=True, capture_output=True, timeout=15,
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        return run.stdout.strip()

    def test_waiter_sees_committed_usage_and_netted_returns(self):
        db = "ury_test_" + uuid4().hex
        self.sql("CREATE DATABASE " + db)
        self.addCleanup(self.sql, "DROP DATABASE " + db)
        use = "USE " + db + ";"
        self.sql(use + """
            CREATE TABLE tabEmployee(name varchar(40) PRIMARY KEY) ENGINE=InnoDB;
            INSERT INTO tabEmployee VALUES ('BEN');
            CREATE TABLE `tabPOS Invoice`(name varchar(40) PRIMARY KEY,
                custom_staff_beneficiary varchar(40), custom_staff_discount_amount decimal(12,2),
                is_return int, docstatus int, consolidated_invoice varchar(40),
                staff_discount_policy varchar(40), posting_date date) ENGINE=InnoDB;
            INSERT INTO `tabPOS Invoice` VALUES
                ('sale','BEN',12,0,1,'','Staff','2025-02-13'),
                ('refund','BEN',-4,1,1,'','Staff','2025-02-13'),
                ('other','OTHER',50,0,1,'','Staff','2025-02-13'),
                ('draft','BEN',60,0,0,'','Staff','2025-02-13'),
                ('consolidated','BEN',70,0,1,'C','Staff','2025-02-13'),
                ('later','BEN',80,0,1,'','Staff','2025-02-14');
        """)
        with patch.object(invoices, "frappe") as api:
            invoices._period_usage(_dict(period="Daily", name="Staff"),
                                   _dict(posting_date="2025-02-13", name="next"), "BEN")
        query, params = api.db.sql.call_args.args
        usage = query % {key: "'" + str(value) + "'" for key, value in params.items()}
        self.assertEqual(self.sql(use + usage), "8.00")
        lock = "SELECT name FROM tabEmployee WHERE name='BEN' FOR UPDATE;"
        with ThreadPoolExecutor(1) as pool:
            writer = pool.submit(self.sql, use + "BEGIN;" + lock + """
                INSERT INTO `tabPOS Invoice` VALUES ('concurrent','BEN',7,0,1,NULL,'Staff','2025-02-13');
                SELECT GET_LOCK('%s',0); SELECT SLEEP(2); COMMIT;
            """ % db)
            for _ in range(50):
                if self.sql("SELECT IS_USED_LOCK('%s')" % db) != "NULL":
                    break
                time.sleep(0.02)
            else:
                self.fail("Writer did not acquire the beneficiary lock")
            result = self.sql(use + "START TRANSACTION WITH CONSISTENT SNAPSHOT;" + lock + usage + "; COMMIT;")
            writer.result()
        self.assertEqual(result.splitlines()[-1], "15.00")
