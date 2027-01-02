import unittest
from datetime import datetime

from engine import Decision, Intent
from native_bridge import normalize_total_load_kw, require_net_plant_pv_kw, to_native_intent


class NativeBridgeContract(unittest.TestCase):
    def decision(self, intent, grid=0, ess=0, export=10):
        return Decision(intent, grid, ess, 0.1, None, "fixture", "fixture", export)

    def test_neutral_permission_and_disarmed_default(self):
        neutral = self.decision(Intent.SELF_CONSUME, export=10)
        self.assertEqual(to_native_intent(neutral, armed=True).profile,
                         "Maximum Self-consumption")
        self.assertEqual(to_native_intent(neutral, armed=True).export_limit_kw, 10)
        default = to_native_intent(neutral)
        self.assertFalse(default.actuation_authorized)
        self.assertEqual(default.export_limit_kw, 0)

    def test_buy_sell_release_and_ration_map_to_native_profiles(self):
        buy = to_native_intent(self.decision(Intent.BUY, grid=-4, ess=-3, export=0), armed=True)
        self.assertEqual(buy.profile, "Charging – PV First")
        self.assertEqual((buy.grid_import_limit_kw, buy.ess_charge_limit_kw), (4, 3))
        self.assertEqual(buy.export_limit_kw, 0)

        sell = to_native_intent(self.decision(Intent.SELL, grid=7, ess=5, export=7), armed=True)
        self.assertEqual(sell.profile, "Discharging – PV First")
        self.assertEqual((sell.export_limit_kw, sell.ess_discharge_limit_kw), (7, None))

        release = to_native_intent(self.decision(Intent.RELEASE_PV, grid=2, export=2), armed=True)
        self.assertEqual(release.profile, "Maximum Self-consumption")
        self.assertEqual(release.ess_charge_limit_kw, 0)

        ration = to_native_intent(self.decision(Intent.RATION_ESS, grid=-1, export=10), armed=True)
        self.assertEqual(ration.profile, "Maximum Self-consumption")
        self.assertEqual(ration.ess_discharge_limit_kw, 0)

    def test_malformed_or_unrecognised_intent_falls_back_zero_export(self):
        for candidate in (None, object(),
                          self.decision(Intent.SELL, grid=-1, ess=1, export=10),
                          self.decision(Intent.BUY, grid=-1, ess=1, export=0),
                          self.decision(Intent.SELF_CONSUME, export=11),
                          self.decision(Intent.RATION_ESS, grid=1, export=10),
                          self.decision(Intent.RELEASE_PV, grid=-1, export=0)):
            result = to_native_intent(candidate, armed=True)
            self.assertEqual(result.profile, "Maximum Self-consumption")
            self.assertEqual(result.export_limit_kw, 0)
            self.assertFalse(result.actuation_authorized)

    def test_auxiliary_allowance_is_applied_once_only_when_needed(self):
        self.assertAlmostEqual(normalize_total_load_kw(.8, auxiliary_w=91.4,
                                                        includes_auxiliary=False), .8914)
        self.assertEqual(normalize_total_load_kw(.8914, auxiliary_w=91.4,
                                                 includes_auxiliary=True), .8914)

    def test_pv_requires_explicit_plant_net_boundary(self):
        self.assertEqual(require_net_plant_pv_kw(2, boundary="plant_net"), 2)
        with self.assertRaises(ValueError):
            require_net_plant_pv_kw(2, boundary="gross_strings")


if __name__ == "__main__":
    unittest.main()
