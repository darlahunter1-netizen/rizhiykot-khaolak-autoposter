"""Offline tests. No network, no Buffer, no publication, no secrets."""
from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from rizhiykot import buffer as bmod
from rizhiykot import scenes as smod
from rizhiykot.config import (
    Config,
    ConfigError,
    LOCAL_TZ,
    slot_datetimes,
    upcoming_slots,
)
from rizhiykot.state import State


class TimezoneTests(unittest.TestCase):
    def test_uses_iana_zone_not_fixed_offset(self):
        cfg = Config()
        self.assertEqual(cfg.timezone_name, "Asia/Bangkok")
        tz = cfg.tz()
        self.assertEqual(str(tz), LOCAL_TZ)

    def test_slots_are_noon_and_seven_local(self):
        tz = Config().tz()
        day = datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc)
        slots = slot_datetimes(day, tz)
        self.assertEqual([s["slot"] for s in slots], ["reel", "carousel"])
        self.assertEqual(slots[0]["local"].hour, 12)
        self.assertEqual(slots[1]["local"].hour, 19)
        self.assertEqual(slots[0]["due_at"], "2026-11-20T05:00:00Z")
        self.assertEqual(slots[1]["due_at"], "2026-11-20T12:00:00Z")

    def test_past_slots_are_never_returned(self):
        tz = Config().tz()
        # 21:00 local: both of today's slots have passed.
        now = datetime(2026, 11, 20, 14, 0, tzinfo=timezone.utc)
        slots = upcoming_slots(tz, now)
        for slot in slots:
            self.assertGreater(slot["utc"], now)
        self.assertEqual(slots[0]["local"].day, 21)

    def test_morning_run_sees_both_slots_of_the_same_day(self):
        tz = Config().tz()
        now = datetime(2026, 11, 20, 0, 30, tzinfo=timezone.utc)   # 07:30 local
        slots = upcoming_slots(tz, now)
        self.assertEqual(slots[0]["local"].day, 20)
        self.assertEqual(len([s for s in slots if s["local"].day == 20]), 2)


class IsolationTests(unittest.TestCase):
    def test_foreign_secrets_abort_the_run(self):
        cfg = Config()
        with patch.dict(os.environ, {"BUFFER_API_KEY_DATEFLOW": "x"}, clear=False):
            with self.assertRaises(ConfigError) as ctx:
                cfg.check_isolation()
        self.assertIn("isolation", str(ctx.exception).lower())

    def test_clean_environment_passes(self):
        cfg = Config()
        with patch.dict(os.environ, {}, clear=True):
            cfg.check_isolation()

    def test_publish_requires_the_buffer_key(self):
        cfg = Config(buffer_key="", buffer_org_id="o", buffer_channel_id="c")
        with self.assertRaises(ConfigError) as ctx:
            cfg.require_publish()
        self.assertIn("RIZHIYKOT_BUFFER_API_KEY", str(ctx.exception))

    def test_channel_may_come_from_the_handle(self):
        """The id is optional: the workflow can find the channel by its name.

        Without a name and without an id there is still nothing to post to, so
        that case must stay a hard error.
        """
        cfg = Config(buffer_key="k", buffer_org_id="o", buffer_channel_id="",
                     buffer_channel_name="rizhiykot.khaolak")
        cfg.require_publish()  # must not raise
        self.assertTrue(cfg.channel_is_known())

        blind = Config(buffer_key="k", buffer_org_id="o", buffer_channel_id="",
                       buffer_channel_name="")
        self.assertFalse(blind.channel_is_known())
        with self.assertRaises(ConfigError):
            blind.require_publish()

    def test_no_default_channel_is_ever_used(self):
        cfg = Config(buffer_key="k", buffer_org_id="o", buffer_channel_id="default")
        with self.assertRaises(ConfigError):
            cfg.require_publish()

    def test_redact_hides_secrets(self):
        cfg = Config(buffer_key="supersecret", telegram_token="tok", github_token="gh")
        text = cfg.redact()
        self.assertNotIn("supersecret", text)
        self.assertNotIn("tok", text.split("telegram_token=")[1][:5])
        self.assertIn("<set>", text)


class SceneTests(unittest.TestCase):
    def setUp(self):
        self.scenes = smod.load_scenes()

    def test_bank_is_complete_and_valid(self):
        self.assertEqual(len(self.scenes), 14)
        for scene_id, ok, why in smod.validate_all(self.scenes):
            self.assertTrue(ok, f"{scene_id}: {why}")

    def test_seven_reels_and_seven_carousels(self):
        self.assertEqual(sum(1 for s in self.scenes if s.kind == "reel"), 7)
        self.assertEqual(sum(1 for s in self.scenes if s.kind == "carousel"), 7)

    def test_reels_fit_the_duration_window(self):
        for scene in self.scenes:
            if scene.kind != "reel":
                continue
            seconds = scene.estimated_seconds()
            self.assertGreaterEqual(seconds, smod.MIN_SECONDS, scene.id)
            self.assertLessEqual(seconds, smod.MAX_SECONDS, scene.id)

    def test_captions_are_bilingual_and_disclose_ai(self):
        for scene in self.scenes:
            caption = scene.caption()
            self.assertIn("AI illustration", caption)
            self.assertIn("———", caption)
            self.assertRegex(caption, r"[А-Яа-я]")
            self.assertRegex(caption, r"[A-Za-z]")

    def test_price_claim_is_rejected(self):
        scene = smod.Scene(
            id="X1", kind="reel", topic="t",
            hook_ru="Цена 100 бат",
            body_ru=("Это длинное тело нужно только для того, чтобы длина озвучки заведомо превысила пятнадцать секунд и проверка остановилась именно на смысловом правиле, а не на хронометраже, который к этому тесту отношения не имеет совершенно никакого. "
                     "Цена указана здесь специально, чтобы сработала проверка."),
            cta_ru="Подпишись", hook_en="h", body_en="b", cta_en="c", illustration="i",
        )
        ok, why = smod.validate_scene(scene)
        self.assertFalse(ok)
        self.assertIn("unconfirmed shop claim", why)

    def test_stock_claim_is_rejected(self):
        scene = smod.Scene(
            id="X2", kind="reel", topic="t",
            hook_ru="Всё в наличии",
            body_ru=("Это длинное тело нужно только для того, чтобы длина озвучки заведомо превысила пятнадцать секунд и проверка остановилась именно на смысловом правиле, а не на хронометраже, который к этому тесту отношения не имеет совершенно никакого. "
                     "А ещё всё в наличии, хотя подтверждения не было."),
            cta_ru="Подпишись", hook_en="h", body_en="b", cta_en="c", illustration="i",
        )
        ok, why = smod.validate_scene(scene)
        self.assertFalse(ok)
        self.assertIn("unconfirmed shop claim", why)

    def test_missing_english_is_rejected(self):
        scene = smod.Scene(
            id="X3", kind="carousel", topic="t",
            hook_ru="Заголовок", body_ru="Тело", cta_ru="CTA",
            hook_en="", body_en="b", cta_en="c", illustration="i",
            slides_ru=["1", "2", "3", "4", "5"], slides_en=["1", "2", "3", "4", "5"],
        )
        ok, why = smod.validate_scene(scene)
        self.assertFalse(ok)
        self.assertIn("both languages", why)

    def test_carousel_slide_count_is_enforced(self):
        scene = smod.Scene(
            id="X4", kind="carousel", topic="t",
            hook_ru="Заголовок", body_ru="Тело", cta_ru="CTA",
            hook_en="h", body_en="b", cta_en="c", illustration="i",
            slides_ru=["1", "2"], slides_en=["1", "2"],
        )
        ok, why = smod.validate_scene(scene)
        self.assertFalse(ok)
        self.assertIn("5-7 slides", why)

    def test_choice_is_deterministic(self):
        first = smod.choose_for_slot(self.scenes, "reel", set(), day_index=5)
        second = smod.choose_for_slot(self.scenes, "reel", set(), day_index=5)
        self.assertEqual(first.id, second.id)

    def test_no_repeat_until_the_pool_cycles(self):
        used: set[str] = set()
        picked = []
        for day in range(7):
            scene = smod.choose_for_slot(self.scenes, "reel", used, day_index=day)
            used.add(scene.id)
            picked.append(scene.id)
        self.assertEqual(len(set(picked)), 7)


class BufferPayloadTests(unittest.TestCase):
    def test_carousel_is_multiple_images_in_one_post(self):
        assets = [bmod.image_asset(f"https://x/{i}.png") for i in range(6)]
        payload = bmod.build_payload("ch", "text", "2026-11-20T05:00:00Z", "carousel", assets)
        bmod.validate_payload(payload)
        self.assertEqual(len(payload["assets"]), 6)
        self.assertEqual(payload["metadata"]["instagram"]["type"], "carousel")
        self.assertTrue(payload["aiAssisted"])
        self.assertEqual(payload["mode"], "customScheduled")

    def test_reel_requires_exactly_one_video(self):
        with self.assertRaises(bmod.BufferError):
            bmod.build_payload("ch", "t", "2026-11-20T05:00:00Z", "reel",
                               [bmod.image_asset("https://x/a.png")])

    def test_carousel_needs_at_least_two_slides(self):
        with self.assertRaises(bmod.BufferError):
            bmod.build_payload("ch", "t", "2026-11-20T05:00:00Z", "carousel",
                               [bmod.image_asset("https://x/a.png")])

    def test_carousel_rejects_video_assets(self):
        with self.assertRaises(bmod.BufferError):
            bmod.build_payload("ch", "t", "2026-11-20T05:00:00Z", "carousel",
                               [bmod.image_asset("https://x/a.png"),
                                bmod.video_asset("https://x/b.mp4")])

    def test_non_https_asset_is_rejected(self):
        payload = bmod.build_payload("ch", "t", "2026-11-20T05:00:00Z", "reel",
                                     [bmod.video_asset("http://x/b.mp4")])
        with self.assertRaises(bmod.BufferError):
            bmod.validate_payload(payload)

    def test_due_at_must_be_utc_z(self):
        payload = bmod.build_payload("ch", "t", "2026-11-20T05:00:00+07:00", "reel",
                                     [bmod.video_asset("https://x/b.mp4")])
        with self.assertRaises(bmod.BufferError):
            bmod.validate_payload(payload)


class BufferQueueTests(unittest.TestCase):
    def posts(self):
        return bmod.parse_posts({
            "items": [
                {"id": "1", "status": "scheduled", "dueAt": "2026-11-20T05:00:00Z", "channelId": "ch"},
                {"id": "2", "status": "sent", "dueAt": "2026-11-19T12:00:00Z", "channelId": "ch"},
                {"id": "3", "status": "error", "dueAt": "2026-11-20T12:00:00Z", "channelId": "ch"},
            ]
        })

    def test_occupied_slot_is_detected(self):
        self.assertTrue(bmod.slot_is_taken(self.posts(), "2026-11-20T05:00:00Z", "ch"))

    def test_free_slot_is_free(self):
        self.assertFalse(bmod.slot_is_taken(self.posts(), "2026-11-21T05:00:00Z", "ch"))

    def test_failed_post_does_not_block_a_slot(self):
        self.assertFalse(bmod.slot_is_taken(self.posts(), "2026-11-20T12:00:00Z", "ch"))

    def test_other_channel_does_not_block(self):
        self.assertFalse(bmod.slot_is_taken(self.posts(), "2026-11-20T05:00:00Z", "other"))

    def test_offset_format_is_understood(self):
        self.assertTrue(bmod.slot_is_taken(self.posts(), "2026-11-20T12:00:00+07:00", "ch"))

    def test_graphql_shape_is_understood(self):
        posts = bmod.parse_posts({"edges": [{"node": {"id": "9", "status": "buffer",
                                                       "due_at": "2026-11-20T05:00:00Z",
                                                       "channel_id": "ch"}}]})
        self.assertEqual(len(posts), 1)
        self.assertTrue(bmod.slot_is_taken(posts, "2026-11-20T05:00:00Z", "ch"))

    def test_garbage_does_not_look_like_an_empty_queue(self):
        self.assertEqual(bmod.parse_posts({}), [])
        self.assertEqual(bmod.parse_posts(None), [])


class StateTests(unittest.TestCase):
    def test_scene_choice_survives_a_reload(self):
        path = pathlib.Path(tempfile.mkdtemp()) / "state.json"
        state = State(path)
        state.remember_scene("2026-11-20", "reel", "RK-R03")
        state.save()
        again = State(path)
        self.assertEqual(again.scene_for("2026-11-20", "reel"), "RK-R03")

    def test_used_ids_accumulate(self):
        state = State(pathlib.Path(tempfile.mkdtemp()) / "s.json")
        state.remember_scene("2026-11-20", "reel", "RK-R01")
        state.remember_scene("2026-11-21", "reel", "RK-R02")
        self.assertEqual(state.used_ids(), {"RK-R01", "RK-R02"})


class RepositoryTests(unittest.TestCase):
    def test_readme_has_no_secret_values(self):
        readme = ROOT / "README.md"
        self.assertTrue(readme.exists(), "README.md must exist")
        text = readme.read_text(encoding="utf-8")
        for marker in ("ghp_", "AIza", "Bearer ", "xoxb-"):
            self.assertNotIn(marker, text)

    def test_workflow_dispatch_defaults_to_dry_run(self):
        import yaml

        data = yaml.safe_load((ROOT / ".github/workflows/daily.yml").read_text(encoding="utf-8"))
        inputs = data[True]["workflow_dispatch"]["inputs"]
        self.assertEqual(inputs["mode"]["default"], "dry-run")
        self.assertEqual(inputs["confirm"]["default"], "")

    def test_channels_workflow_only_lists(self):
        """The read-only workflow must not contain any post-creating command."""
        import yaml

        data = yaml.safe_load((ROOT / ".github/workflows/channels.yml").read_text(encoding="utf-8"))
        text = json.dumps(data)
        self.assertNotIn("posts create", text)
        self.assertNotIn("cli publish", text)
        self.assertEqual(data[True]["workflow_dispatch"], None)

    def test_schedule_is_locked_until_armed(self):
        """The crons must stay inert until the owner arms them on purpose."""
        import yaml

        path = ROOT / ".github/workflows/daily.yml"
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        # GitHub has no workflow-level `if:`, and the job must stay runnable so
        # a closed lock still gives a dry run. The switch gates production only.
        self.assertNotIn("if", data)
        self.assertNotIn("if", data["jobs"]["publish"])
        text = path.read_text(encoding="utf-8")
        # The mode step must check the same switch again, so deleting the job
        # level `if:` alone cannot silently arm production.
        decide = text.split("Decide the mode", 1)[1].split("Show what would be published", 1)[0]
        self.assertIn('ARMED: ${{ vars.RIZHIYKOT_SCHEDULE_ARMED }}', decide)
        self.assertIn('if [ "$ARMED" != "yes" ]', decide)
        # And the lock must be documented, not a hidden trap.
        setup = (ROOT / "SETUP.md").read_text(encoding="utf-8")
        self.assertIn("RIZHIYKOT_SCHEDULE_ARMED", setup)

    def test_mode_step_behaviour(self):
        """Run the real mode-decision shell block with different switches."""
        import os
        import subprocess
        import tempfile

        import yaml

        data = yaml.safe_load((ROOT / ".github/workflows/daily.yml").read_text(encoding="utf-8"))
        step = next(s for s in data["jobs"]["publish"]["steps"] if s.get("id") == "mode")
        script = step["run"]

        def decide(armed, event, mode="dry-run", confirm=""):
            with tempfile.NamedTemporaryFile("w+", suffix=".out", delete=False) as fh:
                out_path = fh.name
            env = dict(os.environ, GITHUB_OUTPUT=out_path, ARMED=armed,
                       EVENT=event, INPUT_MODE=mode, INPUT_CONFIRM=confirm)
            try:
                proc = subprocess.run(["bash", "-e", "-c", script], env=env,
                                      capture_output=True, text=True, timeout=30)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                text = pathlib.Path(out_path).read_text()
            finally:
                os.unlink(out_path)
            live = [ln.split("=", 1)[1] for ln in text.splitlines() if ln.startswith("live=")]
            self.assertEqual(len(live), 1, text)
            return live[0]

        # Locked: nothing can go live, whatever the trigger says.
        self.assertEqual(decide("", "schedule"), "false")
        self.assertEqual(decide("no", "schedule"), "false")
        self.assertEqual(decide("", "workflow_dispatch", "publish", "PUBLISH"), "false")
        # Armed: a scheduled run is production, a manual one needs both inputs.
        self.assertEqual(decide("yes", "schedule"), "true")
        self.assertEqual(decide("yes", "workflow_dispatch", "publish", "PUBLISH"), "true")
        self.assertEqual(decide("yes", "workflow_dispatch", "dry-run", "PUBLISH"), "false")
        self.assertEqual(decide("yes", "workflow_dispatch", "publish", ""), "false")

    def test_workflow_uses_prefixed_secrets_only(self):
        text = (ROOT / ".github/workflows/daily.yml").read_text(encoding="utf-8")
        self.assertIn("secrets.RIZHIYKOT_BUFFER_API_KEY", text)
        self.assertNotIn("secrets.BUFFER_API_KEY", text)
        self.assertNotIn("DATEFLOW", text.upper())

    def test_own_prefix_never_counts_as_foreign(self):
        """The isolation guard must not fire on our own optional secrets.

        A regression here blocked every production run: RIZHIYKOT_GEMINI_API_KEY
        was matched by the generic GEMINI marker.
        """
        from rizhiykot.config import Config, ConfigError

        own = {
            "RIZHIYKOT_GEMINI_API_KEY": "x",
            "RIZHIYKOT_BUFFER_API_KEY": "x",
            "RIZHIYKOT_TELEGRAM_BOT_TOKEN": "x",
        }
        with patch.dict(os.environ, own, clear=False):
            Config.from_env().check_isolation()  # must not raise

        # A bare GEMINI_API_KEY is not a fingerprint of the other project, and
        # this code only ever reads the prefixed name, so it is not foreign.
        with patch.dict(os.environ, {"GEMINI_API_KEY": "x"}, clear=False):
            Config.from_env().check_isolation()

        # Bare BUFFER_API_KEY is what the old project used - that is the danger.
        for foreign in ("DATEFLOW_BUFFER_API_KEY", "BUFFER_API_KEY"):
            with patch.dict(os.environ, {foreign: "x"}, clear=False):
                with self.assertRaises(ConfigError, msg=foreign):
                    Config.from_env().check_isolation()

    def test_dry_run_is_quiet_and_needs_no_keys(self):
        """A dry run must work with an empty environment and send nothing."""
        import os
        import subprocess

        env = {k: v for k, v in os.environ.items() if not k.startswith("RIZHIYKOT_")}
        env["RIZHIYKOT_TIMEZONE"] = "Asia/Bangkok"
        proc = subprocess.run(
            [sys.executable, "-m", "rizhiykot.cli", "plan-only"],
            cwd=ROOT, env=env, capture_output=True, text=True, timeout=180,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("dry run: not notifying", proc.stdout)
        self.assertIn("config: not required for a dry run", proc.stdout)
        # No key name may leak as a value, and no Buffer call may be attempted.
        self.assertNotIn("telegram_token=<set>", proc.stdout)
        self.assertNotIn("post created", proc.stdout)

    def test_zero_created_means_no_notification(self):
        from rizhiykot.notify import summary

        self.assertEqual(summary(0, 0), "")
        self.assertEqual(summary(0, 2), "Rizhiy Kot: 0 post(s) scheduled\nskipped 2 occupied slot(s)")

    def test_posts_list_uses_json_filter_not_flags(self):
        """CLI 2.3.0 has no --channel-id/--status on `posts list`.

        The old argv made every live run fail at the queue check, so the shape
        is pinned here.
        """
        args = bmod.posts_list_args("org123", "chan456")
        self.assertEqual(args[:3], ["buffer", "posts", "list"])
        self.assertNotIn("--channel-id", args)
        self.assertNotIn("--status", args)
        payload = json.loads(args[args.index("--json") + 1])
        self.assertEqual(payload["organizationId"], "org123")
        self.assertEqual(payload["filter"]["channelIds"], ["chan456"])
        self.assertIn("--fields", args)

    def test_dry_run_passes_payload_inline_not_via_input(self):
        """`--dry-run` is ignored when the payload comes from --input.

        The CLI builds variables from the JSON source and only merges pagination
        on top, so flags next to --input are dropped. A dry run must therefore
        use --json, where --dry-run is honoured.
        """
        payload = bmod.build_payload(
            "chan456", "text", "2026-12-01T05:00:00Z", "reel",
            [bmod.video_asset("https://example.com/a.mp4")],
        )
        seen = {}

        def fake_run(args, timeout=120, env=None):
            seen["args"] = list(args)
            return 0, "{}", ""

        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(bmod, "_run", side_effect=fake_run):
                bmod.create_post(payload, pathlib.Path(tmp) / "p.json", dry_run=True)
            args = seen["args"]
            self.assertIn("--dry-run", args)
            self.assertNotIn("--input", args)
            self.assertIn("--json", args)
            inline = json.loads(args[args.index("--json") + 1])
            self.assertEqual(inline, payload)

            with patch.object(bmod, "_run", side_effect=fake_run):
                bmod.create_post(payload, pathlib.Path(tmp) / "p2.json", dry_run=False)
            self.assertIn("--input", seen["args"])
            self.assertNotIn("--dry-run", seen["args"])

    def test_organization_resolution(self):
        one = {"id": "acc", "organizations": [{"id": "org-one", "name": "Mine"}]}
        two = {"id": "acc", "organizations": [{"id": "org-a"}, {"id": "org-b"}]}
        self.assertEqual(bmod.parse_organizations(one), ["org-one"])
        self.assertEqual(bmod.parse_organizations(two), ["org-a", "org-b"])
        self.assertEqual(bmod.parse_organizations({"data": {"account": one}}), ["org-one"])

        with patch.object(bmod, "_run", return_value=(0, json.dumps(one), "")):
            self.assertEqual(bmod.first_organization("k"), "org-one")
        with patch.object(bmod, "_run", return_value=(0, json.dumps(two), "")):
            with self.assertRaises(bmod.BufferError) as ctx:
                bmod.first_organization("k")
            self.assertIn("RIZHIYKOT_BUFFER_ORG_ID", str(ctx.exception))

    def test_channel_resolution(self):
        payload = {"items": [
            {"id": "aaa1", "name": "dataflow", "service": "instagram",
             "externalLink": "https://www.instagram.com/dataflow_planner"},
            {"id": "bbb2", "name": "rizhiykot.khaolak", "service": "instagram",
             "externalLink": "https://www.instagram.com/rizhiykot.khaolak"},
        ]}
        channels = bmod.parse_channels(payload)
        self.assertEqual([c.id for c in channels], ["aaa1", "bbb2"])

        # `channels list` returns a plain JSON list, and older builds wrapped it.
        for shape in (payload["items"], {"channels": payload["items"]},
                      {"items": payload["items"]},
                      {"edges": [{"node": item} for item in payload["items"]]}):
            self.assertEqual([c.id for c in bmod.parse_channels(shape)], ["aaa1", "bbb2"])

        # The fields request must stay top-level: `items.{...}` is rejected by
        # the CLI with "Unknown field path(s)".
        self.assertNotIn("items.", bmod.CHANNELS_FIELDS)

        with patch.object(bmod, "list_channels", return_value=channels):
            picked = bmod.resolve_channel("key", "org", "rizhiykot.khaolak")
            self.assertEqual(picked.id, "bbb2")          # never the other channel
            picked = bmod.resolve_channel("key", "org", "@rizhiykot.khaolak")
            self.assertEqual(picked.id, "bbb2")

            with self.assertRaises(bmod.BufferError):
                bmod.resolve_channel("key", "org", "some.other.account")
            with self.assertRaises(bmod.BufferError):
                bmod.resolve_channel("key", "org", "")

        dupes = {"items": [
            {"id": "c1", "name": "rizhiykot.khaolak", "service": "instagram"},
            {"id": "c2", "name": "rizhiykot.khaolak", "service": "instagram"},
        ]}
        with patch.object(bmod, "list_channels", return_value=bmod.parse_channels(dupes)):
            with self.assertRaises(bmod.BufferError) as ctx:
                bmod.resolve_channel("key", "org", "rizhiykot.khaolak")
            self.assertIn("refusing to guess", str(ctx.exception))

    def test_reel_dry_run_argv_uses_a_multiplier_rate(self):
        """MPT validates --voice-rate as a number > 0; "+0%" is rejected."""
        from rizhiykot import render as rmod

        self.assertNotIn("%", rmod.VOICE_RATE)
        self.assertAlmostEqual(float(rmod.VOICE_RATE), 1.0)
        argv = rmod.command_preview("текст", ROOT / "brand/mascot.svg", "cafe")
        rate_at = argv.index("--voice-rate") + 1
        self.assertAlmostEqual(float(argv[rate_at]), 1.0)

    def test_subtitle_font_has_cyrillic(self):
        """A Latin-only font turns every Russian subtitle into empty boxes.

        Verified with fontTools: Anton-Regular has none of the 18 Russian
        letters in the sample, Montserrat has all of them.
        """
        from fontTools.ttLib import TTFont

        font = ROOT / "brand" / "Montserrat-ExtraBold.ttf"
        self.assertTrue(font.exists(), "the bundled subtitle font is missing")
        cmap = TTFont(font).getBestCmap()
        sample = "В Таиланде рыжий кот приносит удачу"
        missing = [c for c in sample if c != " " and ord(c) not in cmap]
        self.assertEqual(missing, [])

        from rizhiykot import render as rmod
        self.assertEqual(rmod.FONT, "Montserrat-ExtraBold.ttf")

    def test_voiceover_ends_with_a_full_stop(self):
        """A bare final fragment makes edge-tts answer with no audio at all."""
        for scene in smod.load_scenes():
            if scene.kind != "reel":
                continue
            text = scene.voiceover()
            self.assertTrue(text.endswith("."), scene.id)
            self.assertNotIn("..", text, scene.id)

    def test_catalog_template_exists_and_is_empty(self):
        data = json.loads((ROOT / "content/catalog.json").read_text(encoding="utf-8"))
        self.assertEqual(data["products"], [])
        fields = json.dumps(data["fields"], ensure_ascii=False).lower()
        self.assertIn("confirmed_by", fields)
        self.assertIn("confirmed_at", fields)
        self.assertIn("price_thb", fields)
        self.assertIn("available", fields)


if __name__ == "__main__":
    unittest.main()
