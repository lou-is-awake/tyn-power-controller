"""Canonical two-decimal command and tolerant positive readback tests."""
import unittest
import time
from dataclasses import replace
from types import SimpleNamespace

from executor import Controller, DispatchSettings
from runtime_types import Fake, Journal, SAFE, Target


def controller():
    return Controller(Fake(), Journal(':memory:'), lambda: 1800000015,
                      lambda: None, SimpleNamespace(), None)


def settings(export=10.0):
    return DispatchSettings(30, 16.8, 19.2, 12, 12, export, .98, .98,
                            .99, 91.4, .01)


class FractionalActuatorPrecision(unittest.TestCase):
    def test_writes_use_canonical_two_decimal_targets(self):
        c = controller()
        c._apply(Target('sell', 7.687, 7.684, 12.0, 8.5), lambda: True)
        self.assertEqual(c.dev.values['export'], 7.69)
        self.assertEqual(c.dev.values['pcs'], 7.68)
        self.assertIn(('export', 7.69), c.dev.log)
        self.assertIn(('pcs', 7.68), c.dev.log)

    def test_canonicalization_never_rounds_past_configured_export_cap(self):
        for cap, requested in ((7.684, 7.684), (7.686, 7.686)):
            c = Controller(Fake(), Journal(':memory:'), lambda: 1800000015,
                           lambda: None, SimpleNamespace(), settings(cap))
            c._apply(Target('sell', requested, 12.0, 16.8, 8.5), lambda: True)
            self.assertEqual(c.dev.values['export'], 7.68)
            self.assertLessEqual(c.dev.values['export'], cap)
        native_capped = controller()._canonical_target(
            Target('sell', 7.686, 12.0, 16.8, 8.5), {'export': 7.686})
        self.assertEqual(native_capped.export, 7.68)
        c = Controller(Fake(), Journal(':memory:'), lambda: 1800000015,
                       lambda: None, SimpleNamespace(), settings())
        with self.assertRaisesRegex(ValueError, 'below actuator command resolution'):
            c._apply(Target('sell', .004, 12.0, 16.8, 8.5), lambda: True)
        self.assertEqual(c.dev.log, [])

    def test_fixed_safe_and_disarm_ignore_lower_economic_dispatch_caps(self):
        d = DispatchSettings(30, 10, 10, 8, 8, 6, .98, .98, .99,
                             91.4, .01)
        c = Controller(Fake(), Journal(':memory:'), lambda: 1800000015,
                       lambda: None, SimpleNamespace(), d)
        c.dev.values.update(mode='sell', export=5.0, pcs=8.0,
                            charge=8.0, discharge=8.0)
        self.assertTrue(c.release())
        self.assertTrue(c.released)
        for key, value in (('mode', SAFE.mode), ('export', SAFE.export),
                           ('pcs', SAFE.pcs), ('charge', SAFE.charge),
                           ('discharge', SAFE.discharge)):
            self.assertEqual(c.dev.values[key], value)
        writes = list(c.dev.log)
        c.tick()
        self.assertEqual(c.dev.log, writes)

    def test_readback_within_tolerance_but_over_physical_cap_is_rejected(self):
        c = Controller(Fake(), Journal(':memory:'), lambda: 1800000015,
                       lambda: None, SimpleNamespace(), settings(7.684))
        target = c._canonical_target(Target('sell', 7.684, 12.0, 16.8, 8.5))
        self.assertEqual(target.export, 7.68)
        c.dev.values.update(mode='sell', export=7.69, pcs=12.0,
                            charge=16.8, discharge=8.5)
        self.assertFalse(c._actual_matches_target(target))

        class AboveCapGateway(Fake):
            def write(self, key, value):
                super().write(key, value)
                if key == 'export' and value == 7.68:
                    self.values[key] = 7.69

        c = Controller(AboveCapGateway(), Journal(':memory:'), lambda: 1800000015,
                       lambda: None, SimpleNamespace(), settings(7.684))
        with self.assertRaisesRegex(RuntimeError, 'exceeds hard cap export'):
            c._apply(Target('sell', 7.684, 12.0, 16.8, 8.5), lambda: True)

    def test_native_resolver_target_uses_rounding_without_treating_it_as_cap(self):
        from test_independent_safety import active_runtime
        import executor as executor_module
        for native_limit, expected in ((7.687, 7.69), (7.684, 7.68)):
            _, app = active_runtime()
            try:
                app.safety_heartbeat.stop()
                c = app.ctrl
                observe = c.observe
                c.observe = lambda: replace(observe(), glide_enabled=False)
                original_decide = executor_module.decide
                def fractional_native_decision(*args, **kwargs):
                    plan, decision = original_decide(*args, **kwargs)
                    return plan, replace(decision, export_limit_kw=native_limit)
                executor_module.decide = fractional_native_decision
                try:
                    c.tick()
                finally:
                    executor_module.decide = original_decide
                self.assertEqual(c.reason, 'VALUE_EXPORT')
                self.assertEqual(c.last_intended_target.export, expected)
                self.assertIn(('export', expected), c.dev.log)
            finally:
                if not app.closed:
                    app.stop()

    def test_inclusive_positive_tolerance_and_rejections(self):
        c = controller()
        target = Target('sell', 7.69, 7.68, 12.0, 8.5)
        for export, pcs in ((7.70, 7.67), (7.68, 7.69)):
            c.dev.values.update(mode='sell', export=export, pcs=pcs,
                                charge=12.0, discharge=8.5)
            self.assertTrue(c._actual_matches_target(target), (export, pcs))
        for export, pcs in ((7.71, 7.68), (7.69, 7.66)):
            c.dev.values.update(mode='sell', export=export, pcs=pcs,
                                charge=12.0, discharge=8.5)
            self.assertFalse(c._actual_matches_target(target), (export, pcs))

    def test_mode_and_zero_remain_exact_and_integer_commands_match(self):
        c = controller()
        target = Target('sell', 10.0, 12.0, 16.8, 0.0)
        c.dev.values.update(mode='sell', export=10.0, pcs=12.0,
                            charge=16.8, discharge=0.0)
        self.assertTrue(c._actual_matches_target(target))
        c.dev.values['mode'] = 'self'
        self.assertFalse(c._actual_matches_target(target))
        c.dev.values['mode'] = 'sell'
        c.dev.values['discharge'] = 0.01
        self.assertFalse(c._actual_matches_target(target))

    def test_safe_requires_exact_zero_export(self):
        c = controller()
        c.dev.values['export'] = 0.01
        self.assertFalse(c._actual_matches_target(Target()))

    def test_same_slot_fractional_dispatch_keeps_authority_without_safe_loop(self):
        from test_independent_safety import active_runtime
        from test_native_qualification import BASE
        from runtime import row
        _, app = active_runtime()
        self.addCleanup(lambda: None if app.closed else app.stop())
        app.safety_heartbeat.stop()
        c = app.ctrl
        observe = c.observe
        c.observe = lambda: replace(observe(), glide_enabled=False)
        target = Target('sell', 7.687, 7.684, 12.0, 8.5)
        chosen = [target]
        c._resolve_impl = lambda p, t, slot, **kwargs: (
            chosen[0], 'VALUE_EXPORT', slot + 300)
        c.tick()
        self.assertTrue(c.armed)
        self.assertEqual(c.last_intended_target.export, 7.69)
        self.assertEqual(c.last_intended_target.pcs, 7.68)
        self.assertIn(('export', 7.69), c.dev.log)
        self.assertIn(('pcs', 7.68), c.dev.log)
        self.assertIsNotNone(c.authorization)
        self.assertEqual(c.authorization.target, c.last_intended_target)
        safe_writes = sum(1 for key, value in c.dev.log if key == 'export' and value == 0.0)
        safe_mode_writes = sum(1 for key, value in c.dev.log
                               if key == 'mode' and value == 'self')
        safety_attempts = c.safety_attempts
        prior_safe_cause = c.last_safety_cause
        # Simulate the gateway's rounded positive readback, then repeat heartbeat
        # and dispatch within the same authority slot.
        c.dev.values['export'] = 7.70
        c.dev.values['pcs'] = 7.69
        c.mark_runtime_progress()
        self.assertTrue(c.heartbeat_check(time.monotonic()))
        for offset in (30, 35, 40):
            now = BASE + offset
            app.step(now, [('pv', row(now, 2000, 'W')),
                           ('load', row(now, 400, 'W')),
                           ('soc', row(now, 70, '%'))])
            self.assertTrue(c.armed, (c.reason, c.last_safety_cause,
                                      c.last_dispatch_error, c.dev.log[-12:]))
            self.assertFalse(c.safety_pending)
            self.assertEqual(c.last_intended_target.export, 7.69)
            self.assertNotEqual(c.reason, 'SAFE_VERIFIED')
            self.assertEqual(c.last_safety_cause, prior_safe_cause)
            self.assertEqual(c.safety_attempts, safety_attempts)
            self.assertEqual(sum(1 for key, value in c.dev.log
                                 if key == 'export' and value == 0.0), safe_writes)
            self.assertEqual(sum(1 for key, value in c.dev.log
                                 if key == 'mode' and value == 'self'), safe_mode_writes)
        self.assertEqual(sum(1 for key, value in c.dev.log
                             if key == 'export' and value == 0.0), safe_writes)
        chosen[0] = Target('sell', 7.684, 7.684, 12.0, 8.5)
        now = BASE + 45
        app.step(now, [('pv', row(now, 2000, 'W')),
                       ('load', row(now, 400, 'W')),
                       ('soc', row(now, 70, '%'))])
        self.assertEqual(c.last_intended_target.export, 7.68)
        self.assertIn(('export', 7.68), c.dev.log)

    def test_heartbeat_rejects_mode_zero_and_two_cent_mismatches(self):
        from test_independent_safety import active_runtime
        targets = (Target('sell', 7.69, 12.0, 16.8, 0.0),)
        mutations = (('mode', 'buy'), ('discharge', 0.01), ('export', 7.71))
        for target in targets:
            for key, value in mutations:
                _, app = active_runtime()
                try:
                    app.safety_heartbeat.stop()
                    c = app.ctrl
                    observe = c.observe
                    c.observe = lambda: replace(observe(), glide_enabled=False)
                    c._resolve_impl = lambda p, t, slot, selected=target, **kwargs: (
                        selected, 'VALUE_EXPORT', slot + 300)
                    c.tick()
                    self.assertIsNotNone(c.authorization)
                    self.assertEqual(c.authorization.target, c.last_intended_target)
                    c.dev.values[key] = value
                    c.mark_runtime_progress()
                    self.assertTrue(c.heartbeat_check(time.monotonic()))
                    self.assertFalse(c.armed, (key, value, c.reason))
                    self.assertEqual(c.reason, 'SAFE_VERIFIED')
                    self.assertEqual(c.dev.values['export'], 0.0)
                finally:
                    if not app.closed:
                        app.stop()

    def test_invalid_glide_never_resolves_or_dispatches_sale(self):
        from test_independent_safety import active_runtime
        _, app = active_runtime()
        try:
            app.safety_heartbeat.stop()
            c = app.ctrl
            observe = c.observe
            c.observe = lambda: replace(observe(), schedule_valid=False, floor=.01)
            calls = []
            c._resolve_impl = lambda *args, **kwargs: (
                calls.append(True) or Target('sell', 10.0, 12.0, 16.8, 8.5),
                'VALUE_EXPORT', args[2] + 300)
            before = list(c.dev.log)
            c.tick()
            self.assertEqual(calls, [])
            self.assertFalse(c.armed)
            self.assertEqual(c.reason, 'SAFE_VERIFIED')
            self.assertFalse(any(key == 'export' and value > 0
                                 for key, value in c.dev.log[len(before):]))
        finally:
            if not app.closed:
                app.stop()


if __name__ == '__main__':
    unittest.main()
