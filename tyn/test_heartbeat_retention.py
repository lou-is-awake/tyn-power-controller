"""72-hour bounded retention for in-memory heartbeat diagnostics."""
import unittest
import time

from heartbeat import IndependentHeartbeat


class HeartbeatRetentionTests(unittest.TestCase):
    def make_heartbeat(self):
        return IndependentHeartbeat(object())

    def test_prunes_all_diagnostic_series_at_72_hour_boundary(self):
        hb = self.make_heartbeat()
        cutoff = 10_000.0
        hb.deadlines = [cutoff - 0.001, cutoff, cutoff + 1]
        hb.scheduled_deadlines = [cutoff - 0.001, cutoff, cutoff + .9]
        hb.periodic_lateness = [1.0, 2.0, 3.0]
        hb.executions = [cutoff - 1, cutoff, cutoff + 1]
        hb.safe_verifications = [
            {'verified_monotonic': cutoff - 2,
             'observed_complete_monotonic': cutoff - 1, 'reason': 'old'},
            {'verified_monotonic': cutoff - .1,
             'observed_complete_monotonic': cutoff + .1, 'reason': 'old verify'},
            {'verified_monotonic': cutoff + .2,
             'observed_complete_monotonic': cutoff + .3, 'reason': 'boundary'},
        ]
        hb.missed = 12
        hb.last_error = 'TimeoutError'

        hb._prune_diagnostics(cutoff + hb.DIAGNOSTIC_RETENTION_SECONDS)

        self.assertEqual(hb.deadlines, [cutoff, cutoff + 1])
        self.assertEqual(hb.scheduled_deadlines, [cutoff, cutoff + .9])
        self.assertEqual(hb.periodic_lateness, [2.0, 3.0])
        self.assertEqual(hb.executions, [cutoff, cutoff + 1])
        self.assertEqual([x['reason'] for x in hb.safe_verifications], ['boundary'])
        self.assertEqual((hb.missed, hb.last_error), (12, 'TimeoutError'))

    def test_event_bursts_are_bounded_without_periodic_samples(self):
        hb = self.make_heartbeat()
        now = 300_000.0
        hb.executions = [now - hb.DIAGNOSTIC_RETENTION_SECONDS - 1]
        hb.executions.extend(now - 100 + i * .01 for i in range(10_000))
        hb.safe_verifications = [
            {'verified_monotonic': now - 100 + i * .01,
             'observed_complete_monotonic': now - 100 + i * .01,
             'reason': str(i)} for i in range(10_000)]

        hb._prune_diagnostics(now)

        self.assertEqual(len(hb.executions), 10_000)
        self.assertEqual(len(hb.safe_verifications), 10_000)
        self.assertEqual(hb.deadlines, [])
        self.assertEqual(hb.scheduled_deadlines, [])
        self.assertEqual(hb.periodic_lateness, [])
        hb._prune_diagnostics(now + hb.DIAGNOSTIC_RETENTION_SECONDS + 1)
        self.assertEqual(hb.executions, [])
        self.assertEqual(hb.safe_verifications, [])

    def test_check_paths_prune_after_critical_and_periodic_checks(self):
        class Controller:
            safety_verified_at=None
            safety_pending=True
            last_safety_cause='retention test'
            def heartbeat_check(self, now):
                self.safety_verified_at=now
                self.safety_pending=False

        hb=IndependentHeartbeat(Controller())
        now=time.monotonic()
        old=now-hb.DIAGNOSTIC_RETENTION_SECONDS-1
        hb.executions=[old]
        hb.safe_verifications=[{'verified_monotonic':old,
            'observed_complete_monotonic':old,'reason':'expired'}]
        hb.deadlines=[old]
        hb.scheduled_deadlines=[old]
        hb.periodic_lateness=[0.]

        hb._check(periodic=False)
        self.assertEqual(len(hb.executions),1)
        self.assertEqual([row['reason'] for row in hb.safe_verifications],['retention test'])
        self.assertEqual(hb.deadlines,[])
        self.assertEqual(hb.scheduled_deadlines,[])
        self.assertEqual(hb.periodic_lateness,[])

        scheduled=time.monotonic()
        hb._check(periodic=True,scheduled_deadline=scheduled)
        self.assertEqual(len(hb.deadlines),1)
        self.assertEqual(len(hb.scheduled_deadlines),1)
        self.assertEqual(len(hb.periodic_lateness),1)
        self.assertEqual(hb.scheduled_deadlines,[scheduled])
        self.assertEqual(len(hb.executions),2)

    def test_inactive_periodic_check_does_not_append_partial_diagnostics(self):
        class Controller:
            def heartbeat_check(self, now):raise AssertionError('inactive check ran')

        hb=IndependentHeartbeat(Controller())
        hb.set_active(False)
        hb._check(periodic=True,scheduled_deadline=time.monotonic())
        self.assertEqual(hb.deadlines,[])
        self.assertEqual(hb.scheduled_deadlines,[])
        self.assertEqual(hb.periodic_lateness,[])
        self.assertEqual(hb.executions,[])

    def test_no_expired_data_keeps_existing_history_objects(self):
        hb=self.make_heartbeat()
        now=time.monotonic()
        hb.deadlines=[now]
        hb.scheduled_deadlines=[now]
        hb.periodic_lateness=[.1]
        hb.executions=[now]
        hb.safe_verifications=[{'verified_monotonic':now,
            'observed_complete_monotonic':now,'reason':'recent'}]
        refs=tuple(id(series) for series in (hb.deadlines,hb.scheduled_deadlines,
            hb.periodic_lateness,hb.executions,hb.safe_verifications))

        hb._prune_diagnostics(now)

        self.assertEqual(refs,tuple(id(series) for series in (hb.deadlines,
            hb.scheduled_deadlines,hb.periodic_lateness,hb.executions,
            hb.safe_verifications)))


if __name__ == '__main__':
    unittest.main()
