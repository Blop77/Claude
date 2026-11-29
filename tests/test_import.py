"""Importer checks: bad rows from real-world CSVs are skipped, never guessed."""
import csv
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
spec = importlib.util.spec_from_file_location("import_catalog", ROOT / "scripts" / "import_catalog.py")
imp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(imp)

from matcher import Catalog  # noqa: E402


def write_csv(rows):
    f = tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, newline="", encoding="utf-8")
    w = csv.DictWriter(f, fieldnames=list(rows[0]))
    w.writeheader()
    w.writerows(rows)
    f.close()
    return f.name


class PackAndPrice(unittest.TestCase):
    def test_pack_sizes(self):
        self.assertEqual(imp.pack_units("10's"), 10)
        self.assertEqual(imp.pack_units("1 x 10"), 10)
        self.assertEqual(imp.pack_units("2x15 Tablets"), 30)
        self.assertIsNone(imp.pack_units("0's"))
        self.assertIsNone(imp.pack_units("10 or 15"))
        self.assertIsNone(imp.pack_units(""))

    def test_prices(self):
        self.assertEqual(imp.price("1,234.50"), 1234.5)
        self.assertEqual(imp.price("₹ 30"), 30)
        for bad in ("", "0", "-5", "nan", "inf", "N/A"):
            self.assertIsNone(imp.price(bad), bad)


class Brands(unittest.TestCase):
    def test_bad_rows_skipped(self):
        base = {"brand": "Glycomet 500", "salts": "metformin", "strengths": "500 mg", "form": "tablet",
                "pack_units": "20", "mrp": "30", "source": "pack"}
        rows = [base,
                dict(base, brand="Zero Pack", pack_units="0"),
                dict(base, brand="No Price", mrp=""),
                dict(base, brand="Bad Form", form="syrup"),
                dict(base, brand="Mismatch", salts="a + b", strengths="5 mg")]
        out, skipped = imp.load_brands(write_csv(rows))
        self.assertEqual([b["brand"] for b in out], ["Glycomet 500"])
        self.assertEqual(sorted(skipped), ["Bad Form", "Mismatch", "No Price", "Zero Pack"])


class CatalogGuard(unittest.TestCase):
    def test_unpriced_rows_cannot_crash_matching(self):
        good = {"brand": "Telma 40", "salts": [{"name": "telmisartan", "strength": "40 mg"}],
                "form": "tablet", "pack_units": 15, "mrp": 200}
        cat = Catalog({"brands": [dict(good, brand="Broken 40", pack_units=0), good],
                       "generics": [{"name": "Telmisartan 40 mg", "salts": good["salts"], "form": "tablet",
                                     "pack_units": 0, "mrp": 10}]})
        result = cat.analyse([{"query": "telma 40", "units": 30}])
        self.assertEqual(result["items"][0]["status"], "no_generic")


if __name__ == "__main__":
    unittest.main()
