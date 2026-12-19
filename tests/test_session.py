import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vinyl_session import (  # noqa: E402
    LEAVE_LOCK_HITS,
    LEAVE_LOCK_HITS_DISCOGS,
    REQUIRED_HITS,
    SessionState,
    is_discogs_confirmed,
    observe_detection,
)

WINDOW = 54.0  # 2 * (15 + 12), the app defaults


class IsDiscogsConfirmedTests(unittest.TestCase):
    def test_non_empty_matched_track_from_shazam(self):
        self.assertTrue(is_discogs_confirmed({"matched_track": "Dinner Plate"}, "shazam"))

    def test_album_match_with_empty_matched_track_is_not_confirmed(self):
        self.assertFalse(is_discogs_confirmed({"matched_track": ""}, "shazam"))
        self.assertFalse(is_discogs_confirmed({"matched_track": "   "}, "shazam"))
        self.assertFalse(is_discogs_confirmed({}, "shazam"))

    def test_missing_matched_track_key(self):
        self.assertFalse(is_discogs_confirmed({"title": "Hall & Nash"}, "shazam"))

    def test_none_match(self):
        self.assertFalse(is_discogs_confirmed(None, "shazam"))

    def test_local_fp_is_never_discogs_confirmed(self):
        self.assertFalse(is_discogs_confirmed({"matched_track": "Dinner Plate"}, "local_fp"))

    def test_none_matched_track_value(self):
        self.assertFalse(is_discogs_confirmed({"matched_track": None}, "shazam"))

    def test_missing_source_counts_as_non_local(self):
        self.assertTrue(is_discogs_confirmed({"matched_track": "Intro"}, None))


class ObserveTests(unittest.TestCase):
    def setUp(self):
        self.s = SessionState(WINDOW)

    def test_required_hits_is_two(self):
        self.assertEqual(REQUIRED_HITS, 2)

    def test_first_detection_of_session_is_pending(self):
        d = self.s.observe("a::x", "A", discogs_confirmed=False, now=0)
        self.assertFalse(d.confirmed)
        self.assertFalse(d.is_new)
        self.assertEqual((d.reason, d.hits), ("pending", 1))
        self.assertEqual(self.s.last_track_key, "")  # Nothing committed yet.

    def test_second_consecutive_hit_confirms(self):
        self.s.observe("a::x", "A", discogs_confirmed=False, now=0)
        d = self.s.observe("a::x", "A", discogs_confirmed=False, now=27)
        self.assertTrue(d.confirmed and d.is_new)
        self.assertEqual((d.reason, d.hits), ("repeat_hits", 2))
        self.assertEqual(self.s.last_track_key, "a::x")
        self.assertEqual(self.s.last_artist, "A")
        self.assertEqual(self.s.pending_count, 0)

    def test_pending_expires_after_window(self):
        self.s.observe("a::x", "A", discogs_confirmed=False, now=0)
        d = self.s.observe("a::x", "A", discogs_confirmed=False, now=WINDOW + 1)
        self.assertFalse(d.confirmed)
        self.assertEqual(d.hits, 1)  # Restarted, not confirmed.


    def test_discogs_confirmed_acts_immediately(self):
        d = self.s.observe("a::x", "A", discogs_confirmed=True, release_id=22896725, now=0)
        self.assertTrue(d.confirmed and d.is_new)
        self.assertEqual(d.reason, "discogs")
        self.assertEqual(self.s.lock_release_id, 22896725)
        self.assertEqual(self.s.lock_source, "detected")

    def test_discogs_confirmed_clears_pending(self):
        self.s.observe("b::y", "B", discogs_confirmed=False, now=0)
        self.s.observe("a::x", "A", discogs_confirmed=True, release_id=1, now=5)
        self.assertEqual(self.s.pending_count, 0)
        self.assertEqual(self.s.pending_key, "")

    def test_repeat_of_confirmed_track_is_not_new(self):
        self.s.observe("a::x", "A", discogs_confirmed=True, release_id=1, now=0)
        d = self.s.observe("a::x", "A", discogs_confirmed=False, now=15)
        self.assertTrue(d.confirmed)
        self.assertFalse(d.is_new)
        self.assertEqual(d.reason, "unchanged")

    def test_repeat_of_confirmed_track_clears_pending_shift(self):
        self.s.observe("a::x", "A", discogs_confirmed=True, release_id=1, now=0)
        self.s.observe("b::sample", "B", discogs_confirmed=False, now=15)  # Sample skit candidate.
        self.assertEqual(self.s.pending_key, "b::sample")
        self.s.observe("a::x", "A", discogs_confirmed=False, now=30)
        self.assertEqual(self.s.pending_key, "")
        d = self.s.observe("b::sample", "B", discogs_confirmed=False, now=45)
        self.assertFalse(d.confirmed)  # Not 2 consecutive: the real track came in between.

    def test_shift_needs_two_hits_without_discogs(self):
        # No lock yet (first track was never confirmed): 2 consecutive hits are enough (Task 2 rule).
        self.s.observe("a::x", "A", discogs_confirmed=False, now=0)
        self.s.observe("a::x", "A", discogs_confirmed=False, now=15)  # Confirmed, release unknown -> no lock.
        d1 = self.s.observe("b::y", "B", discogs_confirmed=False, now=30)
        self.assertFalse(d1.confirmed)
        self.assertEqual(self.s.last_track_key, "a::x")  # Still the old confirmed track.
        d2 = self.s.observe("b::y", "B", discogs_confirmed=False, release_id=None, now=45)
        self.assertTrue(d2.confirmed and d2.is_new)
        self.assertEqual(self.s.last_track_key, "b::y")

    def test_leaving_a_locked_release_without_discogs_needs_three_hits(self):
        # Task 4: with an active release lock, an unmatched candidate needs 3 hits, not 2.
        self.s.observe("a::x", "A", discogs_confirmed=True, release_id=1, now=0)
        self.s.observe("b::y", "B", discogs_confirmed=False, now=15)
        d2 = self.s.observe("b::y", "B", discogs_confirmed=False, now=30)
        self.assertFalse(d2.confirmed)
        self.assertEqual(self.s.last_track_key, "a::x")
        d3 = self.s.observe("b::y", "B", discogs_confirmed=False, now=45)
        self.assertTrue(d3.confirmed and d3.is_new)

    def test_confirmed_unmatched_track_clears_lock(self):
        self.s.observe("a::x", "A", discogs_confirmed=True, release_id=1, now=0)
        for t in (15, 30, 45):  # 3 hits needed to leave the lock (Task 4).
            self.s.observe("b::y", "B", discogs_confirmed=False, now=t)
        self.assertIsNone(self.s.lock_release_id)
        self.assertEqual(self.s.lock_source, "")

    def test_local_fp_style_detection_needs_two_hits(self):
        # The caller passes discogs_confirmed=is_discogs_confirmed(match, "local_fp") == False.
        flag = is_discogs_confirmed({"matched_track": "Dinner Plate"}, "local_fp")
        d1 = self.s.observe("w::dp", "W", discogs_confirmed=flag, release_id=5, now=0)
        self.assertFalse(d1.confirmed)
        d2 = self.s.observe("w::dp", "W", discogs_confirmed=flag, release_id=5, now=15)
        self.assertTrue(d2.confirmed and d2.is_new)
        self.assertEqual(self.s.lock_release_id, 5)

    def test_pending_does_not_set_lock(self):
        self.s.observe("a::x", "A", discogs_confirmed=False, release_id=9, now=0)
        self.assertIsNone(self.s.lock_release_id)
        self.assertEqual(self.s.lock_source, "")

    def test_default_clock_is_used_when_now_omitted(self):
        d = self.s.observe("a::x", "A", discogs_confirmed=False)
        self.assertFalse(d.confirmed)
        d = self.s.observe("a::x", "A", discogs_confirmed=False)
        self.assertTrue(d.confirmed)


class ManualAndResetTests(unittest.TestCase):
    def setUp(self):
        self.s = SessionState(WINDOW)

    def test_manual_click_confirms_and_locks(self):
        self.s.confirm_manual("w::dp", "W", release_id=22896725)
        self.assertEqual(self.s.last_track_key, "w::dp")
        self.assertEqual(self.s.last_artist, "W")
        self.assertEqual(self.s.lock_release_id, 22896725)
        self.assertEqual(self.s.lock_source, "manual")

    def test_detection_of_clicked_track_is_not_new(self):
        self.s.confirm_manual("w::dp", "W", release_id=1)
        d = self.s.observe("w::dp", "W", discogs_confirmed=False, now=0)
        self.assertTrue(d.confirmed)
        self.assertFalse(d.is_new)  # No double scrobble on top of the click.

    def test_manual_click_clears_pending(self):
        self.s.observe("b::y", "B", discogs_confirmed=False, now=0)
        self.s.confirm_manual("w::dp", "W", release_id=1)
        self.assertEqual(self.s.pending_count, 0)
        d = self.s.observe("b::y", "B", discogs_confirmed=False, now=5)
        self.assertFalse(d.confirmed)
        self.assertEqual(d.hits, 1)

    def test_manual_without_release_has_no_lock(self):
        self.s.confirm_manual("w::dp", "W")
        self.assertIsNone(self.s.lock_release_id)
        self.assertEqual(self.s.lock_source, "")

    def test_reset_clears_everything(self):
        self.s.confirm_manual("w::dp", "W", release_id=1)
        self.s.observe("b::y", "B", discogs_confirmed=False, now=0)
        self.s.reset()
        self.assertEqual(self.s.last_track_key, "")
        self.assertEqual(self.s.last_artist, "")
        self.assertEqual(self.s.pending_key, "")
        self.assertEqual(self.s.pending_count, 0)
        self.assertIsNone(self.s.lock_release_id)
        self.assertEqual(self.s.lock_source, "")

    def test_first_detection_after_reset_needs_confirmation_again(self):
        self.s.observe("a::x", "A", discogs_confirmed=True, release_id=1, now=0)
        self.s.reset()
        d = self.s.observe("b::y", "B", discogs_confirmed=False, now=5)
        self.assertFalse(d.confirmed)


class PendingEdgeTests(unittest.TestCase):
    """These were previously indented under the __main__ guard and never ran."""

    def setUp(self):
        self.s = SessionState(WINDOW)

    def test_second_hit_exactly_at_window_edge_confirms(self):
        self.s.observe("a::x", "A", discogs_confirmed=False, now=0)
        d = self.s.observe("a::x", "A", discogs_confirmed=False, now=WINDOW)
        self.assertTrue(d.confirmed)

    def test_different_key_replaces_pending(self):
        self.s.observe("a::x", "A", discogs_confirmed=False, now=0)
        d = self.s.observe("b::y", "B", discogs_confirmed=False, now=10)
        self.assertFalse(d.confirmed)
        self.assertEqual(self.s.pending_key, "b::y")
        d = self.s.observe("a::x", "A", discogs_confirmed=False, now=20)
        self.assertFalse(d.confirmed)  # A/B/A is not 2 consecutive.
        self.assertEqual(d.hits, 1)

    def test_miss_breaks_the_chain(self):
        self.s.observe("a::x", "A", discogs_confirmed=False, now=0)
        self.s.observe_miss()
        d = self.s.observe("a::x", "A", discogs_confirmed=False, now=15)
        self.assertFalse(d.confirmed)
        self.assertEqual(d.hits, 1)


class AlbumLockTests(unittest.TestCase):
    def setUp(self):
        self.s = SessionState(WINDOW)
        self.s.observe("w::dp", "W", discogs_confirmed=True, release_id=1, now=0)  # Locked on release 1.

    def test_constants(self):
        self.assertEqual((LEAVE_LOCK_HITS_DISCOGS, LEAVE_LOCK_HITS), (2, 3))

    def test_is_leaving_lock(self):
        self.assertFalse(self.s.is_leaving_lock(1))
        self.assertFalse(self.s.is_leaving_lock("1"))  # int/str ids compare equal.
        self.assertTrue(self.s.is_leaving_lock(2))
        self.assertTrue(self.s.is_leaving_lock(None))

    def test_no_lock_means_never_leaving(self):
        fresh = SessionState(WINDOW)
        self.assertFalse(fresh.is_leaving_lock(None))
        self.assertFalse(fresh.is_leaving_lock(5))
        self.assertEqual(fresh.required_hits(False, None), REQUIRED_HITS)

    def test_track_change_inside_locked_release_is_still_instant(self):
        d = self.s.observe("w::rt", "W", discogs_confirmed=True, release_id=1, now=15)
        self.assertTrue(d.confirmed and d.is_new)
        self.assertEqual(d.reason, "discogs")

    def test_discogs_hit_on_other_release_needs_two_hits(self):
        d1 = self.s.observe("x::t", "X", discogs_confirmed=True, release_id=2, now=15)
        self.assertFalse(d1.confirmed)
        self.assertEqual((d1.hits, d1.required), (1, 2))
        self.assertEqual(self.s.lock_release_id, 1)  # Lock untouched while pending.
        self.assertEqual(self.s.last_track_key, "w::dp")
        d2 = self.s.observe("x::t", "X", discogs_confirmed=True, release_id=2, now=30)
        self.assertTrue(d2.confirmed and d2.is_new)
        self.assertEqual(self.s.lock_release_id, 2)

    def test_unmatched_candidate_needs_three_hits(self):
        d1 = self.s.observe("s::skit", "S", discogs_confirmed=False, now=15)
        d2 = self.s.observe("s::skit", "S", discogs_confirmed=False, now=30)
        self.assertFalse(d1.confirmed or d2.confirmed)  # Two samples no longer break the lock.
        self.assertEqual((d2.hits, d2.required), (2, 3))
        self.assertEqual(self.s.last_track_key, "w::dp")
        d3 = self.s.observe("s::skit", "S", discogs_confirmed=False, now=45)
        self.assertTrue(d3.confirmed and d3.is_new)
        self.assertEqual(d3.hits, 3)
        self.assertIsNone(self.s.lock_release_id)

    def test_three_hit_chain_is_broken_by_miss_or_other_key(self):
        self.s.observe("s::skit", "S", discogs_confirmed=False, now=15)
        self.s.observe("s::skit", "S", discogs_confirmed=False, now=30)
        self.s.observe_miss()
        d = self.s.observe("s::skit", "S", discogs_confirmed=False, now=45)
        self.assertFalse(d.confirmed)
        self.assertEqual(d.hits, 1)

    def test_returning_to_locked_track_clears_pending_leave(self):
        self.s.observe("s::skit", "S", discogs_confirmed=False, now=15)
        self.s.observe("s::skit", "S", discogs_confirmed=False, now=30)
        d = self.s.observe("w::dp", "W", discogs_confirmed=True, release_id=1, now=45)
        self.assertTrue(d.confirmed and not d.is_new)
        self.assertEqual(self.s.pending_count, 0)

    def test_local_fp_style_hit_on_other_release_needs_three(self):
        for i, t in enumerate((15, 30)):
            self.assertFalse(self.s.observe("x::t", "X", discogs_confirmed=False, release_id=2, now=t).confirmed)
        self.assertTrue(self.s.observe("x::t", "X", discogs_confirmed=False, release_id=2, now=45).confirmed)

    def test_manual_lock_is_protected_too(self):
        self.s.confirm_manual("w::rt", "W", release_id=1)
        d = self.s.observe("s::skit", "S", discogs_confirmed=False, now=0)
        d = self.s.observe("s::skit", "S", discogs_confirmed=False, now=15)
        self.assertFalse(d.confirmed)

    def test_pending_window_still_expires_when_leaving_lock(self):
        self.s.observe("s::skit", "S", discogs_confirmed=False, now=15)
        self.s.observe("s::skit", "S", discogs_confirmed=False, now=30)
        d = self.s.observe("s::skit", "S", discogs_confirmed=False, now=30 + WINDOW + 1)
        self.assertFalse(d.confirmed)
        self.assertEqual(d.hits, 1)


class NonDiscogsBlockTests(unittest.TestCase):
    """Matches not in the Discogs collection must never confirm, scrobble, log, or learn."""

    HALL_NASH = {"id": 22896725, "matched_track": "Intro"}

    def setUp(self):
        self.s = SessionState(WINDOW)

    def test_unmatched_track_never_confirms_even_after_many_hits(self):
        for t in (0, 15, 30, 45, 60):
            d = observe_detection(self.s, "pbp::nwo", "Project Baby Pop", None, "shazam", now=t)
            self.assertFalse(d.confirmed)
            self.assertFalse(d.is_new)
            self.assertEqual(d.reason, "not_in_discogs")

    def test_two_consecutive_unmatched_hits_do_not_scrobble(self):
        # The exact failure: Shazam returns the Hall & Nash intro as a non-Discogs track twice in a row.
        observe_detection(self.s, "pbp::nwo", "Project Baby Pop", None, "shazam", now=0)
        d = observe_detection(self.s, "pbp::nwo", "Project Baby Pop", None, "shazam", now=15)
        self.assertFalse(d.confirmed)
        self.assertFalse(d.is_new)
        self.assertEqual(self.s.last_track_key, "")
        self.assertEqual(self.s.lock_release_id, None)

    def test_album_only_match_without_track_title_is_blocked(self):
        d = observe_detection(
            self.s, "hn::x", "Hall & Nash", {"id": 1, "matched_track": ""}, "shazam", now=0
        )
        self.assertFalse(d.is_new)
        self.assertEqual(d.reason, "not_in_discogs")

    def test_local_fp_match_in_collection_needs_two_hits_then_confirms(self):
        d1 = observe_detection(self.s, "hn::intro", "Hall & Nash", self.HALL_NASH, "local_fp", now=0)
        self.assertFalse(d1.confirmed)
        self.assertEqual((d1.reason, d1.hits, d1.required), ("pending", 1, 2))
        d2 = observe_detection(self.s, "hn::intro", "Hall & Nash", self.HALL_NASH, "local_fp", now=15)
        self.assertTrue(d2.confirmed and d2.is_new)
        self.assertEqual(d2.reason, "repeat_hits")
        self.assertEqual(self.s.lock_release_id, 22896725)

    def test_local_fp_without_collection_match_is_blocked(self):
        for t in (0, 15, 30):
            d = observe_detection(self.s, "hn::intro", "Hall & Nash", None, "local_fp", now=t)
            self.assertFalse(d.is_new)
            self.assertEqual(d.reason, "not_in_discogs")

    def test_unmatched_hit_clears_a_pending_candidate(self):
        # A non-Discogs sample between two Discogs hits must break the consecutive chain.
        other = {"id": 2, "matched_track": "Loganberry"}
        self.s.confirm_manual("hn::intro", "Hall & Nash", release_id=22896725)
        self.assertFalse(observe_detection(self.s, "a::x", "A", other, "shazam", now=0).confirmed)
        observe_detection(self.s, "pbp::nwo", "Project Baby Pop", None, "shazam", now=15)
        self.assertEqual(self.s.pending_count, 0)
        d = observe_detection(self.s, "a::x", "A", other, "shazam", now=30)
        self.assertFalse(d.confirmed)
        self.assertEqual(d.hits, 1)

    def test_discogs_matched_track_confirms_instantly_and_is_new(self):
        d = observe_detection(self.s, "hn::intro", "Hall & Nash", self.HALL_NASH, "shazam", now=0)
        self.assertTrue(d.confirmed and d.is_new)
        self.assertEqual(d.reason, "discogs")
        self.assertEqual(self.s.lock_release_id, 22896725)

    def test_manual_click_still_confirms_after_unmatched_detection(self):
        observe_detection(self.s, "pbp::nwo", "Project Baby Pop", None, "shazam", now=0)
        self.s.confirm_manual("hn::intro", "Hall & Nash", release_id=22896725)
        self.assertEqual(self.s.last_track_key, "hn::intro")
        self.assertEqual(self.s.lock_source, "manual")


class HardLockTests(unittest.TestCase):
    """Phase 1 picker lock: a locked release refuses every other release, with no side effects."""

    BOOTLEG = {"id": 900, "matched_track": "Schism"}  # Pepsi Challenge Vol. 1 (the locked release)
    STUDIO = {"id": 100, "matched_track": "Schism"}  # Studio album that also has a "Schism"

    def setUp(self):
        self.s = SessionState(WINDOW)
        self.s.set_hard_lock(900, "tool::schism", "Tool")

    def test_set_hard_lock_locks_and_reports_manual_source(self):
        self.assertTrue(self.s.hard_lock)
        self.assertEqual(self.s.lock_release_id, 900)
        self.assertEqual(self.s.lock_source, "manual")

    def test_miss_under_lock_keeps_pending_hit(self):
        # Pepsi Challenge case: a LocalFP hit on the locked release, then Shazam returns nothing, then the hit again.
        self.s.observe("tool::forty six", "Tool", discogs_confirmed=False, release_id=900, now=0)
        self.s.observe_miss()
        d = self.s.observe("tool::forty six", "Tool", discogs_confirmed=False, release_id=900, now=27)
        self.assertTrue(d.confirmed and d.is_new)
        self.assertEqual(d.hits, 2)

    def test_miss_while_unlocked_still_clears_pending_hit(self):
        s = SessionState(WINDOW)  # No lock: the existing rule holds.
        s.observe("tool::forty six", "Tool", discogs_confirmed=False, release_id=900, now=0)
        s.observe_miss()
        d = s.observe("tool::forty six", "Tool", discogs_confirmed=False, release_id=900, now=27)
        self.assertFalse(d.confirmed)
        self.assertEqual(d.hits, 1)

    def test_other_release_is_refused_with_no_side_effects(self):
        for t in (0, 15, 30, 45, 60):  # More than the 3 hits a normal lock would ever need.
            d = observe_detection(self.s, "tool::schism", "Tool", self.STUDIO, "shazam", now=t)
            self.assertFalse(d.confirmed)
            self.assertFalse(d.is_new)
            self.assertEqual(d.reason, "locked_out")
        self.assertEqual(self.s.lock_release_id, 900)
        self.assertEqual(self.s.last_track_key, "tool::schism")
        self.assertEqual(self.s.pending_count, 0)

    def test_locked_out_breaks_the_consecutive_chain(self):
        other = {"id": 100, "matched_track": "Intro"}
        observe_detection(self.s, "tool::intro", "Tool", {"id": 900, "matched_track": "Intro"}, "shazam", now=0)
        observe_detection(self.s, "tool::x", "Tool", other, "shazam", now=15)
        self.assertEqual(self.s.pending_count, 0)

    def test_same_release_track_change_is_still_instant(self):
        d = observe_detection(self.s, "tool::rt", "Tool", {"id": 900, "matched_track": "Rain"}, "shazam", now=15)
        self.assertTrue(d.confirmed and d.is_new)
        self.assertEqual(self.s.lock_release_id, 900)

    def test_local_fp_guess_on_other_release_is_refused(self):
        d = observe_detection(self.s, "tool::x", "Tool", self.STUDIO, "local_fp", now=0)
        self.assertEqual(d.reason, "locked_out")  # Under a picker lock, a learned match on another release is refused.
        self.assertEqual(self.s.lock_release_id, 900)

    def test_unmatched_detection_is_still_not_in_discogs_under_lock(self):
        d = observe_detection(self.s, "x::y", "X", None, "shazam", now=0)
        self.assertEqual(d.reason, "not_in_discogs")
        self.assertEqual(self.s.lock_release_id, 900)

    def test_stop_start_reset_keeps_the_picker_lock(self):
        self.s.reset()
        self.assertTrue(self.s.hard_lock)
        self.assertEqual(self.s.lock_release_id, 900)
        d = observe_detection(self.s, "tool::schism", "Tool", self.STUDIO, "shazam", now=0)
        self.assertEqual(d.reason, "locked_out")

    def test_release_hard_lock_restores_normal_matching(self):
        self.s.release_hard_lock()
        self.assertFalse(self.s.hard_lock)
        self.assertIsNone(self.s.lock_release_id)
        self.assertEqual(self.s.lock_source, "")
        # A different track from another release now confirms immediately, as before the lock existed.
        d1 = observe_detection(self.s, "other::rain", "Other", {"id": 100, "matched_track": "Rain"}, "shazam", now=0)
        self.assertTrue(d1.confirmed and d1.is_new)
        self.assertEqual(self.s.lock_release_id, 100)

    def test_unlock_keeps_the_last_track_as_unchanged(self):
        # The locked track stays the "current" track, so re-hearing it is not a new scrobble.
        self.s.release_hard_lock()
        d = observe_detection(self.s, "tool::schism", "Tool", self.STUDIO, "shazam", now=0)
        self.assertTrue(d.confirmed)
        self.assertFalse(d.is_new)

    def test_reset_after_unlock_clears_the_lock(self):
        self.s.release_hard_lock()
        self.s.reset()
        self.assertIsNone(self.s.lock_release_id)

    def test_stop_start_keeps_the_confirmed_track_under_lock(self):
        # Start Listening calls reset(); the locked record is still on the platter, so the track stays known.
        self.s.observe("tool::schism", "Tool", discogs_confirmed=True, release_id=900, now=0)
        self.s.reset()
        self.assertEqual(self.s.last_track_key, "tool::schism")
        self.assertTrue(self.s.hard_lock)

    def test_unlock_clears_the_confirmed_track(self):
        self.s.confirm_manual("tool::schism", "Tool", release_id=900)
        self.s.release_hard_lock()
        self.assertEqual(self.s.last_track_key, "tool::schism")  # Kept until the next detection, as before.
        self.s.reset()
        self.assertEqual(self.s.last_track_key, "")  # Not locked any more: a normal Start forgets it.

    def test_default_session_has_no_hard_lock(self):
        fresh = SessionState(WINDOW)
        self.assertFalse(fresh.hard_lock)
        d = observe_detection(fresh, "tool::schism", "Tool", self.STUDIO, "shazam", now=0)
        self.assertTrue(d.confirmed)


if __name__ == "__main__":
    unittest.main()
