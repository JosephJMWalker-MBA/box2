"""End-to-end decision tests with the actual booking, kernel, floor and Director code."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import unittest

from stage_director.core import BookingSnapshot
from tools.jetson.box2_authority import (AuthorityPolicy, AuthorityState, ShowSchedule,
                                         authorities_for, resolve_mode)
from tools.jetson.box2_stage import Entry
from tools.stage_events.performer import (Evidence, Event, ExtensionReservation, FloorFrame, Journal,
                                          PerformerSessions)
from tools.stage_occupancy.policy import FloorCalibration, Observation, PersonBox

from .framing_replay import replay

UTC = timezone.utc
EPOCH = datetime(2026, 12, 21, 4, 58, tzinfo=UTC)  # Sunday, 23:58 Eastern
FLOOR = FloorCalibration("floor", ((.1, .6), (.9, .6), (.9, .96), (.1, .96)))
BODY = PersonBox(.4, .2, .2, .65)
TURNED = PersonBox(.4, .5, .2, .35)
OUTSIDE = PersonBox(.4, .1, .2, .3)


def frame(t, view="floor", people=(BODY,), moving=False, *, source="fixed", frame_id=None):
    seq = round(t * 1000) if frame_id is None and 0 <= t < 1e10 else frame_id
    return FloorFrame(t, view, people, moving, source_id=source, frame_id=seq)


def kernel(utc=EPOCH, **state):
    schedule = ShowSchedule()
    policy = AuthorityPolicy(local_recording=False, public_session_capture=False,
                             session_transcription=False)
    mode = resolve_mode({"desired": "on", **state}, utc, schedule, policy)
    return AuthorityState(mode, authorities_for(mode.mode, policy), policy, schedule)


def assignment(epoch=EPOCH, ref="A", length=600, setup_s=0, turnover_s=0):
    b = BookingSnapshot(ref, 1, epoch, epoch + timedelta(seconds=length),
                        epoch - timedelta(seconds=10), epoch + timedelta(seconds=900),
                        60, "public", True, True, True, True)
    return Evidence(b, Entry(ref, allotted_s=60, state="checked_in", source="booking"),
                    kernel(epoch), 0, authenticated=True, assigned_by="host", assigned_at=0, conflict_free=True,
                    hold_clear=True, verified_mic=True, local_listening=True, successor_waiting=False,
                    setup_s=setup_s, turnover_s=turnover_s)


def reserved(start, extra=30, seq=2):
    return ExtensionReservation("A", 1, seq, EPOCH + timedelta(seconds=start),
                                EPOCH + timedelta(seconds=start + extra), confirmed=True)


def intro(t=1, seq=1, **kwargs):
    return replace(Event("introduction", "A", 1, seq, t, "local_phrase", authenticated=True,
                         alias_match=True, confident=True), **kwargs)


def host(kind, t=1, seq=2, **kwargs):
    return replace(Event(kind, "A", 1, seq, t, "host", authenticated=True), **kwargs)


class Venue:
    def __init__(self, epoch=EPOCH, *, enabled=True, length=600, max_set_s=3600):
        self.epoch = epoch
        self.journal = Journal()
        self.session = PerformerSessions(epoch, FLOOR, self.journal, source_id="fixed",
                                         enabled=enabled, max_set_s=max_set_s)
        self.e = assignment(epoch, length=length)

    def tick(self, t, event=None, people=(BODY,), **changes):
        evidence = replace(self.e, sampled_at=t, **changes)
        return self.session.step(t, evidence, frame(t, "floor", people), event)

    def start(self, event=None):
        self.tick(0)
        self.tick(.5)
        return self.tick(1, event or intro())

    def run(self, start, end):
        for t in range(start, end + 1):
            result = self.tick(t)
        return result


class StartTests(unittest.TestCase):
    def test_no_opt_in_no_start_no_cues(self):
        for flag in (False, 1, "yes"):
            v = Venue()
            v.session = PerformerSessions(EPOCH, FLOOR, v.journal, source_id="fixed", enabled=flag)
            self.assertEqual(v.start().phase, "disabled")
            self.assertEqual(v.session.recorder.events, [])

    def test_entry_is_ready_only_and_repeated_phrase_cannot_reset_elapsed(self):
        v = Venue()
        self.assertEqual(v.tick(0).phase, "eligible")
        ready = v.tick(.5)
        self.assertEqual(ready.phase, "ready")
        self.assertFalse(ready.mic or ready.captions or ready.started)
        self.assertEqual(v.session.recorder.events, [])
        start = v.tick(1, intro())
        self.assertTrue(start.started and start.mic and start.captions)
        for t, event in enumerate((intro(), intro(3, 2), host("manual", 4, 3)), 2):
            result = v.tick(t, event)
            self.assertEqual(result.elapsed_s, t - 1)
            self.assertFalse(result.started)
        self.assertEqual(v.session.recorder.names(), ["light_on", "go"])

    def test_untrusted_premature_wrong_slot_low_confidence_and_replay(self):
        for event in (intro(ref="B"), intro(revision=2), intro(t=0), intro(t=-1),
                      intro(t=2), intro(t=float("nan")), intro(seq=True), intro(origin="chat"),
                      intro(kind="transcript"), intro(kind="manual"), intro(authenticated=False),
                      intro(confident=False), intro(alias_match=False), intro(alias_match=1),
                      host("manual", origin="audience"), host("manual", authenticated=False)):
            with self.subTest(event=event):
                v = Venue()
                self.assertEqual(v.start(event).phase, "ready")
                self.assertEqual(v.session.recorder.events, [])
        v = Venue()
        v.tick(0, intro(t=0))
        v.tick(.5)
        self.assertFalse(v.tick(1, intro()).started)
        self.assertTrue(v.tick(1.5, intro(1.5, 2)).started)

    def test_cancel_before_start_and_overlapping_queue_are_terminal(self):
        v = Venue()
        v.tick(0)
        self.assertEqual(v.tick(.5, host("cancel", .5)).phase, "ended")
        v.e = assignment(ref="B")
        v.tick(1)
        self.assertFalse(v.tick(2, intro(2, 3, ref="B")).started)
        self.assertEqual(v.session.recorder.events, [])

    def test_explicit_walkup_and_bounded_retry_manual_fallback(self):
        v = Venue()
        v.e = replace(v.e, entry=replace(v.e.entry, source="walkup"))
        v.tick(0)
        v.tick(.5)
        for t in (1, 2, 3):
            self.assertFalse(v.tick(t, intro(t, t, confident=False)).mic)
        self.assertFalse(v.tick(4, intro(4, 4)).mic)
        self.assertTrue(v.tick(5, host("manual", 5, 5)).started)
        self.assertEqual(v.session.recorder.names().count("go"), 1)
        v = Venue()
        v.e = replace(v.e, entry=replace(v.e.entry, source="walkup"), assigned_by="")
        self.assertFalse(v.start(host("manual")).mic)

    def test_separate_listening_and_caption_permissions(self):
        v = Venue()
        v.e = replace(v.e, local_listening=False)
        self.assertFalse(v.start().mic)
        # An event captured before separate permission cannot be replayed after it.
        self.assertFalse(v.tick(1.5, intro(1.25, 2), local_listening=True).started)
        self.assertTrue(v.tick(2, host("manual", 2, 3)).mic)
        v = Venue()
        k = kernel()
        v.e = replace(v.e, kernel=replace(k, authorities=replace(k.authorities, asr=False)))
        self.assertFalse(v.start().mic)
        out = v.tick(2, host("manual", 2))
        self.assertTrue(out.mic)
        self.assertFalse(out.captions)
        self.assertFalse(any("record" in n for n in v.session.recorder.names()))
        self.assertFalse(k.authorities.local_recording or k.authorities.session_capture)

    def test_ineligible_bookings_never_arm(self):
        for change in ({"slot_start_utc": EPOCH + timedelta(seconds=5)},
                       {"expires_at_utc": EPOCH}, {"issued_at_utc": EPOCH + timedelta(seconds=4)},
                       {"checked_in": False}, {"live_consent": 1}, {"tracking_consent": False},
                       {"privacy_class": "private"}, {"capture_verified": False}):
            with self.subTest(change=change):
                v = Venue()
                v.e = replace(v.e, booking=replace(v.e.booking, **change))
                self.assertEqual(v.start(host("manual")).phase, "ended")
                self.assertEqual(v.session.recorder.events, [])
        for field in ({"state": "waiting"}, {"state": "removed"}, {"ref": "B"}, {"allotted_s": 90}):
            v = Venue()
            v.e = replace(v.e, entry=replace(v.e.entry, **field))
            self.assertFalse(v.start().started)


class ClosedCase(unittest.TestCase):
    def assertClosed(self, result, v):
        self.assertEqual((result.phase, result.cue), ("ended", "clear"))
        self.assertFalse(result.mic or result.captions or result.started)
        self.assertEqual(v.session.recorder.names(), ["light_on", "go", "light_off"])
        self.assertFalse(result.illumination_on)
        self.assertEqual(result.indicator, "clear")
        self.assertEqual(v.session.indications.names()[-1], "clear")


class SafetyTests(ClosedCase):
    def test_replay_with_independent_floor_survives_face_loss_and_pauses(self):
        v = Venue()
        rows = list(replay(background=16, shirt=21))
        self.assertTrue(any(r["gated"] and r["floor"] == "occupied" for r in rows))
        for row in rows:
            t = row["t"]
            people = () if t < 23.85 else (TURNED if t >= 37.5 else BODY,)
            out = v.tick(t, intro(t) if t == 24.5 else None, people)
            if t < 24.5:
                self.assertFalse(out.mic)
            else:
                self.assertTrue(out.mic and out.captions, row)
                self.assertEqual(out.elapsed_s, t - 24.5)
        self.assertEqual(v.session.recorder.names(), ["light_on", "go"])

    def test_actual_exit_debounces_timer_but_blocks_mic_immediately(self):
        for people, delay in (((), 2), ((OUTSIDE,), .5)):
            v = Venue()
            v.start()
            self.assertFalse(v.tick(1.5, people=people).mic)
            for i in range(1, int(delay * 2) + 1):
                out = v.tick(1.5 + i / 2, people=people)
            self.assertClosed(out, v)
            self.assertFalse(v.tick(4, intro(4, 2)).started)

    def test_missing_stale_unmeasured_or_ambiguous_body_never_latches(self):
        for obs in (None, frame(2, "unknown", (BODY,)), frame(2, "floor", (), True),
                    frame(.9, "floor", (BODY,)), frame(2.1, "floor", (BODY,)),
                    frame(2, "floor", (BODY, BODY)),
                    frame(2, "floor", (replace(BODY, confidence=float("nan")),)),
                    frame(2, "floor", (replace(BODY, h=-1),))):
            v = Venue()
            v.start()
            self.assertClosed(v.session.step(2, replace(v.e, sampled_at=2), obs), v)
        v = Venue()
        v.start()
        self.assertClosed(v.tick(2.01), v)  # a fresh frame cannot cover a missing interval

    def test_frame_provenance_and_identity_cannot_be_refreshed_by_polling(self):
        for obs in (Observation(2, "floor", (BODY,)), frame(2, source="other"),
                    frame(2, "tight"), frame(2, frame_id=1000), frame(2, frame_id=999),
                    frame(1, frame_id=2000), frame(2, frame_id=True)):
            with self.subTest(obs=obs):
                v = Venue()
                v.start()
                self.assertClosed(v.session.step(2, replace(v.e, sampled_at=2), obs), v)

    def test_fresh_ticks_cannot_reuse_one_entry_frame_or_replace_assignment(self):
        v = Venue()
        v.tick(0)
        out = v.session.step(.5, replace(v.e, sampled_at=.5), frame(.5, frame_id=0), intro(.5))
        self.assertEqual(out.phase, "ended")
        self.assertFalse(out.mic)
        v = Venue()
        v.start()
        self.assertClosed(v.tick(2, assigned_at=1.5), v)

    def test_departure_before_go_invalidates_the_prior_assignment(self):
        v = Venue()
        v.tick(0)
        self.assertEqual(v.tick(.5).phase, "ready")
        v.tick(1, people=(OUTSIDE,))
        v.tick(1.5, people=(OUTSIDE,))
        v.tick(2)
        self.assertFalse(v.tick(2.5, intro(2.5)).started)
        self.assertTrue(v.tick(3, host("manual", 3), assigned_at=2.75).started)

    def test_preassigned_successor_needs_confirmation_after_clear_floor(self):
        v = Venue(length=60)
        v.start()
        v.tick(2, host("stop", 2))
        v.e = replace(assignment(EPOCH + timedelta(seconds=60), ref="B"), assigned_at=50)
        v.tick(60, people=())
        v.tick(61)
        self.assertFalse(v.tick(62, intro(62, 3, ref="B")).started)
        self.assertFalse(v.tick(63, intro(63, 4, ref="B"), assigned_at=60).started)
        v.e = replace(v.e, assigned_at=63.5)
        self.assertEqual(v.tick(64).phase, "ready")
        self.assertTrue(v.tick(65, intro(65, 5, ref="B")).started)

    def test_kernel_source_or_consent_loss_preempts_actions(self):
        k, e = kernel(), assignment()
        changes = [{"authenticated": False}, {"verified_mic": False}, {"verified_mic": "yes"},
                   {"conflict_free": False}, {"hold_clear": None}, {"assigned_by": "chat"},
                   {"entry": replace(e.entry, state="removed")}, {"kernel": None},
                   {"kernel": kernel(private=True)}, {"kernel": kernel(desired="off")},
                   {"kernel": kernel(view="privacy")}, {"kernel": kernel(view="rehearse")},
                   {"kernel": replace(k, decision=replace(k.decision, mode="unknown"))},
                   {"kernel": replace(k, decision=replace(k.decision, authorization="unknown"))},
                   {"kernel": replace(k, policy=replace(k.policy, nightly_live_stage=False))},
                   {"kernel": replace(k, authorities=replace(k.authorities, room_audio=None))},
                   {"kernel": replace(k, authorities=replace(k.authorities, broadcast_output=False))},
                   {"kernel": replace(k, decision=replace(k.decision, window=None))}]
        for field in ("live_consent", "capture_verified", "tracking_consent", "checked_in"):
            changes.append({"booking": replace(e.booking, revision=2, **{field: False})})
        for change in changes:
            with self.subTest(change=change):
                v = Venue()
                v.start()
                self.assertClosed(v.tick(2, host("extend", 2, extra_s=60), **change), v)
                self.assertFalse(v.tick(3, intro(3, 3)).mic)

    def test_expiry_missing_evidence_and_clock_regression(self):
        for sample in (None, assignment(), replace(assignment(), sampled_at=5),
                       replace(assignment(), sampled_at=float("nan"))):
            v = Venue()
            v.start()
            self.assertClosed(v.session.step(2, sample, frame(2, "floor", (BODY,))), v)
        for t in (0, float("nan"), float("inf")):
            v = Venue()
            v.start()
            self.assertClosed(v.tick(t), v)
        v = Venue()
        v.e = replace(v.e, booking=replace(v.e.booking, expires_at_utc=EPOCH + timedelta(seconds=2)))
        v.start()
        self.assertClosed(v.tick(2), v)

    def test_stop_cancel_and_kill_clear_cues_and_block_replay(self):
        for kind in ("stop", "cancel", "kill"):
            v = Venue()
            v.start()
            if kind == "kill":
                out = v.session.step(1, None, None, kill=True)
            else:
                out = v.tick(2, host(kind, 2))
            self.assertClosed(out, v)
            self.assertFalse(v.tick(3, intro(3, 4)).started)

    def test_restart_restores_no_output_and_cannot_repeat_slot(self):
        v = Venue()
        v.start()
        self.assertClosed(v.session.restart(), v)
        v.session = PerformerSessions(EPOCH, FLOOR, replace(v.journal), source_id="fixed", enabled=True)
        v.tick(1.1, people=())
        v.tick(1.5)
        self.assertFalse(v.tick(2, intro(2, 2)).mic)
        self.assertEqual(v.session.recorder.events, [])

    def test_revisions_and_immutable_slot_identity(self):
        for change in ({"revision": 1}, {"revision": 2, "expires_at_utc": EPOCH + timedelta(hours=1)},
                       {"revision": 3, "slot_end_utc": EPOCH + timedelta(hours=1)},
                       {"revision": 3, "slot_start_utc": EPOCH - timedelta(seconds=2)}):
            v = Venue()
            v.start()
            updated = replace(v.e.booking, revision=2)
            self.assertTrue(v.tick(2, booking=updated).mic)
            self.assertClosed(v.tick(3, booking=replace(updated, **change)), v)


class LeaseTests(ClosedCase):
    @staticmethod
    def lease(v, revision, issued, lifetime=10):
        return replace(v.e.booking, revision=revision, issued_at_utc=EPOCH + timedelta(seconds=issued),
                       expires_at_utc=EPOCH + timedelta(seconds=issued + lifetime))

    def venue(self, **changes):
        v = Venue()
        v.e = replace(v.e, booking=self.lease(v, 1, 0), **changes)
        return v

    def test_ten_second_leases_keep_one_countdown_and_never_borrow_turnover(self):
        v = self.venue(turnover_s=10)
        v.e = replace(v.e, booking=replace(v.e.booking, slot_end_utc=EPOCH + timedelta(seconds=75)))
        v.tick(0)
        preview = v.tick(.5)
        self.assertEqual((preview.shortened, preview.remaining_s), (False, 60))
        for t in range(1, 65):
            if t % 9 == 0:
                v.e = replace(v.e, booking=self.lease(v, v.e.booking.revision + 1, t))
            out = v.tick(t, intro() if t == 1 else None)
            self.assertTrue(out.mic and out.captions, t)
            self.assertEqual((out.started, out.elapsed_s, out.end_utc),
                             (t == 1, t - 1, EPOCH + timedelta(seconds=61)))
            self.assertEqual(out.remaining_s, max(0, 61 - t))
            if t < 61:
                self.assertEqual(v.session._hub.display_cue["remaining_s"], 61 - t)
                self.assertEqual(out.cue, "timer" if t < 46 else "wrap_soon")
            else:
                self.assertEqual(out.indicator, "wrap")
        self.assertClosed(v.tick(65), v)
        self.assertEqual(v.session.indications.names(), ["go", "clear", "wrap", "clear"])

    def test_dropped_and_late_renewals_cannot_bridge_expiry_or_revive(self):
        for arrival in (None, 10, 10.25):
            with self.subTest(arrival=arrival):
                v = self.venue()
                self.assertTrue(v.start().started)
                self.assertTrue(v.run(2, 9).mic)
                self.assertTrue(v.tick(9.75).mic)
                fresh = self.lease(v, 2, 9)
                if arrival is not None:
                    v.e = replace(v.e, booking=fresh)
                self.assertClosed(v.tick(arrival or 10), v)
                v.e = replace(v.e, booking=fresh)
                self.assertFalse(v.tick(10.5, intro(10.5, 2, revision=2)).mic)
                v.session.restart()
                self.assertFalse(v.tick(11, host("manual", 11, 3, revision=2)).started)

    def test_replacement_lease_may_shorten_and_expire_during_go(self):
        v = self.venue()
        self.assertTrue(v.start().started)
        v.e = replace(v.e, booking=self.lease(v, 2, 1.25, .5))
        self.assertTrue(v.tick(1.25).mic)
        self.assertClosed(v.tick(1.75), v)

    def test_renewal_requires_fresh_ordered_authority_for_the_same_assignment(self):
        for change in ({"revision": 1}, {"issued_at_utc": EPOCH}, {"issued_at_utc": EPOCH - timedelta(seconds=1)},
                       {"issued_at_utc": EPOCH + timedelta(seconds=9.5)},
                       {"expires_at_utc": EPOCH + timedelta(seconds=9)},
                       {"live_consent": False}, {"capture_verified": False}, {"privacy_class": "private"},
                       {"slot_end_utc": EPOCH + timedelta(seconds=601)}):
            with self.subTest(change=change):
                v = self.venue()
                v.start()
                v.run(2, 8)
                b = replace(self.lease(v, 2, 8), **change)
                self.assertClosed(v.tick(9, booking=b), v)
        for changes in ({"sampled_at": 8.75}, {"verified_mic": False}, {"hold_clear": False},
                        {"booking": None}, {"authenticated": False}):
            v = self.venue()
            v.start()
            v.run(2, 8)
            e = replace(v.e, sampled_at=9, booking=self.lease(v, 2, 9))
            self.assertClosed(v.session.step(9, replace(e, **changes), frame(9)), v)

    def test_renewal_cannot_remove_or_widen_a_permission_deadline(self):
        for new_limit in (None, 30, 11):
            v = self.venue(permission_end_utc=EPOCH + timedelta(seconds=12))
            self.assertEqual(v.start().remaining_s, 11)
            v.run(2, 8)
            v.e = replace(v.e, booking=self.lease(v, 2, 9),
                          permission_end_utc=EPOCH + timedelta(seconds=new_limit) if new_limit else None)
            end = min(new_limit or 12, 12)
            self.assertEqual(v.tick(9).end_utc, EPOCH + timedelta(seconds=end))
            self.assertTrue(v.run(10, end - 1).mic)
            self.assertClosed(v.tick(end), v)

    def test_renewal_alone_never_grants_an_increment(self):
        exact = replace(reserved(61), revision=2)
        for receipt, turnover, accepted in ((None, 9, False), (reserved(61), 9, False),
                                            (exact, 10, False), (exact, 9, True)):
            v = self.venue(turnover_s=turnover)
            v.e = replace(v.e, booking=replace(v.e.booking, slot_end_utc=EPOCH + timedelta(seconds=100)))
            v.start()
            v.run(2, 8)
            v.e = replace(v.e, booking=self.lease(v, 2, 9))
            out = v.tick(9, host("extend", 9, revision=2, extra_s=30), extension=receipt)
            self.assertEqual((out.reason, out.elapsed_s, out.remaining_s),
                             ("extended" if accepted else "extension refused", 8, 82 if accepted else 52))
            self.assertTrue(v.run(10, 18).mic)
            self.assertClosed(v.tick(19), v)  # even a confirmed extension needs continuing authority


class WatchdogTests(ClosedCase):
    def test_clock_polls_never_confirm_entry_or_refresh_a_capture(self):
        v = Venue()
        v.tick(0)
        first = v.journal.last_frame
        for i in range(1, 100):
            self.assertIsNone(v.session.watchdog(i / 100))
        self.assertEqual((v.journal.last_frame, v.session._hub.gate.policy.last_usable_t), (first, 0))
        self.assertIsNone(v.session._ready_since)
        self.assertEqual(v.session.watchdog(1).phase, "ended")
        self.assertFalse(v.tick(1, intro()).started)
        self.assertEqual(v.session.recorder.events, [])

    def test_silent_detector_expires_from_capture_even_with_faster_polls(self):
        v = Venue()
        v.start()
        # Capture at 1.25, delivery and independent authority sample at 1.75.
        self.assertTrue(v.session.step(1.75, replace(v.e, sampled_at=1.75), frame(1.25)).mic)
        for t in (1.8, 1.95, 2, 2.1, 2.249):
            self.assertIsNone(v.session.watchdog(t))
        self.assertEqual(v.session.indications.names(), ["go", "clear"])
        self.assertEqual(v.journal.last_frame[-1], 1.25)
        self.assertClosed(v.session.watchdog(2.25), v)
        self.assertFalse(v.tick(2.25, intro(2.25, 2)).mic)

    def test_authority_freshness_expires_independently_of_capture_and_lease(self):
        for poll in (False, True):
            v = Venue()
            v.start()
            self.assertTrue(v.session.step(1.75, replace(v.e, sampled_at=1.25), frame(1.75)).mic)
            self.assertIsNone(v.session.watchdog(2.249))
            self.assertClosed(v.session.watchdog(2.25) if poll else v.tick(2.251), v)

    def test_watchdog_stops_on_lease_permission_grace_or_kill_without_a_frame(self):
        for limit in ("lease", "permission", "grace", "kill"):
            with self.subTest(limit=limit):
                v = Venue()
                end = 121 if limit == "grace" else 62
                deadline = EPOCH + timedelta(seconds=end)
                if limit == "lease":
                    v.e = replace(v.e, booking=replace(v.e.booking, expires_at_utc=deadline))
                if limit == "permission":
                    v.e = replace(v.e, permission_end_utc=deadline)
                v.start()
                v.run(2, end - 1)
                self.assertEqual(v.tick(end - .25).indicator, "wrap")
                self.assertIsNone(v.session.watchdog(end - .001))
                self.assertClosed(v.session.watchdog(end, kill=limit == "kill"), v)
                self.assertFalse(v.tick(end, host("manual", end, 2)).mic)

    def test_invalid_frames_do_not_advance_accepted_capture_or_confirm_entry(self):
        for obs in (frame(.5, frame_id=0), frame(.5, source="other-generation"),
                    frame(.5, people=(replace(BODY, confidence=0),)), frame(0, frame_id=3)):
            v = Venue()
            v.tick(0)
            policy = v.session._hub.gate.policy
            out = v.session.step(.5, replace(v.e, sampled_at=.5), obs, intro(.5))
            self.assertEqual((out.phase, out.mic, policy.last_usable_t), ("ended", False, 0))
            self.assertIsNone(v.session._hub.gate.policy.last_usable_t)
            self.assertFalse(v.tick(.75, intro(.75, 2)).started)

    def test_rejected_payload_burns_identity_without_establishing_presence(self):
        v = Venue()
        v.tick(0)
        rejected = frame(.5, people=(replace(BODY, confidence=0),))
        self.assertEqual(v.session.step(.5, replace(v.e, sampled_at=.5), rejected).phase, "ended")
        self.assertEqual(v.session.step(.6, replace(v.e, sampled_at=.6), frame(.5)).phase, "ended")
        self.assertFalse(v.tick(1, intro()).mic)

    def test_clock_can_drop_illumination_but_cannot_start_wrap_indication(self):
        v = Venue()
        v.start()
        v.run(2, 60)
        v.tick(60.5)
        self.assertIsNone(v.session.watchdog(61))
        self.assertEqual(v.session.recorder.names(), ["light_on", "go", "light_off"])
        self.assertEqual(v.session.indications.names(), ["go", "clear"])
        self.assertEqual(v.tick(61.25).indicator, "wrap")

    def test_expired_on_arrival_is_never_a_fresh_replacement(self):
        for delayed in ("capture", "sample"):
            v = Venue()
            obs = frame(0 if delayed == "capture" else 1)
            e = replace(v.e, sampled_at=0 if delayed == "sample" else 1)
            self.assertEqual(v.session.step(1, e, obs).phase, "ended")
            self.assertIsNone(v.journal.last_frame)

    def test_reset_cannot_rebase_a_source_or_reuse_an_uncertain_clock(self):
        v = Venue()
        v.tick(0)
        v.tick(.5)
        v.session.restart()
        v.session = PerformerSessions(EPOCH, FLOOR, v.journal, source_id="new-generation", enabled=True)
        out = v.session.step(1, replace(v.e, sampled_at=1), frame(1, source="new-generation"))
        self.assertEqual(out.phase, "ended")
        for shift, t in ((1, 2), (0, .25), (None, 1)):
            v = Venue()
            v.tick(0)
            v.tick(.5)
            v.session.restart()
            if shift is None:
                v.journal.epoch_utc = None
            v.session = PerformerSessions(EPOCH + timedelta(seconds=shift or 0), FLOOR, v.journal,
                                          source_id="fixed", enabled=True)
            self.assertIn(v.tick(t).phase, ("ended", "disabled"))
            self.assertEqual(v.tick(3).phase, "disabled")
        v = Venue()
        v.start()
        self.assertClosed(v.session.watchdog(.5), v)
        self.assertEqual(v.tick(2).phase, "disabled")


class ClockTests(unittest.TestCase):
    def test_wrap_and_checked_in_successor_wait_for_clear_and_new_start(self):
        v = Venue(length=130)
        v.start()
        v.e = replace(v.e, successor_waiting=True)
        self.assertEqual(v.run(2, 60).phase, "active")
        self.assertEqual(v.tick(61).cue, "wrap")
        self.assertEqual(v.tick(62, host("extend", 62, extra_s=30), extension=reserved(62)).reason, "extension refused")
        self.assertEqual(v.run(63, 120).phase, "wrap")  # +59s, across midnight
        out = v.tick(121)
        self.assertTrue(out.handoff_pending)
        self.assertEqual(out.cue, "clear")
        self.assertFalse(out.mic)
        self.assertEqual(v.session.recorder.names(), ["light_on", "go", "light_off"])
        v.e = assignment(EPOCH + timedelta(seconds=130), ref="B")
        v.tick(130)
        self.assertFalse(v.tick(131, intro(131, 3, ref="B")).started)
        v.tick(132, people=())
        v.tick(133, people=())
        v.tick(134, people=())
        v.e = replace(v.e, assigned_at=134.5)
        v.tick(135)
        self.assertFalse(v.tick(136, intro(136, 4)).started)
        self.assertTrue(v.tick(137, intro(137, 5, ref="B")).started)

    def test_no_automatic_overrun_even_when_nobody_waits(self):
        v = Venue()
        v.start()
        self.assertEqual(v.run(2, 120).phase, "wrap")
        self.assertEqual(v.tick(121).phase, "ended")
        self.assertFalse(v.tick(122).mic)

    def test_extension_needs_authority_space_and_known_empty_queue(self):
        for waiting, seconds, origin in ((None, 30, "host"), (True, 30, "host"),
                                         (False, 60, "host"), (False, 30, "local_phrase"),
                                         (False, -1, "host")):
            v = Venue(length=100)
            v.start()
            event = host("extend", 2, extra_s=seconds, origin=origin)
            self.assertEqual(v.tick(2, event, successor_waiting=waiting,
                                        extension=reserved(61, seconds)).reason, "extension refused")
            self.assertEqual(v.run(3, 61).phase, "wrap")

    def test_explicit_extension_replaces_wrap_without_restarting_clock(self):
        v = Venue(length=100)
        v.start()
        v.run(2, 61)
        out = v.tick(62, host("extend", 62, extra_s=30), extension=reserved(62))
        self.assertEqual((out.reason, out.cue, out.elapsed_s), ("extended", "timer", 61))
        self.assertEqual(v.run(63, 91).phase, "active")
        self.assertEqual(v.tick(92).phase, "wrap")
        self.assertFalse(v.run(93, 100).mic)
        self.assertEqual(v.session.recorder.names().count("go"), 1)

    def test_late_start_and_grace_cannot_take_next_slot(self):
        v = Venue(length=65)
        v.start()
        self.assertEqual(v.run(2, 64).phase, "wrap")
        self.assertTrue(v.tick(65, successor_waiting=True).handoff_pending)
        v = Venue(length=60)
        v.tick(55)
        preview = v.tick(56)
        self.assertEqual((preview.phase, preview.cue, preview.remaining_s), ("ready", "shortened", 4))
        self.assertTrue(preview.shortened)
        self.assertFalse(preview.mic or preview.started)
        self.assertEqual(v.session.indications.events, [])
        late = v.tick(57, intro(57))
        self.assertTrue(late.mic)
        self.assertEqual((late.remaining_s, late.slot_left_s), (3, 3))
        self.assertEqual(late.end_utc, preview.end_utc)
        self.assertEqual(late.cue, "wrap_soon")
        self.assertEqual(v.session._hub.director.cur.expires_at, 60)
        self.assertEqual(v.session._hub.display_cue["remaining_s"], 3)
        self.assertFalse(v.run(58, 60).mic)
        self.assertEqual(v.session.indications.names(), ["go", "clear"])

    def test_exit_during_wrap_and_restart_do_not_leak_a_wrap_cue(self):
        for restart in (False, True):
            v = Venue()
            v.start()
            self.assertEqual(v.run(2, 61).cue, "wrap")
            if restart:
                result = v.session.restart()
            else:
                v.tick(62, people=(OUTSIDE,))
                result = v.tick(62.5, people=(OUTSIDE,))
            self.assertEqual(result.cue, "clear")
            self.assertFalse(result.mic or result.started)
            self.assertEqual(v.session.recorder.names(), ["light_on", "go", "light_off"])

    def test_window_tuesday_exceptions_and_dst(self):
        # A manual mode cannot extend the venue window.
        for dt in (datetime(2026, 12, 23, 3, tzinfo=UTC), datetime(2026, 12, 21, 7, tzinfo=UTC)):
            v = Venue(dt)
            v.e = replace(v.e, kernel=kernel(dt, view="stage"))
            self.assertFalse(v.start().mic)
        v = Venue()
        schedule = ShowSchedule(exceptions=(("2026-12-20", False),))
        v.e = replace(v.e, kernel=replace(v.e.kernel, schedule=schedule))
        self.assertFalse(v.start().mic)
        for epoch in (datetime(2026, 3, 8, 6, 59, 58, tzinfo=UTC),
                      datetime(2026, 11, 1, 6, 59, 58, tzinfo=UTC)):
            v = Venue(epoch)
            self.assertTrue(v.start().mic)
            self.assertFalse(v.tick(2).mic)


class ReservationTests(unittest.TestCase):
    def test_first_short_tick_is_only_a_preview_even_for_manual_start(self):
        for start in (intro(2), host("manual", 2, 1)):
            v = Venue(length=61)
            v.tick(0)
            self.assertFalse(v.tick(1).shortened)
            offer = v.tick(2, start)
            self.assertEqual((offer.cue, offer.remaining_s), ("shortened", 59))
            self.assertEqual(v.session.recorder.events, [])
            self.assertFalse(v.tick(2.25, start).started)
            self.assertFalse(v.tick(2.5, intro(2, 2)).started)  # captured before notice
            run = v.tick(3, intro(3, 3))
            self.assertEqual((run.started, run.remaining_s, run.end_utc), (True, 58, offer.end_utc))

    def test_changed_deadline_needs_another_notice_and_a_fresh_event(self):
        v = Venue(length=60)
        v.tick(50)
        v.tick(51)
        v.e = replace(v.e, booking=replace(v.e.booking, revision=2),
                      permission_end_utc=EPOCH + timedelta(seconds=56))
        out = v.tick(52, intro(52, revision=2))
        self.assertEqual((out.cue, out.remaining_s, out.started), ("shortened", 4, False))
        self.assertTrue(v.tick(53, intro(53, 2, revision=2)).started)
        self.assertFalse(v.run(54, 56).mic)

    def test_setup_and_turnover_are_reserved_separately(self):
        v = Venue()
        v.e = assignment(length=75, setup_s=5, turnover_s=10)
        v.tick(3)
        self.assertEqual(v.tick(4, intro(4)).phase, "eligible")
        start = v.tick(5, intro(5, 2))
        self.assertEqual((start.remaining_s, start.slot_left_s), (60, 70))
        self.assertFalse(start.shortened)
        self.assertEqual(v.run(6, 49).cue, "timer")
        self.assertEqual(v.tick(50).cue, "wrap_soon")
        self.assertEqual(v.run(51, 64).remaining_s, 1)
        stop = v.tick(65, host("extend", 65, 3, extra_s=30), successor_waiting=True)
        self.assertTrue(stop.handoff_pending)
        self.assertEqual((stop.phase, stop.cue, stop.indicator), ("ended", "clear", "clear"))
        self.assertEqual(v.journal.through, EPOCH + timedelta(seconds=75))
        self.assertFalse(v.tick(66, intro(66, 4)).mic)

    def test_missing_or_insufficient_capacity_never_borrows_the_next_slot(self):
        for setup, turnover in ((5, 6), (None, 1), (2, None), (0, -1), (True, 0)):
            v = Venue()
            v.e = assignment(length=70, setup_s=setup, turnover_s=turnover)
            self.assertEqual(v.start().phase, "ended")
            self.assertEqual(v.session.indications.events, [])
        v = Venue(length=60)
        v.tick(58)
        v.tick(59)
        self.assertFalse(v.tick(59.25, intro(59.25)).started)
        self.assertFalse(v.tick(60, intro(60, 2)).mic)
        self.assertEqual(v.session.recorder.events, [])

    def test_grace_ends_at_protected_turnover_and_cannot_be_extended_into_it(self):
        v = Venue()
        v.e = assignment(length=100, turnover_s=10)
        v.start()
        out = v.tick(2, host("extend", 2, extra_s=30), extension=reserved(61))
        self.assertEqual(out.reason, "extension refused")  # 91 fits gross time only
        self.assertEqual(v.run(3, 89).indicator, "wrap")
        self.assertEqual(v.session.indications.events[-1], (61, "wrap", 90))
        self.assertFalse(v.tick(90).mic)
        self.assertEqual(v.session.indications.names()[-1], "clear")

    def test_receipt_must_match_booking_revision_request_and_exact_span(self):
        valid = reserved(61)
        for receipt in (None, replace(valid, confirmed=False), replace(valid, ref="B"),
                        replace(valid, revision=2), replace(valid, request_seq=7),
                        reserved(60), reserved(62), reserved(61, 31)):
            with self.subTest(receipt=receipt):
                v = Venue()
                v.start()
                denied = v.tick(2, host("extend", 2, extra_s=30), extension=receipt)
                self.assertEqual((denied.reason, denied.remaining_s), ("extension refused", 59))
                replay = v.tick(2.5, host("extend", 2, extra_s=30), extension=valid)
                self.assertEqual(replay.remaining_s, 58.5)

    def test_reserved_increment_ends_at_exclusive_limit_and_never_restarts_go(self):
        v = Venue(length=91)
        v.start()
        out = v.tick(2, host("extend", 2, extra_s=30), extension=reserved(61))
        self.assertEqual((out.reason, out.remaining_s), ("extended", 89))
        self.assertEqual(out.end_utc, EPOCH + timedelta(seconds=91))
        self.assertEqual(v.run(3, 90).cue, "wrap_soon")
        self.assertEqual(v.tick(91).phase, "ended")
        self.assertEqual(v.session.indications.names(), ["go", "clear"])

    def test_exact_expiry_authorization_does_not_toggle_illumination(self):
        v = Venue()
        v.start()
        v.run(2, 60)
        out = v.tick(61, host("extend", 61, extra_s=30), extension=reserved(61))
        self.assertEqual((out.phase, out.remaining_s, out.elapsed_s), ("active", 30, 60))
        self.assertEqual(v.session.indications.names(), ["go", "clear"])
        self.assertEqual(v.session.recorder.names(), ["light_on", "go"])

    def test_change_to_reserved_margins_cannot_move_the_fence(self):
        v = Venue()
        v.e = assignment(length=100, turnover_s=15)
        v.start()
        out = v.tick(2, turnover_s=0, booking=replace(v.e.booking, revision=2))
        self.assertEqual((out.phase, out.indicator, out.mic), ("ended", "clear", False))
        self.assertEqual(v.session.indications.names(), ["go", "clear"])

    def test_maximum_is_bounded_and_includes_grace(self):
        for cap in (59, 3601, True, 60.5):
            with self.assertRaises(ValueError):
                Venue(max_set_s=cap)
        v = Venue(max_set_s=75)
        v.start()
        out = v.tick(2, host("extend", 2, extra_s=30), extension=reserved(61))
        self.assertEqual(out.reason, "extension refused")
        self.assertEqual(v.run(3, 75).phase, "wrap")
        self.assertEqual(v.tick(76).phase, "ended")
        v = Venue(length=4000)
        v.e = replace(v.e, booking=replace(v.e.booking, stage_seconds=3601),
                      entry=replace(v.e.entry, allotted_s=3601))
        self.assertFalse(v.start().started)

    def test_one_hour_allotment_even_if_the_reservation_has_more_space(self):
        v = Venue(length=4000)
        v.e = replace(v.e, booking=replace(v.e.booking, stage_seconds=3600,
                                          expires_at_utc=EPOCH + timedelta(seconds=4000)),
                      entry=replace(v.e.entry, allotted_s=3600))
        self.assertEqual(v.start().remaining_s, 3600)
        request = host("extend", 2, extra_s=30)
        self.assertEqual(v.tick(2, request, extension=reserved(3601)).reason, "extension refused")
        self.assertEqual(v.run(3, 3600).cue, "wrap_soon")
        self.assertEqual(v.tick(3601).phase, "ended")

    def test_semantic_acknowledgements_are_independent_of_illumination(self):
        v = Venue()
        start = v.start()
        self.assertTrue(start.illumination_on)
        self.assertEqual(start.indicator, "go")
        self.assertEqual(v.tick(1.5, intro(1.5, 2)).indicator, "go")
        active = v.tick(2)
        self.assertEqual((active.indicator, active.illumination_on), ("clear", True))
        self.assertEqual(v.run(3, 60).cue, "wrap_soon")
        wrap = v.tick(61)
        self.assertEqual((wrap.indicator, wrap.illumination_on), ("wrap", False))
        ext = v.tick(62, host("extend", 62, 3, extra_s=30), extension=reserved(62, seq=3))
        self.assertEqual((ext.indicator, ext.illumination_on), ("clear", True))
        self.assertEqual(v.session.indications.events,
                         [(1, "go", 2), (2, "clear", None), (61, "wrap", 121), (62, "clear", None)])

    def test_stop_revocation_and_restart_clear_wrap_acknowledgement(self):
        for why in ("stop", "authority", "restart"):
            v = Venue()
            v.start()
            self.assertEqual(v.run(2, 61).indicator, "wrap")
            if why == "restart":
                out = v.session.restart()
            elif why == "authority":
                out = v.tick(62, kernel=kernel(private=True))
            else:
                out = v.tick(62, host("stop", 62))
            self.assertEqual((out.indicator, out.cue, out.mic), ("clear", "clear", False))
            self.assertEqual(v.session.indications.names(), ["go", "clear", "wrap", "clear"])
