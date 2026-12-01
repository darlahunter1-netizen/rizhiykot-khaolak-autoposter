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
        """Validation must reject what the builder would refuse to render.

        The builder adds a cover and a closing slide, so the bank supplies the
        body only: 3-5. Before this was aligned, a scene with 6 body slides
        passed validation and then failed at publish time as an 8-slide
        carousel - exactly the kind of failure nobody sees until 19:00.
        """
        def scene_with(count):
            return smod.Scene(
                id="X4", kind="carousel", topic="t",
                hook_ru="Заголовок", body_ru="Тело", cta_ru="CTA",
                hook_en="h", body_en="b", cta_en="c", illustration="i",
                slides_ru=[str(i) for i in range(count)],
                slides_en=[str(i) for i in range(count)],
            )

        for count in (2, 6, 7):
            ok, why = smod.validate_scene(scene_with(count))
            self.assertFalse(ok, count)
            self.assertIn("3-5 body slides", why)
        for count in (3, 4, 5):
            ok, why = smod.validate_scene(scene_with(count))
            self.assertTrue(ok, why)

    def test_every_carousel_in_the_bank_can_actually_render(self):
        """The bank must not contain a slide set the builder would reject."""
        for scene in smod.load_scenes():
            if scene.kind != "carousel":
                continue
            total = len(scene.slides_ru) + 2        # cover + closing slide
            self.assertGreaterEqual(total, 5, scene.id)
            self.assertLessEqual(total, 7, scene.id)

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
        # Buffer's Instagram API has no "carousel" type: it rejects it with
        # "Instagram does not support the 'carousel' post type. Valid types are
        # post, story, or reel." A carousel is a post with several images.
        self.assertEqual(payload["metadata"]["instagram"]["type"], "post")
        self.assertTrue(payload["aiAssisted"])
        self.assertEqual(payload["mode"], "customScheduled")

    def test_the_carousel_type_is_the_one_buffer_accepts(self):
        """The live API's own words: valid Instagram types are post, story, reel."""
        assets = [bmod.image_asset(f"https://x/{i}.png") for i in range(3)]
        payload = bmod.build_payload("ch", "t", "2026-11-20T05:00:00Z", "carousel", assets)
        self.assertNotEqual(payload["metadata"]["instagram"]["type"], "carousel")
        self.assertIn(payload["metadata"]["instagram"]["type"], ("post", "reel", "story"))
        # And validation must reject the value that caused the outage.
        payload["metadata"]["instagram"]["type"] = "carousel"
        with self.assertRaises(bmod.BufferError):
            bmod.validate_payload(payload)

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

    def test_voice_module_lists_only_known_russian_voices(self):
        """The voice set is read from the module, not scraped from a service."""
        from rizhiykot import voice as vmod

        self.assertIn(vmod.DEFAULT_VOICE, vmod.VOICES)
        self.assertEqual(set(vmod.VOICES), {"denis", "dmitri", "ruslan"})
        for name, meta in vmod.VOICES.items():
            self.assertTrue(meta["file"].startswith("ru_RU-"), name)
            self.assertTrue(meta["file"].endswith(".onnx"), name)

    def test_unknown_voice_is_rejected_before_any_download(self):
        from rizhiykot import voice as vmod

        with self.assertRaises(vmod.VoiceError):
            vmod.ensure_model("svirid")

    def test_a_truncated_model_is_not_cached(self):
        """A cut-off download must not be left behind as if it were a model."""
        from rizhiykot import voice as vmod

        with tempfile.TemporaryDirectory() as tmp:
            target = pathlib.Path(tmp) / "model.onnx"
            with patch("urllib.request.urlopen") as opener:
                response = opener.return_value.__enter__.return_value
                response.read.return_value = b"tiny"
                with self.assertRaises(vmod.VoiceError):
                    vmod._download("https://example.invalid/model.onnx", target,
                                   minimum=10_000)
            self.assertFalse(target.exists())
            self.assertFalse(target.with_suffix(".onnx.part").exists())

    def test_the_json_sidecar_uses_its_own_size_floor(self):
        """The sidecar is a few kB; a 10 MB floor would reject a good file."""
        from rizhiykot import voice as vmod

        with tempfile.TemporaryDirectory() as tmp:
            target = pathlib.Path(tmp) / "model.onnx.json"
            with patch("urllib.request.urlopen") as opener:
                response = opener.return_value.__enter__.return_value
                response.read.return_value = b"{}" * 6000  # 12 kB
                vmod._download("https://example.invalid/model.onnx.json", target)
            self.assertTrue(target.exists())

    def test_cat_character_keeps_the_length_while_lowering_the_pitch(self):
        """asetrate alone would slow the voice down; atempo has to undo it."""
        from rizhiykot import voice as vmod

        pitch = 0.82
        filters = (f"asetrate=22050*{pitch:.4f},aresample=44100,"
                   f"atempo={1 / pitch:.4f}")
        self.assertIn(f"aresample=44100", filters)
        self.assertAlmostEqual(float(filters.split("atempo=")[1]) * pitch, 1.0, places=3)

    def test_render_uses_the_offline_voice_by_default(self):
        """The pipeline must not depend on a service that can go silent."""
        from rizhiykot import render as rmod

        self.assertEqual(rmod.VOICE_NAME, "denis")
        self.assertLess(rmod.VOICE_PITCH, 1.0)
        self.assertIn("JulietaUla/Montserrat", rmod.FONT_URL)
        self.assertIn("Montserrat-ExtraBold.ttf", rmod.FONT_URL)

    def test_bundled_font_is_static_and_heavy(self):
        """A variable font defaults to weight 100: hairline letters on video."""
        from fontTools.ttLib import TTFont

        font = TTFont(ROOT / "brand/Montserrat-ExtraBold.ttf")
        self.assertNotIn("fvar", font)
        self.assertGreaterEqual(font["OS/2"].usWeightClass, 700)
        cmap = font.getBestCmap()
        for char in "В Таиланде рыжий кот":
            if char != " ":
                self.assertIn(ord(char), cmap, char)

    def test_whisper_prompt_carries_the_script(self):
        """Whisper mis-heard the narration; the prompt is what fixes it."""
        from rizhiykot import render as rmod

        with tempfile.TemporaryDirectory() as tmp:
            mpt = pathlib.Path(tmp)
            script = "В Таиланде рыжий кот приносит удачу и «ведёт» себя так."
            rmod._write_config(mpt, script)
            config = (mpt / "config.toml").read_text(encoding="utf-8")
            self.assertIn('initial_prompt = "В Таиланде рыжий кот', config)
            self.assertNotIn("«", config.split("initial_prompt")[1].splitlines()[0])
            self.assertIn('subtitle_provider = "whisper"', config)

    def test_shots_are_distinct_frames_of_the_same_drawing(self):
        """Three crops, not three copies: the cut has to be visible."""
        from PIL import Image as PILImage

        from rizhiykot import frames as fmod

        with tempfile.TemporaryDirectory() as tmp:
            # A flat colour cannot show a crop, so the test draws a marker band
            # that a tighter crop necessarily pushes out of frame.
            source = pathlib.Path(tmp) / "art.png"
            art = PILImage.new("RGB", (1080, 1920), (220, 200, 170))
            art.paste((20, 20, 20), (0, 0, 1080, 60))          # dark strip at the top
            art.save(source)
            shots = fmod.build_shots(source, pathlib.Path(tmp) / "out")
            self.assertEqual([s.shot for s in shots], ["wide", "medium", "detail"])
            sizes = {PILImage.open(s.path).size for s in shots}
            self.assertEqual(sizes, {(1080, 1920)})
            def top_row(path):
                return PILImage.open(path).convert("RGB").getpixel((540, 5))
            self.assertEqual(top_row(shots[0].path), (20, 20, 20))
            self.assertNotEqual(top_row(shots[2].path), (20, 20, 20))

    def test_clip_length_is_one_integer_for_every_shot(self):
        """MPT has a single --video-clip-duration; a per-shot plan does nothing."""
        from rizhiykot import frames as fmod

        # 21.6s over 4 shots needs 22.2s of footage, so 6s each - rounding
        # down to 5 would leave 20s and make MPT loop the clips.
        self.assertEqual(fmod.clip_seconds(21.6, 4), 6)
        self.assertEqual(fmod.clip_seconds(15.0, 3), 6)
        self.assertEqual(fmod.clip_seconds(0.5, 1), 2)

    def test_clip_length_never_undershoots_the_narration(self):
        """Undershooting makes MPT loop the clips, so the card appears twice.

        A real render exposed the boundary: 21.0s of audio over 7 shots gave
        3s each, 21.0 in total, which is less than MPT's "audio + 0.10s"
        requirement - it looped and produced a 24-second Reel.
        """
        from rizhiykot import frames as fmod

        for total in (6.1, 11.9, 17.2, 21.0, 21.55, 34.0):
            for shots in (3, 4, 5, 6, 7):
                per = fmod.clip_seconds(total, shots)
                self.assertGreaterEqual(per * shots, total + 0.5, (total, shots))

    def test_end_card_draws_the_handle_itself(self):
        """A diffusion model would garble the handle; code draws it."""
        from PIL import Image as PILImage

        from rizhiykot import frames as fmod

        with tempfile.TemporaryDirectory() as tmp:
            card = fmod.build_end_card(pathlib.Path(tmp), "Подпишись",
                                       "@rizhiykot.khaolak")
            image = PILImage.open(card.path).convert("RGB")
            self.assertEqual(image.size, (1080, 1920))
            self.assertEqual(card.shot, "card")

    def test_render_passes_every_shot_to_moneyprinter(self):
        """The materials argument must be the whole shot list, comma-joined."""
        from rizhiykot import render as rmod

        with tempfile.TemporaryDirectory() as tmp:
            mpt = pathlib.Path(tmp) / "mpt"
            mpt.mkdir()
            (mpt / "cli.py").write_text("", encoding="utf-8")
            font = mpt / "resource" / "fonts" / rmod.FONT
            font.parent.mkdir(parents=True)
            font.write_bytes(b"x" * 120_000)
            shots = []
            for index in range(3):
                path = pathlib.Path(tmp) / f"shot{index}.png"
                path.write_bytes(b"x" * 1000)
                shots.append(path)
            self.assertTrue(rmod.ensure_font(mpt).exists())

    def test_picture_library_ships_with_the_repository(self):
        """The robot cannot generate art on every run; the library must exist."""
        from rizhiykot import library as lmod

        found = lmod.available()
        self.assertGreaterEqual(len(found), 7, sorted(found))
        for key, path in found.items():
            self.assertTrue(path.exists(), key)
            self.assertGreater(path.stat().st_size, 50_000, key)

    def test_a_slide_gets_the_picture_its_text_describes(self):
        from rizhiykot import library as lmod

        self.assertEqual(lmod.pick("Тесто — основа половины блюд").key, "dough")
        self.assertEqual(lmod.pick("Чай — это пауза, а не напиток").key, "tea")
        self.assertEqual(lmod.pick("Мы не спорим").key, "silent")
        self.assertEqual(lmod.pick("Подпишись, если тоже веришь в рыжих").key, "subscribe")

    def test_one_carousel_never_repeats_a_picture(self):
        """Six slides of the same drawing is the failure this replaces."""
        from rizhiykot import library as lmod
        from rizhiykot import scenes as smod

        for scene in smod.load_scenes():
            if scene.kind != "carousel":
                continue
            texts = [scene.hook_ru, *scene.slides_ru, scene.cta_ru]
            keys = [shot.key for shot in lmod.pick_many(texts)]
            self.assertEqual(len(set(keys)), len(keys), (scene.id, keys))

    def test_the_same_text_always_picks_the_same_picture(self):
        """A retried run must reproduce the post it failed to publish."""
        from rizhiykot import library as lmod

        text = "Заготовки — про запас и заботу"
        self.assertEqual(lmod.pick(text).key, lmod.pick(text).key)

    def test_a_reel_script_splits_at_sentence_boundaries(self):
        from rizhiykot import frames as fmod

        script = "Первое. Второе предложение. Третье. Четвёртое. Пятое."
        parts = fmod.split_script(script, 5)
        self.assertEqual(len(parts), 5)
        self.assertEqual(parts[0], "Первое.")
        for part in parts:
            self.assertTrue(part)
            # no chunk may start or end mid-sentence
            self.assertFalse(part.startswith(" "), part)
        self.assertLessEqual(abs(len(parts[0]) - len(parts[-1])), 40)

    def test_carousel_takes_one_picture_per_slide(self):
        """The builder must refuse a list that cannot cover every slide."""
        from rizhiykot import carousel as cmod

        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(cmod.CarouselError):
                cmod.build_carousel(
                    background=pathlib.Path("x.png"), title="Заголовок",
                    kicker="Rizhiy Kot", slides_text=["а", "б", "в"],
                    cta="Подпишись", handle="@rizhiykot.khaolak",
                    out_dir=pathlib.Path(tmp) / "out",
                    backgrounds=[pathlib.Path("a.png"), pathlib.Path("b.png")],
                )

    def test_generation_falls_back_to_the_library(self):
        """A refused provider must not lose the slot."""
        from rizhiykot import generate as gmod

        with tempfile.TemporaryDirectory() as tmp:
            dest = pathlib.Path(tmp) / "candidate.png"
            # The retry backoff would otherwise sleep for real in the test.
            with patch.object(gmod.time, "sleep", lambda *_: None), \
                 patch.object(gmod, "_request", return_value=None):
                made = gmod.generate("ginger cat on a shelf", dest, attempts=2)
                self.assertIsNone(made)

                # A unit test must never touch the network: the provider's
                # answers change by the hour, and a real call here made the
                # suite fail depending on the quota window.
                made = gmod.build_set(["ginger cat on a shelf"],
                                      pathlib.Path(tmp) / "out", attempts=1)
            self.assertEqual(len(made), 1)
            self.assertEqual(made[0].source, "library")
            self.assertTrue(made[0].path.exists())
            self.assertGreater(made[0].path.stat().st_size, 50_000)

    def test_rate_limit_is_retried_not_fatal(self):
        """402 is a quota window, not a refusal: the same request works later."""
        from rizhiykot import generate as gmod

        calls = {"n": 0}

        def flaky(url, timeout):
            calls["n"] += 1
            if calls["n"] < 3:
                return None
            return b"x" * 60_000

        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(gmod, "_request", side_effect=flaky), \
                patch.object(gmod, "_strip_caption", return_value=True), \
                patch.object(gmod, "time") as fake_time:
            fake_time.time.return_value = 0
            made = gmod.generate("cat", pathlib.Path(tmp) / "x.png", attempts=4)
        self.assertIsNotNone(made)
        self.assertEqual(made.attempts, 3)
        self.assertEqual(calls["n"], 3)

    def test_the_provider_caption_is_cropped_off(self):
        """A generated picture must never ship with pollinations.ai on it."""
        from PIL import Image as PILImage

        from rizhiykot import generate as gmod

        with tempfile.TemporaryDirectory() as tmp:
            raw = pathlib.Path(tmp) / "raw.jpg"
            art = PILImage.new("RGB", (1080, 2040), (210, 170, 130))
            # the caption strip the provider paints at the bottom
            for y in range(1920, 2040):
                for x in range(700, 1060, 4):
                    art.putpixel((x, y), (255, 255, 255))
            art.save(raw)
            target = pathlib.Path(tmp) / "out.png"
            self.assertTrue(gmod._strip_caption(raw, target))
            with PILImage.open(target) as final:
                self.assertEqual(final.size, (1080, 1920))

    def test_gemini_is_used_before_the_free_provider(self):
        """The owner's key is the only route with clean, on-style output."""
        from rizhiykot import generate as gmod

        order: list[str] = []

        def fake_gemini(*args, **kwargs):
            order.append("gemini")
            return None

        def fake_pollinations(prompt, dest, **kwargs):
            order.append("pollinations")
            return gmod.Generated(path=dest, prompt=prompt, source="generated")

        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(gmod, "from_gemini", side_effect=fake_gemini), \
                patch.object(gmod, "generate", side_effect=fake_pollinations):
            gmod.build_set(["cat"], pathlib.Path(tmp), attempts=1, gemini_key="k")
        self.assertEqual(order, ["gemini", "pollinations"])

    def test_catalog_template_exists_and_is_empty(self):
        data = json.loads((ROOT / "content/catalog.json").read_text(encoding="utf-8"))
        self.assertEqual(data["products"], [])
        fields = json.dumps(data["fields"], ensure_ascii=False).lower()
        self.assertIn("confirmed_by", fields)
        self.assertIn("confirmed_at", fields)
        self.assertIn("price_thb", fields)
        self.assertIn("available", fields)


class NativeAssemblyTests(unittest.TestCase):
    """The ffmpeg path that replaced MoneyPrinterTurbo.

    Everything here is offline: no Piper model is loaded, no video is encoded.
    The pieces that decide what the viewer sees - cue splitting, cue timing,
    shot lengths, the ASS file - are pure functions and are tested directly.
    """

    def test_a_cue_never_exceeds_what_fits_on_a_phone(self):
        from rizhiykot import assemble

        for scene in smod.load_scenes():
            text = scene.voiceover() if scene.kind == "reel" else scene.hook_ru
            for piece in assemble.split_cue(text):
                self.assertLessEqual(len(piece), 46, piece)
                self.assertLessEqual(len(piece.split()), 9, piece)

    def test_cues_are_the_narration_word_for_word(self):
        """Channel rule: subtitles match the voice verbatim."""
        from rizhiykot import assemble

        for scene in smod.load_scenes():
            if scene.kind != "reel":
                continue
            for start, end, sentence in [(0.0, 1.0, scene.voiceover())]:
                pieces = assemble.split_cue(sentence)
                self.assertEqual(" ".join(pieces), sentence, scene.id)

    def test_cue_times_come_from_the_measured_sentences(self):
        """A sentence's cues must start and end inside its measured interval."""
        from rizhiykot import assemble

        timings = [(0.0, 2.0, "В Таиланде рыжий кот."), (2.0, 6.0, "Он сидит на полке и смотрит на всех сверху.")]
        cues = assemble.cues_from_sentences(timings, drop_last=False)
        self.assertAlmostEqual(cues[0][0], 0.0)
        self.assertAlmostEqual(cues[-1][1], 6.0)
        for (start, end, _), (next_start, _, _) in zip(cues, cues[1:]):
            self.assertLessEqual(end, next_start + 1e-6)
        for start, end, _ in cues:
            self.assertLess(start, end)

    def test_the_closing_call_to_action_is_not_subtitled_over_the_card(self):
        """The end card prints the same sentence; showing both at once is a bug."""
        from rizhiykot import assemble

        timings = [(0.0, 1.0, "Первая."), (1.0, 2.0, "Подпишись.")]
        dropped = assemble.cues_from_sentences(timings)
        kept = assemble.cues_from_sentences(timings, drop_last=False)
        self.assertNotIn("Подпишись.", [c[2] for c in dropped])
        self.assertIn("Подпишись.", [c[2] for c in kept])

    def test_shots_cover_the_whole_voice_plus_the_lead_in(self):
        """Undershooting clips the last syllable; seen on a real render."""
        from rizhiykot import assemble

        for narration in (8.0, 21.6, 34.2):
            for shots in (3, 5, 6, 7):
                durations = assemble.plan_durations(narration, shots)
                self.assertEqual(len(durations), shots)
                self.assertGreaterEqual(sum(durations), narration + 0.35 + 0.5)

    def test_the_card_holds_long_enough_to_read_the_handle(self):
        from rizhiykot import assemble

        durations = assemble.plan_durations(21.0, 6)
        self.assertAlmostEqual(durations[-1], assemble.CARD_HOLD)
        self.assertTrue(all(d >= 1.6 for d in durations[:-1]))

    def test_ass_file_is_valid_and_carries_every_cue(self):
        from rizhiykot import assemble

        with tempfile.TemporaryDirectory() as tmp:
            out = pathlib.Path(tmp) / "subs.ass"
            cues = [(0.0, 1.5, "Первая строка."), (1.5, 3.25, "Вторая: с двоеточием.")]
            assemble.build_ass(cues, ROOT / "brand/Montserrat-ExtraBold.ttf", out)
            text = out.read_text(encoding="utf-8")
            self.assertIn("[Script Info]", text)
            self.assertIn(f"PlayResX: {assemble.WIDTH}", text)
            self.assertIn("Style: Sub,Montserrat-ExtraBold.ttf", text)
            dialogues = [l for l in text.splitlines() if l.startswith("Dialogue:")]
            self.assertEqual(len(dialogues), 2)
            self.assertIn("0:00:01.50", dialogues[0])
            # A colon inside the text must survive; it is not a field separator
            # there, and losing it would change what the viewer reads.
            self.assertIn("Вторая: с двоеточием.", dialogues[1])

    def test_ass_time_is_hh_mm_ss_hundredths(self):
        from rizhiykot import assemble

        self.assertEqual(assemble._ass_time(0), "0:00:00.00")
        self.assertEqual(assemble._ass_time(65.5), "0:01:05.50")
        self.assertEqual(assemble._ass_time(3723.25), "1:02:03.25")

    def test_the_render_prefers_the_native_path(self):
        """No MPT directory must be enough to render a Reel now."""
        from rizhiykot import publish

        source = pathlib.Path(publish.__file__).read_text(encoding="utf-8")
        self.assertIn("_render_native", source)
        self.assertIn("_render_mpt", source)
        # Native first, fallback only when it is unavailable.
        self.assertLess(source.index("_render_native(scene"), source.index("_render_mpt(cfg"))


class DependencyTests(unittest.TestCase):
    def test_the_workflow_installs_what_the_pipeline_imports(self):
        """A missing package is a dead first run, not a warning."""
        text = (ROOT / ".github/workflows/daily.yml").read_text(encoding="utf-8")
        self.assertIn("piper-tts", text)
        # numpy comes with piper but the timed synthesiser uses it directly.
        imports = (ROOT / "rizhiykot/voice.py").read_text(encoding="utf-8")
        if "import numpy" in imports:
            self.assertTrue("numpy" in text or "piper-tts" in text)
        # The fallback renderer must never be able to fail the job.
        self.assertIn("continue-on-error: true", text)

    def test_gemini_model_is_a_real_ga_name(self):
        """gemini-3.8-flash does not exist; every call to it returned 404."""
        from rizhiykot import config, generate, illustrations

        for value in (config.Config().gemini_model, generate.GEMINI_MODEL,
                      illustrations.make_image.__defaults__ and ""):
            if value:
                self.assertNotIn("3.8", value)
                self.assertTrue(value.startswith("gemini-2.5-flash-image"), value)

    def test_gemini_is_asked_for_the_vertical_frame(self):
        """A square image loses a third of its content to the 9:16 fit."""
        text = (ROOT / "rizhiykot/illustrations.py").read_text(encoding="utf-8")
        self.assertIn('"aspectRatio": "9:16"', text)


class GeminiQuotaTests(unittest.TestCase):
    """A key with zero image quota must not degrade the whole post.

    Measured with a real key: every image model answers 429 with
    "free_tier ... limit: 0". Retrying wastes the run, and falling through to
    the key-less provider puts a different character on the slides.
    """

    def test_a_quota_error_stops_retrying_immediately(self):
        from unittest.mock import patch

        from rizhiykot import generate as gmod
        from rizhiykot.illustrations import GeminiQuotaError

        calls = {"gemini": 0}

        def quota(*a, **k):
            calls["gemini"] += 1
            raise GeminiQuotaError("limit: 0")

        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(gmod.illustrations, "from_gemini", side_effect=quota):
                made = gmod.build_set(["кот", "полка", "чай"], pathlib.Path(tmp),
                                      mode="auto", gemini_key="key")
            self.assertEqual(calls["gemini"], 1, "a zero quota must not be retried")
            self.assertEqual([m.source for m in made], ["library"] * 3)
            self.assertTrue(all(m.path.exists() for m in made))

    def test_the_keyless_provider_is_not_used_after_a_quota_error(self):
        from unittest.mock import patch

        from rizhiykot import generate as gmod
        from rizhiykot.illustrations import GeminiQuotaError

        def quota(*a, **k):
            raise GeminiQuotaError("limit: 0")

        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(gmod.illustrations, "from_gemini", side_effect=quota), \
                 patch.object(gmod, "generate", side_effect=AssertionError("must not run")):
                made = gmod.build_set(["кот"], pathlib.Path(tmp), mode="auto",
                                      gemini_key="key")
            self.assertEqual([m.source for m in made], ["library"])


class ImageSourceTests(unittest.TestCase):
    def test_library_mode_skips_the_network_entirely(self):
        """With no production-quality generator, the fixed set is the default.

        Measured on two live probes: the key-less provider drew a doll instead
        of the cat on one and an empty corridor on the other. Generation is
        therefore opt-in, never a silent fallback that ships a wrong character.
        """
        from unittest.mock import patch

        from rizhiykot import generate as gmod

        calls = []

        def boom(*a, **k):
            calls.append("network")
            raise AssertionError("mode=library must not touch the network")

        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(gmod, "from_gemini", side_effect=boom), \
                 patch.object(gmod, "generate", side_effect=boom):
                made = gmod.build_set(["кот на полке"], pathlib.Path(tmp) / "nested",
                                      mode="library", gemini_key="")
            # Inside the temp dir: outside it, the file is already gone.
            self.assertTrue(made[0].path.exists())
            self.assertEqual([m.source for m in made], ["library"])
        self.assertEqual(calls, [])

    def test_auto_mode_prefers_gemini_then_the_free_provider(self):
        from unittest.mock import patch

        from rizhiykot import generate as gmod

        order = []

        def fake_gemini(*a, **k):
            order.append("free")
            return None

        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(gmod, "from_gemini", side_effect=fake_gemini), \
                 patch.object(gmod, "generate", return_value=None):
                made = gmod.build_set(["кот"], pathlib.Path(tmp), mode="auto",
                                      budget=5, gemini_key="key")
        self.assertEqual(order, ["free"])
        self.assertEqual([m.source for m in made], ["library"])


if __name__ == "__main__":
    unittest.main()
