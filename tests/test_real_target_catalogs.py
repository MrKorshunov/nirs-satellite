"""Regression for the nominal selection and the 15 frozen civil catalogs."""
from collections import Counter
import json
import unittest

from experiments.cubesat6u.catalog_selection import (
    CATALOGS, LEGACY_CATALOG, NOMINAL_CATALOG, ROOT, SEEDS, SIZES, load_catalog,
)


class RealCatalogTests(unittest.TestCase):
    def setUp(self):
        self.profile = json.loads((ROOT / "inputs/physical/cubesat6u.json").read_text(encoding="utf-8"))

    def test_nominal_is_240_and_not_the_physical_rng_seed(self):
        catalog = load_catalog(NOMINAL_CATALOG, self.profile)
        self.assertEqual(len(catalog["sites"]), 240)
        self.assertEqual(catalog["seed"], 20260922)
        self.assertEqual(sum(site["value"] for site in catalog["sites"]), 11520)

    def test_all_fifteen_catalogs_and_nested_prefixes(self):
        for seed in SEEDS:
            previous = []
            for size in SIZES:
                with self.subTest(seed=seed, size=size):
                    catalog = load_catalog(CATALOGS / f"civil_{seed}_{size}.json", self.profile)
                    self.assertEqual(catalog["seed"], seed)
                    sites = catalog["sites"]
                    self.assertEqual(len(sites), size)
                    self.assertEqual(sites[:len(previous)], previous)
                    self.assertEqual(Counter(s["stratum"] for s in sites), {
                        "first6_corridor": size*2//5, "last6_corridor": size*2//5,
                        "background": size//5,
                    })
                    previous = sites

    def test_legacy_is_explicit_only(self):
        with self.assertRaises(ValueError):
            load_catalog(LEGACY_CATALOG, self.profile)
        self.assertEqual(len(load_catalog(LEGACY_CATALOG, self.profile, allow_legacy=True)["sites"]), 60)
        self.assertFalse((ROOT / "inputs/research/cubesat6u_catalog.json").exists())

    def test_main_runner_and_input_freezer_use_same_nominal(self):
        from experiments.cubesat6u.run import CATALOG
        from experiments.stage21.catalog_inputs import NOMINAL_CATALOG as FREEZER_DEFAULT
        self.assertEqual(CATALOG, NOMINAL_CATALOG)
        self.assertEqual(FREEZER_DEFAULT, NOMINAL_CATALOG)


if __name__ == "__main__":
    unittest.main()
