"""Deterministic checks only. No browser, network, ffmpeg, or real waiting."""
from contextlib import nullcontext
import io
import json
import unittest
from unittest.mock import Mock, patch

import playback


def packet(value):
    raw = json.dumps(value).encode()
    return str(len(raw)).encode() + b":" + raw


class Screen:
    def __init__(self, change):
        self.now = 0
        self.change = change
        self.clicks = []
        self.hovers = []
        self.requests = []

    def hover(self, element):
        self.hovers.append(element)

    def request_play(self, element):
        self.requests.append(element)
        return "NotAllowedError"

    def sleep(self, seconds):
        self.now += seconds

    def command(self, name, **params):
        if name == "ElementClick":
            self.clicks.append(params["id"])
        else:
            assert name == "Navigate" and params == {"url": playback.CHANNEL}

    def sample(self, local):
        assert not local
        s = dict(state="playing", element="player", frames=self.now * 24, dropped=0,
                 at=self.now, width=1280, height=720, track=True, muted=False, infinite=True, edge=0)
        s.update(self.change(self.now))
        return s


def simulate(change, output=True):
    driver = Screen(change)
    with patch.object(playback.time, "monotonic", lambda: driver.now), \
            patch.object(playback.time, "sleep", driver.sleep), \
            patch.object(playback, "sink_running", lambda: output):
        return playback.evaluate(playback.check_channel, driver), driver


class PlaybackTests(unittest.TestCase):
    def test_real_watch_time_and_media_progress_required(self):
        data, _ = simulate(lambda t: dict(state="waiting") if 50 <= t < 60 else {})
        self.assertEqual(data["status"], "passed")
        self.assertEqual(data["stalls"], 1)
        self.assertGreaterEqual(data["progress_s"], 1800)
        self.assertGreaterEqual(data["elapsed_s"], 1810)
        self.assertGreaterEqual(data["samples"], 900)

    def test_paused_or_missing_bounded(self):
        data, screen = simulate(lambda t: dict(state="paused", play={playback.ELEMENT: "play"}))
        self.assertEqual(data["status"], "no_playback")
        self.assertEqual(screen.clicks, ["play"])
        self.assertLessEqual(screen.now, 60)
        self.assertEqual(screen.hovers, ["player"])
        data, screen = simulate(lambda t: dict(state="missing", element=None))
        self.assertEqual(data["status"], "no_visible_player")
        self.assertFalse(screen.clicks or screen.hovers or screen.requests)
        self.assertLessEqual(screen.now, 60)

    def test_visible_surface_counters_do_not_authorize_playback(self):
        data, screen = simulate(lambda _: dict(
            state="missing", element=None, covered_player=True, video_has_layout=False,
            visible_play_action=False, document_loading=True, document_interactive=False,
            cover_busy=True, cover_center_inside=True, cover_sensitive_notice=False,
            media_element_error=False, cover_canvases=1, cover_images=0, cover_controls=2,
            external_script_count=41, raw_label="private control name", response_url="not retained"))
        self.assertEqual(data["status"], "no_visible_player")
        self.assertFalse(screen.clicks or screen.hovers or screen.requests)
        self.assertTrue(data["cover_busy"] and data["document_loading"])
        self.assertFalse(data["visible_play_action"])
        self.assertEqual(data["cover_canvases"], 1)
        self.assertNotIn("private control name", json.dumps(data))
        self.assertNotIn("not retained", json.dumps(data))

    def test_non_numeric_cover_diagnostics_are_not_forwarded(self):
        report = {}
        playback.describe_player(dict(state="missing", cover_controls="control text",
                                      document_loading="loading", cover_images=True, cover_canvases=-1,
                                      source="unknown label", cover_busy=123, arbitrary="private"), report)
        self.assertEqual(report, {"state": "missing"})

    def test_explicit_restriction_must_stop_before_interaction(self):
        for notice in ("rights", "region", "authorization", "browser", "unavailable"):
            data, screen = simulate(lambda t: dict(state="notice", notice=notice,
                                                  play={playback.ELEMENT: "play"}))
            self.assertEqual(data["status"], "site_" + notice)
            self.assertFalse(screen.clicks or screen.hovers or screen.requests)

    def test_empty_source_and_browser_rejection_are_distinct(self):
        empty, screen = simulate(lambda t: dict(state="paused", source="empty", ready=0))
        self.assertEqual(empty["status"], "no_media_source")
        self.assertFalse(screen.requests)
        blocked, screen = simulate(lambda t: dict(state="paused", source="attached", ready=4,
                                                  play={playback.ELEMENT: "play"}))
        self.assertEqual(screen.requests, ["player"])
        self.assertEqual(screen.clicks, ["play"])
        self.assertEqual(blocked["status"], "browser_play_denied")
        self.assertEqual(blocked["play_result"], "NotAllowedError")
        prompt, _ = simulate(lambda t: dict(state="paused", notice="prompt", ready=0))
        self.assertEqual(prompt["status"], "awaiting_user_play")

    def test_stall_progress_without_frames_and_player_switch(self):
        frozen, screen = simulate(lambda t: dict(frames=min(t, 10) * 24))
        self.assertEqual(frozen["status"], "stalled")
        self.assertLess(screen.now, 45)
        reset, _ = simulate(lambda t: dict(element="other") if t > 20 else {})
        self.assertEqual(reset["status"], "player_reset")
        background, _ = simulate(lambda t: dict(state="background"))
        self.assertEqual(background["status"], "background")

    def test_quality_failures(self):
        for state, expected in [
                (lambda t: dict(infinite=False, edge=3600), "live_timeline_unconfirmed"),
                (lambda t: dict(dropped=t * 4), "video_quality"),
                (lambda t: dict(muted=True), "audio_output_unconfirmed"),
                (lambda t: dict(track=False), "audio_output_unconfirmed")]:
            with self.subTest(reason=expected):
                self.assertEqual(simulate(state)[0]["status"], expected)
        self.assertEqual(simulate(lambda t: {}, False)[0]["status"], "audio_output_unconfirmed")

    def test_rolling_live_window_and_unmute(self):
        data, screen = simulate(lambda t: dict(infinite=False, edge=t + 5, muted=t == 0,
                                                unmute={playback.ELEMENT: "sound"} if t == 0 else None))
        self.assertEqual(screen.clicks, ["sound"])
        self.assertEqual(data["status"], "passed")

    def test_pre_roll_cannot_count_as_live(self):
        data, _ = simulate(lambda t: dict(infinite=False, edge=30, element="ad") if t < 30 else {})
        self.assertEqual(data["live_start_s"], 31)
        self.assertEqual(data["status"], "passed")
        self.assertGreaterEqual(data["elapsed_s"], 1800)

    def test_real_tone_required_even_if_track_and_sink_exist(self):
        for hits, status in [(0, "fixture_quality"), (40, "passed")]:
            driver = Mock()
            driver.sample.side_effect = [
                dict(state="paused", play={playback.ELEMENT: "button"}),
                *[dict(state="playing") for _ in range(6)],
                dict(state="ended", frames=288, dropped=1, width=1280, height=720, at=12,
                     firstMs=50, toneHits=hits, track=True),
            ]
            with patch.object(playback, "test_page", lambda: nullcontext("fixture")), \
                    patch.object(playback, "sink_running", lambda: True), \
                    patch.object(playback.time, "sleep", lambda _: None):
                self.assertEqual(playback.evaluate(playback.check_fixture, driver)["status"], status)

    def test_protocol_never_prints_raw_diagnostics(self):
        hello = packet({"marionetteProtocol": 3})
        error = packet([1, 1, {"message": "page data must not be logged"}, None])

        class Duplex(io.BytesIO):
            def write(self, _):
                pass

        session = playback.Marionette(Duplex(hello + error))
        with self.assertRaisesRegex(playback.Failure, "^failed_Navigate$"):
            session.command("Navigate", url=playback.CHANNEL)


if __name__ == "__main__":
    unittest.main()
